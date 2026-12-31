from pathlib import Path

from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.index import Index
from agent_replay.mining import mine_index, mine_session
from agent_replay.taxonomy import FailureCategory


def _index(tmp_path: Path) -> Index:
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    return Index.open(db)


def test_taxonomy_ids_are_stable():
    ids = [c.value for c in FailureCategory]
    assert ids == [
        "api_error",
        "turn_aborted",
        "tool_error",
        "test_failure",
        "permission_denied",
        "missing_path",
        "user_correction",
        "incomplete",
        "context_pressure",
    ]


def test_successful_session_has_no_failures(tmp_path):
    idx = _index(tmp_path)
    hits = mine_session(idx, "claude:fixture-ok")
    assert hits == []


def test_tool_error_missing_path_and_user_correction(tmp_path):
    idx = _index(tmp_path)
    cats = {h.category for h in mine_session(idx, "claude:fixture-tool-error")}
    assert FailureCategory.TOOL_ERROR in cats
    assert FailureCategory.MISSING_PATH in cats
    assert FailureCategory.USER_CORRECTION in cats


def test_test_failure_and_abort(tmp_path):
    idx = _index(tmp_path)
    cats = {h.category for h in mine_session(idx, "codex:fixture-tests")}
    assert FailureCategory.TEST_FAILURE in cats
    assert FailureCategory.TURN_ABORTED in cats
    assert FailureCategory.INCOMPLETE in cats


def test_api_error_and_compaction(tmp_path):
    idx = _index(tmp_path)
    cats = {h.category for h in mine_session(idx, "gemini:fixture-api")}
    assert FailureCategory.API_ERROR in cats
    assert FailureCategory.CONTEXT_PRESSURE in cats
    assert FailureCategory.INCOMPLETE in cats


def test_hidden_sessions_are_skipped(tmp_path):
    idx = _index(tmp_path)
    report = mine_index(idx)
    ids = {s.session_id for s in report.sessions}
    visible = {row["id"] for row in idx.visible_sessions()}
    assert "claude:fixture-hidden" not in ids
    assert "claude:fixture-hidden" not in visible
    assert "claude:fixture-ok" in visible
    assert report.sessions_scanned == 4
    assert report.sessions_with_failures == 3


def test_mine_index_counts_by_category(tmp_path):
    idx = _index(tmp_path)
    report = mine_index(idx)
    assert report.by_category[FailureCategory.TOOL_ERROR.value] >= 1
    assert report.by_category[FailureCategory.TEST_FAILURE.value] >= 1
    # A hit records the session and a short evidence snippet, never a full dump.
    hit = next(h for s in report.sessions for h in s.hits if h.category == FailureCategory.TEST_FAILURE)
    assert hit.session_id == "codex:fixture-tests"
    assert "FAILED" in hit.evidence
    assert len(hit.evidence) <= 240
