from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.index import Index
from agent_replay.mining import mine_index
from agent_replay.report import render_report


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


def test_report_names_the_models_in_scope(tmp_path):
    from agent_replay.models import select_models

    idx = Index.open(write_index(tmp_path / "index.db", FIXTURE_SESSIONS))
    selection = select_models(idx, use=["gpt-fixture"])
    report = mine_index(idx, selection=selection)
    text = render_report(report)
    assert "gpt-fixture [gpt]  requested" in text and "Sessions scanned: 1" in text
    assert "Skipped 3 sessions" in text
    assert report.summary()["models"]["sessions_excluded"] == 3
