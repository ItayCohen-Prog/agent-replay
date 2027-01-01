"""Guardrails: fixtures stay synthetic, and replay never writes the index."""

from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.index import Index, mask
from agent_replay.mining import mine_index


def test_fixture_ids_are_marked_synthetic():
    for sess in FIXTURE_SESSIONS:
        assert "fixture" in sess["id"]
        blob = " ".join(m[1] if isinstance(m, tuple) else m["text"] for m in sess["messages"])
        assert "BEGIN " not in blob  # no private-key material
        assert "@" not in blob or "fixture" in sess["id"]


def test_index_open_is_read_only(tmp_path):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    idx = Index.open(db)
    mine_index(idx)
    # A write through the replay handle must fail; the collector owns writes.
    try:
        idx.conn.execute("INSERT INTO meta(key, value) VALUES ('x', 'y')")
    except Exception:
        return
    raise AssertionError("replay index connection allowed a write")


def test_passwords_in_addresses_are_masked():
    text = mask("postgres://bob:canary@db/x, redis://:canary@host:6379 and https://host:8080/a@b")
    assert "canary" not in text and "postgres://bob:[redacted]@db/x" in text
    assert "https://host:8080/a@b" in text


def test_mask_before_clipping_and_search_returns_only_metadata(tmp_path):
    import pytest

    from agent_replay.mining import mine_session
    from agent_replay.report import render_report

    db = write_index(
        tmp_path / "index.db",
        [
            *FIXTURE_SESSIONS,
            {
                "id": "fixture-private",
                "source": "cursor",
                "title": "token=hiddenValue",
                "messages": [
                    ("user", "pineapple secret text"),
                    ("tool_result", 'Error: {"api_key":"hiddenValue"} Bearer hiddenValue'),
                ],
            },
        ],
    )
    idx = Index.open(db)
    with pytest.raises(KeyError):
        mine_session(idx, "claude:fixture-hidden")
    assert "hiddenValue" not in render_report(mine_index(idx))
    items = idx.search_sessions("pineapple")
    assert len(items) == 1 and "pineapple" not in str(items) and "hiddenValue" not in str(items)
    assert idx.search_sessions("Hidden mirror") == []
