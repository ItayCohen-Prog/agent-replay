"""Read-only access to a Session Viewer index."""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

from session_viewer.config import load_config
from session_viewer.db import connect_reader

_FTS_TOKEN = re.compile(r"[\w\u0590-\u05FF][\w\u0590-\u05FF.'-]*")


class IndexMissing(FileNotFoundError):
    """Raised when the Session Viewer index has not been built yet."""


def default_db_path() -> Path:
    override = os.environ.get("AGENT_REPLAY_DB")
    if override:
        return Path(override)
    data_dir = os.environ.get("SESSION_VIEWER_DATA_DIR")
    if data_dir:
        return Path(data_dir) / "index.db"
    return load_config().db_path


def fts_query(q: str) -> str:
    terms = _FTS_TOKEN.findall(q)
    return " ".join(f'"{t}"' for t in terms[:12])


class Index:
    """A query-only handle on ``index.db``."""

    def __init__(self, conn: sqlite3.Connection, path: Path):
        self.conn = conn
        self.path = path

    @classmethod
    def open(cls, path: Path | None = None) -> Index:
        path = Path(path) if path is not None else default_db_path()
        if not path.is_file():
            raise IndexMissing(f"index not found at {path}; run `session-viewer run` first")
        return cls(connect_reader(path), path)

    def close(self) -> None:
        self.conn.close()

    def visible_sessions(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT id, source, harness, provider, model, title, project, n_messages, hidden "
            "FROM sessions WHERE n_messages > 0 AND hidden=0 ORDER BY updated_at DESC"
        ).fetchall()

    def session(self, session_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT id, source, harness, provider, model, title, project, n_messages, hidden "
            "FROM sessions WHERE id=?",
            (session_id,),
        ).fetchone()

    def messages(self, session_id: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT seq, kind, final, tool, text FROM messages "
            "WHERE session_id=? AND inherited=0 ORDER BY seq",
            (session_id,),
        ).fetchall()

    def search_sessions(self, query: str, limit: int = 10) -> list[dict]:
        limit = max(1, min(int(limit), 50))
        q = (query or "").strip()
        if not q:
            return []
        hits: dict[str, dict] = {}
        ql = q.lower()
        for row in self.visible_sessions():
            title = row["title"] or ""
            project = row["project"] or ""
            if ql in title.lower() or ql in project.lower() or ql in row["id"].lower():
                hits[row["id"]] = {
                    "session_id": row["id"],
                    "title": title or "(untitled)",
                    "source": row["source"],
                    "project": project,
                    "snippet": title,
                }
        fq = fts_query(q)
        if fq:
            rows = self.conn.execute(
                """SELECT m.session_id, m.text,
                          snippet(messages_fts, 0, '[', ']', '…', 16) AS snip
                   FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid
                   WHERE messages_fts MATCH ? AND m.inherited=0
                   LIMIT ?""",
                (fq, limit * 8),
            ).fetchall()
            visible = {r["id"]: r for r in self.visible_sessions()}
            for r in rows:
                sid = r["session_id"]
                if sid in hits or sid not in visible:
                    continue
                sess = visible[sid]
                hits[sid] = {
                    "session_id": sid,
                    "title": sess["title"] or "(untitled)",
                    "source": sess["source"],
                    "project": sess["project"] or "",
                    "snippet": r["snip"] or (r["text"] or "")[:160],
                }
                if len(hits) >= limit:
                    break
        return list(hits.values())[:limit]
