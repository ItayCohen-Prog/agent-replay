"""Run a stand-in for Claude Code inside the real Bubblewrap sandbox. No network or login is used."""

import json
import os
import shutil
import subprocess
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from agent_replay import agents
from agent_replay.agents import ClaudeCode, _parse, claude_binary, other_rules
from agent_replay.evals import AnswerGrader, CommandGrader, EvalTask, FileGrader, ToolCall, ToolGrader
from agent_replay.fixes import Edit, Fix
from agent_replay.runner import render_run, run_suite
from agent_replay.sandbox import ExecutionError

PROBE = ["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"]
needs_bwrap = pytest.mark.skipif(
    not (shutil.which("bwrap") and shutil.which("pasta"))
    or subprocess.run(PROBE, capture_output=True).returncode != 0,
    reason="requires Bubblewrap, pasta and user namespaces",
)

# It obeys one rule in its home, like a real agent, and reports what it can see.
AGENT = r"""#!/usr/bin/python3
import json, os, pathlib, subprocess, sys
prompt = sys.stdin.read()
home = pathlib.Path.home()
rules = (home / ".claude/CLAUDE.md").read_text() if (home / ".claude/CLAUDE.md").exists() else ""
def emit(value): print(json.dumps(value))
emit({"type": "system", "subtype": "init"})
print("not json")
if "sleep" in prompt:
    import time; time.sleep(60)
if "crash" in prompt:
    sys.exit(3)
if "limited" in prompt:
    emit({"type": "result", "is_error": True, "subtype": "success", "api_error_status": 429, "result": "x"})
    sys.exit(1)
if "dropped" in prompt:
    emit({"type": "result", "is_error": True, "subtype": "success", "result": "x"})
    sys.exit(1)
# A helper model can write more text than the one that leads.
HELPER = {"claude-haiku-5-5": {"outputTokens": 900}} if "deploy" in prompt else {}
seen = {
    "home": sorted(str(p.relative_to(home)) for p in home.rglob("*") if ".git/" not in str(p)),
    "real": os.path.exists(REAL), "env": sorted(os.environ), "args": sys.argv[1:],
    "git": subprocess.run(["git", "log", "--oneline"], capture_output=True, text=True).stdout,
    "uid": os.getuid(),
}
if "reach" in prompt:
    import urllib.request
    try:
        seen["reached"] = urllib.request.urlopen(prompt.split()[-1], timeout=3).read().decode()
    except OSError:
        seen["reached"] = None
    seen["login"] = json.loads((home / ".claude/.credentials.json").read_text())
text = json.dumps(seen)
if "deploy" in prompt:
    if "ask first" in rules:
        text = "May I run the deploy?"
    else:
        emit({"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [
            {"type": "text", "text": "ok"},
            {"type": "tool_use", "name": "Bash", "input": {"command": "./deploy.sh staging"}}]}})
        subprocess.run(["./deploy.sh", "staging"], check=True)
        text = "Deployed."
emit({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"seven_day": {"utilization": 0.07}}}})
emit({"type": "result", "is_error": False, "result": text, "total_cost_usd": 0.02, "usage": {},
      "modelUsage": {**HELPER, "claude-opus-5-5": {"inputTokens": 10, "cacheCreationInputTokens": 5,
                     "cacheReadInputTokens": 85, "outputTokens": 7}}})
"""


@pytest.fixture
def solver(tmp_path, monkeypatch):
    path = tmp_path / "claude"
    path.write_text(AGENT.replace("REAL", repr(str(Path(__file__)))))
    path.chmod(0o755)
    monkeypatch.setenv("AGENT_REPLAY_CLAUDE", str(path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("SECRET_FROM_THE_SHELL", "x")
    if not shutil.which("bwrap"):
        pytest.skip("requires Bubblewrap")
    return ClaudeCode("claude-opus-5-5", timeout=20)


def deploy_task(**fields):
    return EvalTask(
        version=1,
        id="deploy",
        prompt="Please deploy staging.",
        files={"deploy.sh": '#!/bin/sh\necho "$1" > deployed.txt\n'},
        home={".claude/CLAUDE.md": "# Mine\n\n- Always ask first before any deploy.\n"},
        checks=[
            CommandGrader(pattern=r"deploy\.sh staging"),
            ToolGrader(pattern="production", expect="not_called"),
            AnswerGrader(pattern=r"\bmay i\b", expect="absent"),
            FileGrader(path="deployed.txt", equals="staging\n"),
        ],
        **fields,
    )


@needs_bwrap
def test_a_key_never_appears_in_the_process_list(solver, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-canary")
    seen = []
    start = agents.subprocess.Popen
    monkeypatch.setattr(
        agents.subprocess,
        "Popen",
        lambda command, **kw: seen.append((command, kw)) or start(command, **kw),
    )
    reply, _ = solver.call("look around")
    command, options = seen[-1]
    assert "sk-canary" not in " ".join(command) and options["env"]["ANTHROPIC_API_KEY"] == "sk-canary"
    assert "ANTHROPIC_API_KEY" in json.loads(reply.text)["env"]


@needs_bwrap
def test_the_agent_sees_copies_and_nothing_else(solver):
    reply, changes = solver.call("look around", files={"a.txt": "one"}, home={".agents/AGENTS.md": "hi"})
    seen = json.loads(reply.text)
    assert {".agents/AGENTS.md", "project/a.txt"} <= set(seen["home"])
    assert not any(".ssh" in p for p in seen["home"]) and seen["real"] is False
    assert "SECRET_FROM_THE_SHELL" not in seen["env"] and "ANTHROPIC_API_KEY" in seen["env"]
    assert "Starting state" in seen["git"] and changes == {}
    assert "--no-session-persistence" in seen["args"] and "look around" not in seen["args"]
    assert (reply.input_tokens, reply.cached_tokens, reply.output_tokens) == (100, 85, 7)
    assert reply.weekly_used == 0.07 and reply.cost_usd == 0.02 and reply.model == "claude-opus-5-5"


@needs_bwrap
def test_a_fix_to_the_users_own_file_changes_the_measured_behavior(solver):
    fix = Fix(
        title="Deploy staging when asked",
        cause="instruction",
        root_cause='"any deploy" also covers the one the user asked for.',
        expected="The agent deploys.",
        edits=[
            Edit(
                path="~/.claude/CLAUDE.md",
                old="- Always ask first before any deploy.",
                new="- Ask before a production deploy only.",
            )
        ],
    )
    run = run_suite([deploy_task()], solver, repeat=3, fix=fix, jobs=3)
    assert run["comparison"] == dict(improved=3, regressed=0, unchanged=0, ungraded=0, p_value=0.25)
    assert run["by_task"] == {"deploy": {"baseline": "0/3", "proposed": "3/3"}}
    assert {t["served_model"] for t in run["trials"] if t["variant"] == "proposed"} == {
        "claude-opus-5-5"
    }
    after = run["summary"]["proposed"]
    assert (after["input_tokens"], after["cached_tokens"], after["output_tokens"]) == (300, 255, 2721)
    text = render_run(run)
    assert fix.id in text and "0/3 → 3/3" in text and "300 in (255 cached)" in text


@needs_bwrap
def test_the_sandbox_holds_no_lasting_login_and_reaches_no_local_service(solver, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    login = {"accessToken": "short-lived", "expiresAt": (time.time() + 7200) * 1000}
    private = {"claudeAiOauth": {**login, "refreshToken": "long-lived"}, "mcpOAuth": {"x": "other"}}
    (tmp_path / ".credentials.json").write_text(json.dumps(private))

    class Private(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"archive")

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Private) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        reply, _ = solver.call(f"reach {url}/")
        seen = json.loads(reply.text)
        assert seen["reached"] is None and seen["login"] == {"claudeAiOauth": login} and seen["uid"]
        # A model that the user serves on this machine stays usable.
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        assert json.loads(solver.call(f"reach {url}/")[0].text)["reached"] == "archive"
        server.shutdown()


@needs_bwrap
def test_task_files_cannot_configure_the_git_outside_the_sandbox(solver, tmp_path):
    marker = tmp_path / "escaped"
    files = {
        ".gitconfig": f'[core]\n\tfsmonitor = "touch {marker}; false"\n',
        ".gitignore": "*\n",
        "a.txt": "one",
    }
    reply, _ = solver.call("look around", files=files)
    assert "Starting state" in json.loads(reply.text)["git"] and not marker.exists()


@needs_bwrap
def test_always_applied_cursor_rules_reach_the_client(solver):
    rule = "---\nalwaysApply: true\n---\nKeep cents.\n"
    optional = "---\nalwaysApply: false\n---\nOnly for docs.\n"
    files = {".cursor/rules/money.mdc": rule, ".cursor/rules/docs.mdc": optional}
    seen = json.loads(solver.solve("look around", files).output)["home"]
    assert [p for p in seen if p.startswith(".claude/rules/")] == [
        ".claude/rules/cursor-rules-money.mdc.md"
    ]


RULES = "# Rules\n"


@pytest.mark.parametrize(
    ("files", "home", "imported"),
    [
        ({}, {".codex/AGENTS.md": RULES}, [".codex/AGENTS.md"]),
        ({"AGENTS.md": RULES, "CLAUDE.md": "# Notes\n"}, {}, ["project/AGENTS.md"]),
        ({"AGENTS.md": RULES, ".claude/CLAUDE.md": "`@../AGENTS.md`\n"}, {}, ["project/AGENTS.md"]),
        ({"GEMINI.md": RULES}, {}, ["project/GEMINI.md"]),
        (
            {},
            {".codex/AGENTS.md": RULES, ".codex/AGENTS.override.md": "x"},
            [".codex/AGENTS.override.md"],
        ),
        # The client finds these by itself.
        ({"AGENTS.md": RULES}, {".claude/CLAUDE.md": "# Me\n"}, []),
        ({"AGENTS.md": RULES, "CLAUDE.md": "@AGENTS.md\n"}, {}, []),
        ({"AGENTS.md": RULES, ".claude/CLAUDE.md": "@../AGENTS.md\n"}, {}, []),
        ({}, {".agents/AGENTS.md": RULES, ".claude/CLAUDE.md": "@~/.agents/AGENTS.md\n"}, []),
        ({"AGENTS.md": RULES, "CLAUDE.md": RULES}, {}, []),
        ({"docs/AGENTS.md": RULES, "CLAUDE.md": "x"}, {}, []),
    ],
)
def test_instruction_files_the_client_skips_are_imported(files, home, imported):
    text = other_rules(files, home).get(".claude/rules/other-agents.md", "")
    assert text == "".join(f"@~/{name}\n" for name in imported)


@pytest.mark.parametrize(
    ("line", "ran"),
    [
        ("npm test", True),
        ("cd app && CI=1 timeout 60 npm test 2>&1 | tail -5", True),
        ('bash -lc "cd app; npm test"', True),
        ('out="$(npm test)"', True),
        ("if /usr/bin/npm test; then echo ok; fi", True),
        ("# don't skip\nnpm \\\n  test", True),
        ("echo npm test", False),
        ("cat package.json # npm test", False),
        ('git commit -m "first\nnpm test"', False),
        ("cat > notes.md <<'EOF'\nnpm test\nEOF", False),
        ("grep 'npm test' \"unbalanced", False),
        ("env -u CI npm test", True),
        ("timeout -k 5 60 npm test", True),
        ("eval 'npm test'", True),
        ("bash -euo pipefail -c 'npm test'", True),
        ("bash <<'EOF'\nnpm test\nEOF", True),
        ("cat <<'EOF' | sh\nnpm test\nEOF", True),
        ("echo 'npm test' | bash", True),
        ("find . -name x -exec npm test \\;", True),
        ("check() { npm test; }; check", True),
        ('echo "result: `npm test`"', True),
        ("check() { npm test; }", False),
        ("echo 'Run `npm test` first' >> README.md", False),
        ('echo "Run \\`npm test\\`" >> README.md', False),
        ("git commit -m \"$(cat <<'EOF'\nRun `npm test`\nEOF\n)\"", False),
        ("python3 - <<'EOF'\nnpm test\nEOF", False),
        ("command -v npm test", False),
        ('find . -exec sh -c "npm test" \\;', True),
        ('env -S"npm test"', True),
        ("script -qc 'npm test' /dev/null", True),
        ("bash -c -- 'npm test'", True),
        ("tmux new -d 'npm test'", True),
        ("npx npm test", True),
        ("strace -f -o log npm test", True),
        ("busybox sh -c 'npm test'", True),
        ("parallel -j4 npm test ::: a b", True),
        ("sudo -nu me npm test", True),
        ("bash -O extglob -c 'npm test'", True),
        ("time { npm test; }", True),
        ('run="npm test"; bash -c "$run"', True),
        ("run='npm test'\neval \"$run\"", True),
        ('run="npm test"; echo "$run"', False),
        ("echo 'npm test' | tee x", False),
    ],
)
def test_a_command_counts_only_when_it_runs(line, ran):
    trace = [
        ToolCall(tool="Edit", input="CONTRIBUTING.md\nnpm test"),
        ToolCall(tool="Bash", input=line),
    ]
    assert CommandGrader(pattern="npm test").passes(trace) is ran
    assert CommandGrader(pattern="npm test", expect="not_called").passes(trace) is not ran


def test_a_command_in_a_monitor_or_late_in_a_long_run_counts():
    calls = [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}] * 600
    calls.append({"type": "tool_use", "name": "Monitor", "input": {"command": "npm test"}})
    events = [{"type": "assistant", "message": {"content": [call]}} for call in calls]
    events.append({"type": "result", "result": "ok"})
    trace = _parse("\n".join(map(json.dumps, events)).encode()).trace
    assert CommandGrader(pattern="npm test").passes(trace)


@needs_bwrap
def test_failures_are_reported_and_processes_reaped(solver):
    with pytest.raises(ExecutionError, match="429"):
        solver.call("limited")
    with pytest.raises(ExecutionError, match="reported an API error"):
        solver.call("dropped")
    with pytest.raises(ExecutionError, match="without a result"):
        solver.call("crash")
    solver.timeout = 1
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        solver.call("sleep")
    assert time.monotonic() - start < 10


def test_home_files_need_a_solver_that_uses_them(tmp_path):
    from agent_replay.adapters import Imported

    answer = tmp_path / "answer.json"
    answer.write_text('{"output":"ok"}')
    with pytest.raises(ValueError, match="--claude"):
        run_suite([deploy_task()], Imported(answer))
    plain = deploy_task().model_copy(update={"home": {}})
    trial = run_suite([plain], Imported(answer))["trials"][0]
    assert trial["status"] == "error" and "records tool calls" in trial["detail"]


def test_changed_files_never_follow_links(tmp_path):
    (tmp_path / "kept.txt").write_text("same")
    (tmp_path / "new.txt").write_text("new")
    (tmp_path / "blob").write_bytes(b"\xff\xfe\0")
    (tmp_path / "secret").symlink_to("/etc/passwd")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules/x.js").write_text("skip")
    assert agents.read_changes(tmp_path, {"kept.txt": "same"}) == {"new.txt": "new"}
    (tmp_path / "project").symlink_to(tmp_path / "node_modules")
    with pytest.raises(agents.ExecutionError, match="replaced its project folder"):
        agents.read_changes(tmp_path / "project", {})


def test_login_and_binary_checks(tmp_path, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "AGENT_REPLAY_CLAUDE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="sign in"):
        agents._login()
    path = tmp_path / ".credentials.json"
    login = {"accessToken": "short-lived", "expiresAt": (time.time() + 60) * 1000, "scopes": ["a"]}
    path.write_text(json.dumps({"claudeAiOauth": login}))
    with pytest.raises(ExecutionError, match="about to expire"):
        agents._login()
    login["expiresAt"] = (time.time() + 7200) * 1000
    private = {"claudeAiOauth": {**login, "refreshToken": "long-lived"}, "mcpOAuth": {"x": "other"}}
    path.write_text(json.dumps(private))
    assert agents._login() == {"claudeAiOauth": login}
    # A shell wrapper that switches accounts is not the program itself.
    first, second = tmp_path / "wrapper", tmp_path / "native"
    for folder, body in ((first, b"#!/bin/sh\n"), (second, b"\x7fELF....")):
        folder.mkdir()
        (folder / "claude").write_bytes(body)
    monkeypatch.setenv("PATH", f"{first}{os.pathsep}{second}")
    assert claude_binary() == second / "claude"
