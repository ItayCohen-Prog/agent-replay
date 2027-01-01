"""Local run ledger. Queries neither create a database nor open the archive."""

import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path

from .fixes import Fix, status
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


def save_fixes(fixes: list[dict]) -> None:
    path = ledger()
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    now = datetime.now(UTC).isoformat()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS fixes (id TEXT PRIMARY KEY, created TEXT, data TEXT)")
        db.executemany(
            "INSERT OR REPLACE INTO fixes VALUES (?,?,?)",
            [(fix["id"], now, json.dumps(fix)) for fix in fixes],
        )


def _likeness(new: dict, old: dict) -> float:
    """How well a fix matches one from an earlier run. Zero means that they are different fixes."""
    shared = {(e["session_id"], e["seq"]) for e in new["evidence"]} & {
        (e["session_id"], e["seq"]) for e in old["evidence"]
    }
    a, b = new["edits"][0], old["edits"][0]
    # Two edits of different sentences are two fixes, even in one rule.
    apart = a["old"] not in b["old"] and b["old"] not in a["old"]
    if not shared or new["cause"] != old["cause"] or a["path"] != b["path"] or apart:
        return 0
    x, y = (set(re.findall(r"\w+", f"{f['title']} {f['edits'][0]['new']}".lower())) for f in (new, old))
    return (1 + len(x & y)) / (1 + len(x | y))


def _current(fixes: list[dict]) -> list[dict]:
    """Fold an untested fix into the one that a later run wrote for the same problem.

    A model words the same fix differently each time, so its ID differs too. One fix stands for at most one
    of an earlier run, because that run already told its own fixes apart. `replaces` names the older IDs.
    """
    kept: list[dict] = []
    for _, run in groupby(fixes, key=lambda f: f["created"]):
        older = list(run)
        pairs = [
            (_likeness(new, old), n, o)
            for o, old in enumerate(older)
            if not old["result"] and status(Fix.model_validate(_fields(old))) != "applied"
            for n, new in enumerate(kept)
        ]
        folded: set[int] = set()
        taken: set[int] = set()
        for score, n, o in sorted(pairs, key=lambda pair: -pair[0]):
            if score and n not in taken and o not in folded:
                taken.add(n)
                folded.add(o)
                kept[n]["replaces"].append(older[o]["id"])
        kept += [{**old, "replaces": []} for o, old in enumerate(older) if o not in folded]
    return kept


def _fields(item: dict) -> dict:
    return {k: v for k, v in item.items() if k in Fix.model_fields}


def saved_fixes(limit: int = 50, *, fix_id: str | None = None, index: Path | None = None) -> list[dict]:
    """Return proposed fixes with their most recent paired result, if any was recorded.

    Asked by ID, return that fix even when a later one replaced it.
    """
    path = ledger(index)
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "fixes" not in tables:
            return []
        rows = db.execute(
            "SELECT data, created FROM fixes WHERE ? IS NULL OR id=? ORDER BY created DESC, rowid",
            (fix_id, fix_id),
        ).fetchall()
        results = {}
        if "runs" in tables:
            for (raw,) in db.execute("SELECT summary FROM runs ORDER BY started"):
                run = json.loads(raw)
                # A run where no pair was graded says nothing about the fix.
                if run.get("fix") and all(arm["graded"] for arm in run["summary"].values()):
                    results[run["fix"]["id"]] = {
                        key: run[key] for key in ("id", "adapter", "summary", "comparison")
                    }
    found = [{**json.loads(data), "created": created} for data, created in rows]
    found = [{**fix, "result": results.get(fix["id"])} for fix in found]
    return (found if fix_id else _current(found))[:limit]


def history(limit: int = 20, *, run_id: str | None = None, index: Path | None = None) -> list[dict]:
    path = ledger(index)
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='runs'").fetchone():
            return []
        if run_id is not None:
            rows = db.execute("SELECT data FROM runs WHERE id=?", (run_id,))
        else:
            rows = db.execute("SELECT summary FROM runs ORDER BY started DESC LIMIT ?", (limit,))
        return [json.loads(row[0]) for row in rows]
