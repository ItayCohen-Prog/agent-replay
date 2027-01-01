"""Run Claude Code against copied files in a disposable Bubblewrap home.

The agent sees a private copy of the task workspace and of the user-level instruction files in the
task. The real home directory, SSH agent and other processes are hidden. It can reach the internet,
because the client needs the model, but not services on this machine's loopback. Its login holds
only the current access token. An agent could still send that token away, so only run reviewed tasks.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .evals import MAX_BYTES, MAX_CALLS, MAX_INPUT, Submission, ToolCall, safe_name
from .sandbox import ExecutionError

HOME = "/home/agent"
_SKIPPED = {".git", "__pycache__", "node_modules", ".venv", ".pytest_cache", ".ruff_cache"}
_DNS = "169.254.1.1"
# Only settings that select the account or endpoint reach the sandbox.
_AUTH = ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN")


def claude_binary() -> Path:
    """Find the real executable behind any account-switching wrapper on PATH."""
    if chosen := os.environ.get("AGENT_REPLAY_CLAUDE"):
        return Path(chosen).resolve(strict=True)
    folders = [*os.get_exec_path(), str(Path.home() / ".local/bin"), "/usr/lib/claude-code"]
    for folder in folders:
        path = Path(folder) / "claude"
        try:
            with path.open("rb") as file:
                if file.read(4) == b"\x7fELF":
                    return path.resolve()
        except OSError:
            continue
    raise ValueError("Claude Code is not installed. Set AGENT_REPLAY_CLAUDE to its native executable")


def _login() -> dict | None:
    """Return the current access token alone. The refresh token and other logins stay outside.

    Refuse one that expires mid-run, since the copy cannot renew it.
    """
    if any(os.environ.get(name) for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")):
        return None
    folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    path = folder / ".credentials.json"
    try:
        login = json.loads(path.read_text())["claudeAiOauth"]
        expires, _ = login["expiresAt"] / 1000, login["accessToken"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("sign in to Claude Code or set ANTHROPIC_API_KEY first") from None
    if expires < time.time() + 900:
        raise ExecutionError("the Claude login is about to expire. Open Claude Code once to renew it")
    kept = ("accessToken", "expiresAt", "scopes", "subscriptionType", "rateLimitTier")
    return {"claudeAiOauth": {name: login[name] for name in kept if name in login}}


def _network() -> list[str]:
    """Give the sandbox its own network stack, so it cannot reach services on this machine."""
    if not shutil.which("pasta"):
        raise ValueError("install pasta (package passt) to keep the agent off this machine's services")
    command = ["pasta", "--config-net", "--quiet", "--no-map-gw", "--dns-forward", _DNS]
    command += ["-t", "none", "-u", "none", "-U", "none", "-T"]
    endpoint = urlsplit(os.environ.get("ANTHROPIC_BASE_URL", ""))
    # A model served on this machine is the one local service the client needs.
    local = endpoint.hostname in {"localhost", "127.0.0.1"}
    return [*command, str(endpoint.port or 80) if local else "none", "--"]


@dataclass
class Reply:
    text: str
    trace: list[ToolCall]
    model: str | None
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    cost_usd: float | None
    # Share of the account's weekly allowance already used, when the provider reports it.
    weekly_used: float | None = None


def _readable(value) -> str:
    """Flatten a tool input. A shell tool's description is not part of what it ran."""
    if isinstance(value, dict):
        if isinstance(value.get("command"), str):
            return value["command"]
        return "\n".join(filter(None, map(_readable, value.values())))
    if isinstance(value, list):
        return "\n".join(filter(None, map(_readable, value)))
    return "" if value is None else str(value)


def _parse(raw: bytes) -> Reply:
    trace, result, weekly = [], None, None
    speakers: Counter[str] = Counter()
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "assistant":
            model = event["message"].get("model")
            if model and model != "<synthetic>" and not event.get("parent_tool_use_id"):
                speakers[model] += 1
            for part in event["message"].get("content") or []:
                if part.get("type") == "tool_use":
                    value = _readable(part.get("input"))
                    if len(value) > MAX_INPUT or len(trace) == MAX_CALLS:
                        raise ExecutionError("Claude Code made more or longer tool calls than we record")
                    trace.append(ToolCall(tool=part["name"][:200], input=value))
        elif kind == "rate_limit_event":
            windows = (event.get("rate_limit_info") or {}).get("unifiedWindows") or {}
            seen = (windows.get("seven_day") or {}).get("utilization")
            weekly = seen if isinstance(seen, int | float) else weekly
        elif kind == "result":
            result = event
    if result is None:
        raise ExecutionError("Claude Code ended without a result")
    if result.get("is_error"):
        # A turn cut off by the API still has the subtype "success".
        kind = str(result.get("subtype") or "success")
        reason = result.get("api_error_status") or ("an API error" if kind == "success" else kind)
        raise ExecutionError(f"Claude Code reported {str(reason)[:80]}")
    per_model = result.get("modelUsage") or {}
    usage = result.get("usage") or {}
    if per_model:
        # Helper models inside the harness count too.
        rows = per_model.values()
        fresh = sum(r.get("inputTokens", 0) + r.get("cacheCreationInputTokens", 0) for r in rows)
        cached = sum(r.get("cacheReadInputTokens", 0) for r in rows)
        written = sum(r.get("outputTokens", 0) for r in rows)
    else:
        fresh = usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
        cached, written = usage.get("cache_read_input_tokens", 0), usage.get("output_tokens", 0)
    # Credit the model that led the conversation. Helper models can write more text.
    served = speakers.most_common(1)[0][0] if speakers else next(iter(per_model), None)
    return Reply(
        str(result.get("result") or "")[:128_000],
        trace,
        served,
        fresh + cached,
        cached,
        written,
        result.get("total_cost_usd"),
        weekly,
    )


class ClaudeCode:
    """One non-interactive Claude Code run per call, each from a fresh copy."""

    uses_home = True

    def __init__(self, model: str, timeout: int = 600, effort: str | None = None):
        if not shutil.which("bwrap"):
            raise ValueError("install Bubblewrap (bwrap) to run Claude Code in a sandbox")
        if model.startswith("-") or not 1 <= timeout <= 3600:
            raise ValueError("invalid model or timeout")
        self.model, self.timeout, self.effort = model, timeout, effort
        self.binary = claude_binary()
        self.name = "claude-code/" + model
        about = self.binary.stat()
        identity = [str(self.binary), about.st_size, about.st_mtime_ns, model, effort]
        self.fingerprint = hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def check_ready(self) -> None:
        """Fail once with a clear message, not once per trial."""
        try:
            _login()
        except ExecutionError as error:
            raise ValueError(str(error)) from None
        _network()

    def _sandbox(self, root: Path, isolated: bool) -> list[str]:
        command = ["bwrap", "--unshare-all", "--share-net", "--die-with-parent", "--new-session"]
        # pasta runs its command as root in a user namespace, where the client refuses to work.
        command += ["--uid", "1000", "--gid", "1000"]
        command += ["--ro-bind", "/usr", "/usr"]
        for name in ("bin", "sbin", "lib", "lib64"):
            path = Path("/", name)
            if path.is_symlink():
                command += ["--symlink", os.readlink(path), str(path)]
            elif path.exists():
                command += ["--ro-bind", str(path), str(path)]
        command += ["--ro-bind", "/etc", "/etc"]
        command += ["--ro-bind-try", "/nix/store", "/nix/store"]
        resolver = os.path.realpath("/etc/resolv.conf")
        command += ["--ro-bind", str(root / "resolv.conf") if isolated else resolver, resolver]
        command += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home"]
        command += ["--bind", str(root / "home"), HOME]
        command += ["--ro-bind", str(self.binary), "/opt/claude"]
        command += ["--chdir", HOME + "/project", "--setenv", "HOME", HOME]
        command += ["--setenv", "PATH", f"{HOME}/bin:/usr/local/bin:/usr/bin:/bin"]
        command += ["--setenv", "LANG", "C.UTF-8", "--setenv", "DISABLE_AUTOUPDATER", "1"]
        command += ["--setenv", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"]
        return command

    def call(
        self, prompt: str, *, files=None, home=None, options=(), isolated: bool = True
    ) -> tuple[Reply, dict[str, str]]:
        login, network = _login(), _network() if isolated else []
        with tempfile.TemporaryDirectory(prefix="replay-") as folder:
            root = Path(folder)
            project = root / "home/project"
            (root / "home/.claude").mkdir(parents=True)
            project.mkdir()
            write_tree(root / "home", home or {})
            (root / "resolv.conf").write_text(f"nameserver {_DNS}\n")
            if login:
                secret = root / "home/.claude/.credentials.json"
                secret.touch(mode=0o600)
                secret.write_text(json.dumps(login))
            write_tree(project, files or {})
            if files and shutil.which("git"):
                _commit(project)
            command = [
                *network,
                *self._sandbox(root, isolated),
                "/opt/claude",
                "-p",
                "--model",
                self.model,
            ]
            command += ["--output-format", "stream-json", "--verbose", "--no-session-persistence"]
            command += ["--strict-mcp-config", *options]
            if self.effort:
                command += ["--effort", self.effort]
            reply = _parse(_execute(command, prompt.encode(), self.timeout))
            return reply, read_changes(project, files or {})

    def solve(
        self, prompt: str, files: dict[str, str], home: dict[str, str] | None = None
    ) -> Submission:
        home = {**cursor_rules(files), **other_rules(files, home or {}), **(home or {})}
        reply, changes = self.call(
            prompt, files=files, home=home, options=["--dangerously-skip-permissions"]
        )
        return Submission(
            output=reply.text,
            files=changes,
            trace=reply.trace,
            cost_usd=reply.cost_usd,
            served_model=reply.model,
            input_tokens=reply.input_tokens,
            cached_tokens=reply.cached_tokens,
            output_tokens=reply.output_tokens,
        )


def cursor_rules(files: dict[str, str]) -> dict[str, str]:
    """Let Claude Code load always-applied Cursor rules, so their wording can be tested here too."""
    rules = {}
    for name, text in files.items():
        head = re.match(r"---\n(.*?)\n---\n", text, re.S)
        if ".cursor/rules/" in f"/{name}" and name.endswith(".mdc") and head:
            if re.search(r"^alwaysApply:\s*true\s*$", head.group(1), re.M):
                rules[f".claude/rules/{name.replace('/', '-').lstrip('.')}.md"] = text[head.end() :]
    return rules


_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)


def other_rules(files: dict[str, str], home: dict[str, str]) -> dict[str, str]:
    """Import instruction files that Claude Code skips, such as Codex's own, so a fix to them is tested.

    Measured with the real client: it reads AGENTS.md only where no CLAUDE.md sits next to it.
    """
    tree = {name: text for name, text in home.items()} | {f"project/{n}": t for n, t in files.items()}
    loaded = [n for n in tree if n.startswith((".claude/rules/", "project/.claude/rules/"))]
    loaded += ["project/CLAUDE.local.md"]
    for folder in ("", ".claude/", "project/"):
        names = [f"{folder}CLAUDE.md"] + (["project/.claude/CLAUDE.md"] if folder == "project/" else [])
        loaded += [n for n in names if n in tree] or [f"{folder}AGENTS.md"]
    loaded = [name for name in loaded if name in tree]
    for name in loaded:  # Grows while imports are followed.
        for target in re.findall(r"(?:^|(?<=\s))@([~\w./-]+)", _CODE.sub("", tree[name])):
            inside = target.startswith("~/")
            path = (
                target[2:] if inside else os.path.normpath(os.path.join(os.path.dirname(name), target))
            )
            if path in tree and path not in loaded:
                loaded.append(path)
    known = {tree[name] for name in loaded}
    skipped = []
    for name, text in tree.items():
        folder, base = os.path.split(name)
        nested = folder.startswith("project/") and folder not in {"project/.codex", "project/.gemini"}
        if base not in {"AGENTS.md", "AGENTS.override.md", "CLAUDE.md", "GEMINI.md"} or nested:
            continue
        overridden = base == "AGENTS.md" and os.path.join(folder, "AGENTS.override.md") in tree
        if name not in loaded and text not in known and "/skills/" not in name and not overridden:
            skipped.append(f"@~/{name}\n")
            known.add(text)
    return {".claude/rules/other-agents.md": "".join(skipped)} if skipped else {}


def write_tree(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / safe_name(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if text.startswith("#!"):
            path.chmod(0o755)


def read_changes(root: Path, before: dict[str, str]) -> dict[str, str]:
    """Collect new and changed text files. Never follow a link the agent created."""
    if root.is_symlink():
        raise ExecutionError("the agent replaced its project folder with a link")
    changed, size = {}, 0
    for folder, names, files in os.walk(root):
        names[:] = sorted(n for n in names if n not in _SKIPPED)
        for name in sorted(files):
            path = Path(folder, name)
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES // 2:
                continue
            try:
                text = path.read_text()
                key = safe_name(str(path.relative_to(root)))
            except (OSError, ValueError):
                continue
            if "\0" in text or before.get(key) == text:
                continue
            size += len(text)
            if len(changed) == 128 or size > MAX_BYTES // 2:
                raise ExecutionError("the agent changed more than 128 files or 1 MiB")
            changed[key] = text
    return changed


def _commit(project: Path) -> None:
    """Agents behave differently outside a repository, so give each run a clean one.

    This Git runs outside the sandbox, so it must not read configuration from the task.
    """
    clean = {
        "PATH": os.environ.get("PATH", "/usr/bin"),
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    who = ["-c", "user.name=Replay", "-c", "user.email=replay@localhost", "-c", "commit.gpgsign=false"]
    steps = (
        ["init", "-q", "-b", "main", "--template="],
        ["add", "-Af"],
        ["commit", "-qm", "Starting state"],
    )
    try:
        for args in steps:
            subprocess.run(["git", *who, *args], cwd=project, env=clean, check=True, timeout=30)
    except subprocess.SubprocessError:
        raise ExecutionError("could not create the starting repository") from None


def _execute(command: list[str], prompt: bytes, timeout: int) -> bytes:
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as stdin:
        stdin.write(prompt)
        stdin.seek(0)
        # The prompt goes through a file, so it never appears in the process list.
        proc = subprocess.Popen(
            command,
            stdin=stdin,
            stdout=out,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            # So does a key. The sandbox inherits exactly these names and sets the rest itself.
            env={k: v for k in ("PATH", *_AUTH) if (v := os.environ.get(k))},
        )
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise TimeoutError("Claude Code exceeded wall time") from None
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        if out.tell() > 64 * MAX_BYTES:
            raise ExecutionError("Claude Code produced too much output")
        out.seek(0)
        raw = out.read()
        if not raw:
            raise ExecutionError(f"Claude Code did not start (exit {proc.returncode})")
        return raw
