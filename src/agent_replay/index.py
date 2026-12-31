"""Bounded, query-only access to the collector's normalized index."""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

import orjson

from session_viewer.config import load_config
from session_viewer.db import connect_reader
from session_viewer.labeler import redact
from session_viewer.model import to_text


class IndexMissing(FileNotFoundError):
    """The collector hasn't created the selected index yet."""


def default_db_path() -> Path:
    if path := os.environ.get("AGENT_REPLAY_DB"):
        return Path(path)
    if directory := os.environ.get("SESSION_VIEWER_DATA_DIR"):
        return Path(directory) / "index.db"
    return load_config().db_path


_FAILURE_PREFIX = re.compile(r"^(?:\[(?:exit -?[1-9]\d*|failed|error|cancelled|canceled)\]\s*)+", re.I)


def diagnostic_text(text: str, tool: str | None) -> str:
    """Recover line boundaries for mining, without changing the indexed transcript.

    Only inspect a payload after the importer marks a failure. Successful stdout
    can itself be JSON describing another program's results.
    """
    prefix = _FAILURE_PREFIX.match(text)
    if not prefix and tool != "error":
        return text
    payload = text[prefix.end() :] if prefix else text.lstrip()
    if not payload.startswith(("{", "[")):
        return text
    try:
        data = orjson.loads(payload)
    except orjson.JSONDecodeError:
        return text
    if isinstance(data, dict):
        data = data.get("value", data)
    if isinstance(data, dict):
        lines = [
            to_text(data.get(k)) for k in ("content", "output", "text", "stdout", "stderr", "error")
        ]
        body = "\n".join(filter(None, lines))
    else:
        body = to_text(data)
    if not body:
        return text
    return (prefix.group().rstrip() + "\n" if prefix else "") + body


def mask(text: str | None) -> str:
    """Mask before clipping. Snippets can still contain private information."""
    text = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer [redacted]", text or "")
    text = re.sub(
        r"""(?i)(?<![\w-])(["']?[\w-]*(?:password|token|secret|api[_-]?key)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)""",
        r"\1[redacted]",
        text,
    )
    return redact(text)


def excerpt(text: str | None, limit: int = 240) -> str:
    clean = " ".join(mask(text).split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


_COLUMNS = (
    "id, hidden, source, harness, provider, model, title, project, n_messages, updated_at, content_version, "
    "CASE WHEN json_valid(extra) THEN json_extract(extra, '$.prompts_only') END AS prompts_only"
)
_VISIBLE = "n_messages > 0 AND hidden=0"


class Index:
    def __init__(self, conn: sqlite3.Connection, path: Path):
        self.conn = conn
        self.path = path

    @classmethod
    def open(cls, path: Path | None = None) -> Index:
        path = path or default_db_path()
        if not path.is_file():
            raise IndexMissing(f"index not found at {path}; run 'session-viewer run' first")
        conn = connect_reader(path)
        # Keep a consistent view if the collector commits during a report.
        conn.execute("BEGIN")
        return cls(conn, path)

    def close(self) -> None:
        self.conn.close()

    def visible_sessions(self, source=None, project=None, limit=None) -> list[sqlite3.Row]:
        return self.conn.execute(
            f"SELECT {_COLUMNS} FROM sessions WHERE {_VISIBLE} "
            "AND (? IS NULL OR source=?) AND (? IS NULL OR project=?) "
            "ORDER BY updated_at DESC, id LIMIT ?",
            (source, source, project, project, limit if limit is not None else -1),
        ).fetchall()

    def session(self, session_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            f"SELECT {_COLUMNS} FROM sessions WHERE {_VISIBLE} AND id=?", (session_id,)
        ).fetchone()

    def messages(self, session_id: str):
        """Include inbound delegations as prompts, following Indexer.message turn boundaries."""
        return self.conn.execute(
            "SELECT seq, kind, final, tool, CASE WHEN kind!='output' THEN text END AS text "
            "FROM messages WHERE session_id=? AND inherited=0 "
            "AND (kind IN ('user','tool_result','event','output') "
            "OR (kind='agent' AND direction='in')) ORDER BY seq, id",
            (session_id,),
        )

    def turn_model(self, session_id: str, prompt_seq: int) -> str | None:
        """Use only this turn's last recorded respondent, never a later session majority."""
        model = None
        rows = self.conn.execute(
            "SELECT kind,model FROM messages WHERE session_id=? AND inherited=0 AND seq>? "
            "AND (kind IN ('user','tool_call','output') OR (kind='agent' AND direction='in') "
            "OR (kind='event' AND tool IN ('run_status','run_interrupt_request','run_interrupt_result','error'))) "
            "ORDER BY seq,id",
            (session_id, prompt_seq),
        )
        for row in rows:
            if row["kind"] in ("user", "agent"):
                break
            if row["model"] and row["model"] != "<synthetic>":
                model = row["model"]
        return excerpt(model) or None

    def masked_message(self, session_id: str, seq: int, kind: str) -> str:
        row = self.conn.execute(
            "SELECT text,tool FROM messages WHERE session_id=? AND seq=? AND kind=? AND inherited=0",
            (session_id, seq, kind),
        ).fetchone()
        if not row:
            return ""
        text = row["text"] or ""
        return mask(diagnostic_text(text, row["tool"]) if kind == "tool_result" else text)

    def search_sessions(self, query: str, limit: int = 10) -> list[dict]:
        """Return metadata only. FTS snippets can split a credential before masking."""
        query = query.strip()
        if not query:
            return []
        terms = re.findall(r"\w+", query[:512])[:12]
        where = (
            "instr(lower(title),lower(?)) OR instr(lower(project),lower(?)) OR instr(lower(id),lower(?))"
        )
        params = [query] * 3
        if terms:
            where += """ OR id IN (
                SELECT m.session_id FROM messages_fts JOIN messages m ON m.id=messages_fts.rowid
                WHERE messages_fts MATCH ? AND m.inherited=0 AND m.kind IN ('user','output')
            )"""
            params.append(" ".join(f'"{t}"' for t in terms))
        rows = self.conn.execute(
            f"SELECT {_COLUMNS} FROM sessions WHERE {_VISIBLE} AND ({where}) "
            "ORDER BY updated_at DESC, id LIMIT ?",
            (*params, max(1, min(limit, 50))),
        )
        return [
            dict(
                session_id=r["id"],
                source=r["source"],
                project=excerpt(r["project"]),
            )
            for r in rows
        ]
