"""Local run ledger. Queries neither create a database nor open the archive."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .index import default_db_path


def ledger(index: Path | None = None) -> Path:
    if home := os.environ.get("AGENT_REPLAY_HOME"):
        return Path(home) / "runs.db"
    return (index or default_db_path()).parent / "agent-replay" / "runs.db"


def record(run: dict) -> None:
    path = ledger()
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    brief = {k: v for k, v in run.items() if k not in {"trials", "tasks"}}
    brief["task_count"] = len(run["tasks"])
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, started TEXT, summary TEXT, data TEXT)"
        )
        db.execute(
            "INSERT INTO runs VALUES (?,?,?,?)",
            (run["id"], run["started_at"], json.dumps(brief), json.dumps(run)),
        )


def history(limit: int = 20, *, run_id: str | None = None, index: Path | None = None) -> list[dict]:
    path = ledger(index)
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if run_id is not None:
            rows = db.execute("SELECT data FROM runs WHERE id=?", (run_id,))
        else:
            rows = db.execute("SELECT summary FROM runs ORDER BY started DESC LIMIT ?", (limit,))
        return [json.loads(row[0]) for row in rows]
