"""Guardrails: fixtures stay synthetic, and replay never writes the index."""

from pathlib import Path

from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.index import Index
from agent_replay.mining import mine_index


def test_fixture_ids_are_marked_synthetic():
    for sess in FIXTURE_SESSIONS:
        assert "fixture" in sess["id"]
        blob = " ".join(
            m[1] if isinstance(m, tuple) else m["text"] for m in sess["messages"]
        )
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
