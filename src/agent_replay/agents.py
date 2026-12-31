"""Run Claude Code against copied files in a disposable Bubblewrap home.

The agent sees a private copy of the task workspace and of the user-level instruction files in the
task. The real home directory, SSH agent and other processes are hidden. The sandbox needs network
access to reach the model, and the login file is mounted read-only, so only run reviewed tasks.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .evals import MAX_BYTES, Submission, ToolCall, safe_name
from .sandbox import ExecutionError

HOME = "/home/agent"
_SKIPPED = {".git", "__pycache__", "node_modules", ".venv", ".pytest_cache", ".ruff_cache"}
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


def _login() -> Path | None:
    """Refuse a login that expires mid-run. A refresh in the copy could sign the user out."""
    if any(os.environ.get(name) for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")):
        return None
    folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    path = folder / ".credentials.json"
    try:
        expires = json.loads(path.read_text())["claudeAiOauth"]["expiresAt"] / 1000
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("sign in to Claude Code or set ANTHROPIC_API_KEY first") from None
    if expires < time.time() + 900:
        raise ExecutionError("the Claude login is about to expire. Open Claude Code once to renew it")
    return path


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


def _parse(raw: bytes) -> Reply:
    trace, result, weekly = [], None, None
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "assistant":
            for part in event["message"].get("content") or []:
                if part.get("type") == "tool_use":
                    value = json.dumps(part.get("input"), ensure_ascii=False)
                    trace.append(ToolCall(tool=part["name"][:200], input=value[:20_000]))
        elif kind == "rate_limit_event":
            windows = (event.get("rate_limit_info") or {}).get("unifiedWindows") or {}
            seen = (windows.get("seven_day") or {}).get("utilization")
            weekly = seen if isinstance(seen, int | float) else weekly
        elif kind == "result":
            result = event
    if result is None:
        raise ExecutionError("Claude Code ended without a result")
    if result.get("is_error"):
        reason = result.get("api_error_status") or result.get("subtype") or "error"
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
    served = max(per_model, key=lambda n: per_model[n].get("outputTokens", 0), default=None)
    return Reply(
        str(result.get("result") or "")[:128_000],
        trace[:500],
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

    def _sandbox(self, root: Path, login: Path | None) -> list[str]:
        command = ["bwrap", "--unshare-all", "--share-net", "--die-with-parent", "--new-session"]
        command += ["--clearenv", "--ro-bind", "/usr", "/usr"]
        for name in ("bin", "sbin", "lib", "lib64"):
            path = Path("/", name)
            if path.is_symlink():
                command += ["--symlink", os.readlink(path), str(path)]
            elif path.exists():
                command += ["--ro-bind", str(path), str(path)]
        command += ["--ro-bind", "/etc", "/etc"]
        for path in ("/run/systemd/resolve", "/nix/store"):
            command += ["--ro-bind-try", path, path]
        command += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home"]
        command += ["--bind", str(root / "home"), HOME]
        if login:
            command += ["--ro-bind", str(login), HOME + "/.claude/.credentials.json"]
        command += ["--ro-bind", str(self.binary), "/opt/claude"]
        command += ["--chdir", HOME + "/project", "--setenv", "HOME", HOME]
        command += ["--setenv", "PATH", f"{HOME}/bin:/usr/local/bin:/usr/bin:/bin"]
        command += ["--setenv", "LANG", "C.UTF-8", "--setenv", "DISABLE_AUTOUPDATER", "1"]
        command += ["--setenv", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"]
        for name in _AUTH:
            if value := os.environ.get(name):
                command += ["--setenv", name, value]
        return command

    def call(self, prompt: str, *, files=None, home=None, options=()) -> tuple[Reply, dict[str, str]]:
        login = _login()
        with tempfile.TemporaryDirectory(prefix="replay-") as folder:
            root = Path(folder)
            project = root / "home/project"
            (root / "home/.claude").mkdir(parents=True)
            project.mkdir()
            write_tree(root / "home", home or {})
            write_tree(project, files or {})
            if files and shutil.which("git"):
                _commit(project)
            command = [*self._sandbox(root, login), "/opt/claude", "-p", "--model", self.model]
            command += ["--output-format", "stream-json", "--verbose", "--no-session-persistence"]
            command += ["--strict-mcp-config", *options]
            if self.effort:
                command += ["--effort", self.effort]
            reply = _parse(_execute(command, prompt.encode(), self.timeout))
            return reply, read_changes(project, files or {})

    def solve(
        self, prompt: str, files: dict[str, str], home: dict[str, str] | None = None
    ) -> Submission:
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


def write_tree(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / safe_name(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if text.startswith("#!"):
            path.chmod(0o755)


def read_changes(root: Path, before: dict[str, str]) -> dict[str, str]:
    """Collect new and changed text files. Never follow a link the agent created."""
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
    """Agents behave differently outside a repository, so give each run a clean one."""
    clean = {
        "PATH": os.environ.get("PATH", "/usr/bin"),
        "HOME": str(project),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    who = ["-c", "user.name=Replay", "-c", "user.email=replay@localhost", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "Starting state"]):
        subprocess.run(["git", *who, *args], cwd=project, env=clean, check=True, timeout=30)


def _execute(command: list[str], prompt: bytes, timeout: int) -> bytes:
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as stdin:
        stdin.write(prompt)
        stdin.seek(0)
        # The prompt goes through a file, so it never appears in the process list.
        proc = subprocess.Popen(
            command, stdin=stdin, stdout=out, stderr=subprocess.DEVNULL, start_new_session=True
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
