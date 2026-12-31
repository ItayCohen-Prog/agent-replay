from pathlib import Path

from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.cli import main
from session_viewer.cli import main as session_viewer_main


def test_session_viewer_cli_still_requires_a_command():
    try:
        session_viewer_main([])
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("session-viewer with no command should exit")


def test_report_cli_prints_failures(tmp_path, capsys, monkeypatch):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    monkeypatch.setenv("AGENT_REPLAY_DB", str(db))
    assert main(["report"]) == 0
    out = capsys.readouterr().out
    assert "Sessions scanned: 4" in out
    assert "tool_error" in out


def test_suggest_cli(tmp_path, capsys, monkeypatch):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    monkeypatch.setenv("AGENT_REPLAY_DB", str(db))
    assert main(["suggest", "--target", "claude"]) == 0
    out = capsys.readouterr().out
    assert "CLAUDE.md" in out


def test_extract_cli_writes_task(tmp_path, capsys, monkeypatch):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    monkeypatch.setenv("AGENT_REPLAY_DB", str(db))
    out_path = tmp_path / "task.json"
    assert main(["extract", "claude:fixture-ok", "-o", str(out_path)]) == 0
    assert out_path.is_file()
    text = out_path.read_text()
    assert "Add a /health endpoint" in text


def test_missing_index_is_a_clear_error(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AGENT_REPLAY_DB", str(tmp_path / "missing.db"))
    assert main(["report"]) == 1
    err = capsys.readouterr().err
    assert "index" in err.lower()
