import threading
import time

from session_viewer import collector as collector_mod
from session_viewer import mapper
from session_viewer.config import Config
from session_viewer.db import get_meta, set_meta


def _collector(tmp_path, monkeypatch):
    monkeypatch.setattr(collector_mod, "STATE_DIR", tmp_path / "state")
    cfg = Config(data_dir=tmp_path, archive_dir=tmp_path / "archive", openai_key_file=None)
    return collector_mod.Collector(cfg)


def test_map_rebuild_runs_beside_collection(tmp_path, monkeypatch):
    """A slow rebuild runs on its own thread: the collector keeps writing meanwhile, and
    afterwards sessions embedded during the rebuild stay pending and are placed again."""
    col = _collector(tmp_path, monkeypatch)
    release = threading.Event()
    placed = []

    def slow_rebuild(conn):
        assert conn is not col.conn  # its own connection
        release.wait(10)
        return True

    monkeypatch.setattr(col, "_map_due", lambda: True)
    monkeypatch.setattr(col, "_rebuild", slow_rebuild)
    monkeypatch.setattr(mapper, "place_new_sessions", lambda conn, cfg: placed.append(1) or 0)
    set_meta(col.conn, "map_pending", "30")

    col.start_map_build()
    assert col._map_thread is not None and col._map_thread.is_alive()
    assert col.status.get("map_build_started_at")
    # Collection goes on: the main connection can write while the rebuild runs.
    col.conn.execute("INSERT INTO sessions(id, source) VALUES ('x:1', 'x')")
    set_meta(col.conn, "map_pending", "34")  # four sessions embedded during the rebuild
    col.start_map_build()  # one at a time
    col.finish_map_build()  # still running: nothing recorded
    assert get_meta(col.conn, "map_built_at") is None

    release.set()
    col._map_thread.join(5)
    col.finish_map_build()
    assert col._map_thread is None
    assert float(get_meta(col.conn, "map_built_at")) > 0
    assert get_meta(col.conn, "map_pending") == "4"
    assert placed == [1]
    assert "map_build_started_at" not in col.status


def test_failed_map_rebuild_waits_before_retrying(tmp_path, monkeypatch):
    col = _collector(tmp_path, monkeypatch)
    monkeypatch.setattr(col, "_map_due", lambda: True)
    monkeypatch.setattr(col, "_rebuild", lambda conn: False)
    col.start_map_build()
    col._map_thread.join(5)
    col.finish_map_build()
    assert col._map_retry_at > time.time() + 500
    col.start_map_build()
    assert col._map_thread is None  # not again right away
