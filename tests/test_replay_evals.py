from pathlib import Path

import pytest
from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.evals import ContainsGrader, EvalTask, extract_task, load_task, save_task
from agent_replay.index import Index
from agent_replay.runner import ClaudeCodeAdapter, CodexAdapter, GeminiCliAdapter, get_adapter


def test_extract_task_uses_first_user_prompt(tmp_path):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    idx = Index.open(db)
    task = extract_task(idx, "claude:fixture-ok")
    assert task.source_session_id == "claude:fixture-ok"
    assert task.prompt == "Add a /health endpoint that returns ok."
    assert task.harness == "Claude Code CLI"
    assert task.grader.kind == "contains"
    assert "Added GET /health." in task.grader.needles
    assert task.id.startswith("eval-")


def test_extract_task_rejects_unknown_session(tmp_path):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    idx = Index.open(db)
    with pytest.raises(KeyError):
        extract_task(idx, "claude:does-not-exist")


def test_task_roundtrip(tmp_path):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    task = extract_task(Index.open(db), "claude:fixture-ok")
    path = tmp_path / "task.json"
    save_task(task, path)
    loaded = load_task(path)
    assert loaded == task


def test_contains_grader_pass_and_fail():
    task = EvalTask(
        id="eval-x",
        source_session_id="s",
        prompt="p",
        grader=ContainsGrader(needles=["hello", "world"]),
    )
    ok = task.grade("Hello there, world.")
    assert ok.passed is True
    bad = task.grade("hello only")
    assert bad.passed is False
    assert "world" in bad.detail


def test_stub_adapters_are_registered_and_refuse_to_run():
    for name, cls in (
        ("claude-code", ClaudeCodeAdapter),
        ("codex", CodexAdapter),
        ("gemini-cli", GeminiCliAdapter),
    ):
        adapter = get_adapter(name)
        assert isinstance(adapter, cls)
        assert adapter.available() is False
        task = EvalTask(id="eval-x", source_session_id="s", prompt="do the thing")
        with pytest.raises(NotImplementedError, match="not implemented"):
            adapter.run(task, workdir=Path("/tmp"))
