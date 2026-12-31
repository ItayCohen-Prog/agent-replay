from pathlib import Path

from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.index import Index
from agent_replay.mining import mine_index
from agent_replay.report import render_report
from agent_replay.suggestions import suggest_config


def test_report_lists_top_categories_and_sessions(tmp_path):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    report = mine_index(Index.open(db))
    text = render_report(report)
    assert "Agent Replay failure report" in text
    assert "Sessions scanned: 4" in text
    assert "tool_error" in text
    assert "claude:fixture-tool-error" in text
    assert "claude:fixture-hidden" not in text
    assert "claude:fixture-ok" not in text
    assert "Add a health check" not in text


def test_suggestions_target_config_files(tmp_path):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    report = mine_index(Index.open(db))
    md = suggest_config(report, target="all")
    assert "CLAUDE.md" in md
    assert "AGENTS.md" in md
    assert ".cursor/rules" in md
    # Advice is grounded in observed categories.
    assert "test" in md.lower()
    assert "read" in md.lower() or "path" in md.lower()


def test_suggestions_for_empty_report():
    from agent_replay.mining import FailureReport

    empty = FailureReport(sessions_scanned=0, sessions_with_failures=0, by_category={}, sessions=[])
    md = suggest_config(empty, target="claude")
    assert "No recurring failures" in md
