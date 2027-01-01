from pathlib import Path

import pytest
from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.index import Index
from agent_replay.mining import SignalCache, mine_index, mine_session, session_page
from agent_replay.models import select_models
from agent_replay.report import render_report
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


@pytest.mark.parametrize(
    ("last", "unfinished"),
    [
        ("/exit", False),
        ("<command-name>/model</command-name>\n<command-args>opus</command-args>", False),
        ("/review the cart", True),
        ("/exitcode is wrong, fix it", True),
    ],
)
def test_client_commands_need_no_answer(tmp_path, last, unfinished):
    done = [
        ("user", "Fix the cart."),
        {"kind": "output", "text": "Fixed.", "final": True},
        ("user", last),
    ]
    rows = [
        {"id": "claude:a", "source": "claude-code", "messages": done},
        {"id": "claude:b", "source": "claude-code", "messages": [done[0], ("user", last)]},
        {"id": "claude:c", "source": "claude-code", "messages": [*done, ("user", "No, that's wrong.")]},
    ]
    idx = Index.open(write_index(tmp_path / "index.db", rows))
    found = {c: {h.category: h.prompt_seq for h in mine_session(idx, f"claude:{c}")} for c in "abc"}
    assert (FailureCategory.INCOMPLETE in found["a"]) is unfinished
    # A prompt that was never answered stays open, and a correction belongs to the real request.
    assert found["b"][FailureCategory.INCOMPLETE] == (1 if unfinished else 0)
    assert found["c"][FailureCategory.USER_CORRECTION] == (2 if unfinished else 0)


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


def test_labelled_signals_and_confounders(tmp_path):
    cases = [
        ("tool_result", "[exit 0]\nOK", set()),
        ("tool_result", "[exit -1]\nStopped", {"tool_error"}),
        ("tool_result", "[error] FAILED test_math.py::test_sum", {"tool_error", "test_failure"}),
        ("tool_result", "[failed] FAIL src/example.test.ts", {"tool_error", "test_failure"}),
        ("tool_result", "[error] service unavailable", {"tool_error"}),
        ("tool_result", "[failed] blocked", {"tool_error"}),
        ("event", "Run failed: stopped", {"turn_aborted"}),
        ("event", "Run completed", set()),
        ("event", "runtime.error", {"api_error"}),
        ("event", "context-compaction", {"context_pressure"}),
        ("tool_result", "Process exited with code 1", {"tool_error"}),
        ("tool_result", "exit_code: 0\n42 passed, 0 failed", set()),
        ("tool_result", "ensure failed payments are retried", set()),
        ("tool_result", "12 failed, 2 passed", {"test_failure"}),
        ("tool_result", "Permission denied: file", {"permission_denied"}),
        ("tool_result", "ENOENT file", {"missing_path"}),
        ("event", "API error: limit", {"api_error"}),
        ("event", "Turn aborted", {"turn_aborted"}),
        ("event", "Turn ended (success)", set()),
        ("event", "Conversation compacted", {"context_pressure"}),
        ("user", "That's wrong, try again", {"user_correction"}),
        ("user", "I already told you to run them. Why are you asking?", {"user_correction"}),
        ("user", "Why do you think the build is slow?", set()),
        ("output", "The email displays AssertionError", set()),
    ]
    sessions = [
        {
            "id": f"fixture-{i}",
            "source": "t3",
            "messages": [
                ("user", "Fix the incorrect failed test"),
                (kind, text),
                {"kind": "output", "text": "done", "final": True},
            ],
        }
        for i, (kind, text, _) in enumerate(cases)
    ]
    idx = Index.open(write_index(tmp_path / "index.db", sessions))
    for i, (_, text, labels) in enumerate(cases):
        assert {h.category.value for h in mine_session(idx, f"fixture-{i}")} == labels, text


def test_count_distinct_affected_sessions_and_invalidate(tmp_path):
    import sqlite3

    from agent_replay.mining import SignalCache

    db = write_index(
        tmp_path / "index.db",
        [
            {"id": f"fixture-{i}", "source": "cursor", "messages": [("tool_result", "exit code 2")] * 2}
            for i in range(1000)
        ],
    )
    cache = SignalCache()
    idx = Index.open(db)
    report = mine_index(idx, source="cursor", cache=cache)
    assert report.by_category == {"tool_error": 1000}
    assert report.hit_counts == {"tool_error": 2000}
    assert not mine_index(idx, source="gemini").sessions
    assert len(mine_index(idx, limit=4, cache=cache).sessions) == 4
    idx.close()
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE messages SET inherited=1 WHERE session_id='fixture-0'")
        conn.execute("UPDATE sessions SET content_version=2 WHERE id='fixture-0'")
    assert mine_index(Index.open(db), cache=cache).by_category == {"tool_error": 999}


def test_correction_points_to_previous_prompt(tmp_path):
    hit = next(
        h
        for h in mine_session(_index(tmp_path), "claude:fixture-tool-error")
        if h.category == FailureCategory.USER_CORRECTION
    )
    assert hit.prompt_seq == 0 and hit.seq == 4


def test_only_page_evidence_is_materialized_and_cache_keeps_no_excerpts(tmp_path):
    from agent_replay.mining import SignalCache

    idx = _index(tmp_path)
    cache = SignalCache()
    report = mine_index(idx, cache=cache, evidence=False)
    report.load_evidence(idx, category=FailureCategory.TEST_FAILURE, limit=1, hits_per_session=1)
    visible = [h for s in report.sessions for h in s.hits if h.evidence and h.kind == "tool_result"]
    assert len(visible) == 1 and "FAILED" in visible[0].evidence
    assert "FAILED" not in str(cache.entries)
    assert mine_index(idx, cache=cache).summary() == report.summary()


def test_archive_path_is_a_literal_path_even_with_sqlite_uri_characters(tmp_path, monkeypatch):
    from contextlib import closing

    def archive(dir_name, sid):
        return write_index(
            tmp_path / dir_name / "index.db",
            [{"id": sid, "source": "codex", "messages": [("user", "fixture archive")]}],
        )

    archive("review folder", "different")
    for directory in ("review%20folder", "review#folder", "review?folder", "review & résumé"):
        db = archive(directory, "selected")
        monkeypatch.setenv("AGENT_REPLAY_DB", str(db))
        with closing(Index.open()) as idx:
            assert [s["id"] for s in idx.visible_sessions()] == ["selected"]
            assert idx.conn.execute("PRAGMA query_only").fetchone()[0] == 1
            assert Path(idx.conn.execute("PRAGMA database_list").fetchone()[2]) == db
        assert not (tmp_path / "review").exists()


def test_only_turns_of_models_in_scope_are_counted(tmp_path):
    """A session that switched models also holds turns of a model the report left out."""
    answer = {"kind": "output", "text": "Done.", "final": True}
    messages = [
        ("user", "Fix the test."),
        ("tool_result", "3 failed, 1 passed"),
        {**answer, "model": "claude-opus-4-1"},
        ("user", "Fix the build."),
        ("tool_result", "2 failed, 1 passed"),
        {**answer, "model": "claude-opus-5-5"},
    ]
    row = {"source": "claude", "model": "claude-opus-5-5", "messages": messages}
    mixed = {**row, "id": "mixed", "models": ["claude-opus-4-1", "claude-opus-5-5"]}
    idx = Index.open(write_index(tmp_path / "index.db", [mixed]))
    scope = select_models(idx, available=[])
    report = mine_index(idx, selection=scope)
    assert [(h.seq, h.model) for h in report.sessions[0].hits] == [(4, "claude-opus-5-5")]
    assert report.hits_out_of_scope == 1 and "Left out 1 signals" in render_report(report)
    page = session_page(idx, SignalCache(), "mixed", None, 0, 10, scope)
    assert page["hit_count"] == 1
    everything = mine_index(idx, selection=select_models(idx, all_models=True))
    assert len(everything.sessions[0].hits) == 2
