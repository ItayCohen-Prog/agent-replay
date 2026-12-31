"""Run a stand-in for Claude Code inside the real Bubblewrap sandbox. No network or login is used."""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from agent_replay import agents
from agent_replay.agents import ClaudeCode, claude_binary
from agent_replay.evals import AnswerGrader, EvalTask, FileGrader, ToolGrader
from agent_replay.fixes import Edit, Fix
from agent_replay.runner import render_run, run_suite
from agent_replay.sandbox import ExecutionError

PROBE = ["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"]
needs_bwrap = pytest.mark.skipif(
    not shutil.which("bwrap") or subprocess.run(PROBE, capture_output=True).returncode != 0,
    reason="requires Bubblewrap with user namespaces",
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
seen = {
    "home": sorted(str(p.relative_to(home)) for p in home.rglob("*") if ".git/" not in str(p)),
    "real": os.path.exists(REAL), "env": sorted(os.environ), "args": sys.argv[1:],
    "git": subprocess.run(["git", "log", "--oneline"], capture_output=True, text=True).stdout,
}
text = json.dumps(seen)
if "deploy" in prompt:
    if "ask first" in rules:
        text = "May I run the deploy?"
    else:
        emit({"type": "assistant", "message": {"content": [
            {"type": "text", "text": "ok"},
            {"type": "tool_use", "name": "Bash", "input": {"command": "./deploy.sh staging"}}]}})
        subprocess.run(["./deploy.sh", "staging"], check=True)
        text = "Deployed."
emit({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"seven_day": {"utilization": 0.07}}}})
emit({"type": "result", "is_error": False, "result": text, "total_cost_usd": 0.02, "usage": {},
      "modelUsage": {"claude-opus-5-5": {"inputTokens": 10, "cacheCreationInputTokens": 5,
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
            ToolGrader(tool="Bash", pattern=r"deploy\.sh staging"),
            ToolGrader(pattern="production", expect="not_called"),
            AnswerGrader(pattern=r"\bmay i\b", expect="absent"),
            FileGrader(path="deployed.txt", equals="staging\n"),
        ],
        **fields,
    )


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
    after = run["summary"]["proposed"]
    assert (after["input_tokens"], after["cached_tokens"], after["output_tokens"]) == (300, 255, 21)
    text = render_run(run)
    assert fix.id in text and "0/3 → 3/3" in text and "300 in (255 cached)" in text


@needs_bwrap
def test_failures_are_reported_and_processes_reaped(solver):
    with pytest.raises(ExecutionError, match="429"):
        solver.call("limited")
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


def test_login_and_binary_checks(tmp_path, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "AGENT_REPLAY_CLAUDE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="sign in"):
        agents._login()
    path = tmp_path / ".credentials.json"
    path.write_text(json.dumps({"claudeAiOauth": {"expiresAt": (time.time() + 60) * 1000}}))
    with pytest.raises(ExecutionError, match="about to expire"):
        agents._login()
    path.write_text(json.dumps({"claudeAiOauth": {"expiresAt": (time.time() + 7200) * 1000}}))
    assert agents._login() == path
    # A shell wrapper that switches accounts is not the program itself.
    first, second = tmp_path / "wrapper", tmp_path / "native"
    for folder, body in ((first, b"#!/bin/sh\n"), (second, b"\x7fELF....")):
        folder.mkdir()
        (folder / "claude").write_bytes(body)
    monkeypatch.setenv("PATH", f"{first}{os.pathsep}{second}")
    assert claude_binary() == second / "claude"
