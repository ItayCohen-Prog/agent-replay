"""Observable signals in indexed events. A hit is not a verdict on task success."""

from __future__ import annotations

import re
from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass, field

from .index import Index, excerpt
from .taxonomy import FailureCategory as Category

_API = re.compile(
    r"\bAPI error\b|\brate limit(?:ed| exceeded)|\bstatus(?: code)? [45]\d\d\b|^(?:runtime\.)?error(?:$|:)",
    re.I,
)
_ABORT = re.compile(
    r"Turn aborted|Request interrupted|^run_interrupt_(?:request|result)\b"
    r"|(?:Turn ended \(|^Run )(?:failed|error|cancel|interrupted)",
    re.I,
)
_CORRECTION = re.compile(
    r"that's wrong|that is wrong|not what I asked|try again|incorrect|doesn't work|does not work|"
    r"still failing|you missed|wrong[,.]|undo that",
    re.I,
)
_TEST = re.compile(
    r"\bAssertionError\b|\b[1-9]\d* (?:tests? )?failed\b|^FAILED\s+\S+::|^FAIL\s+\S+\.(?:test|spec)\."
    r"|^FAILED \((?:failures|errors)=[1-9]|^--- FAIL:|^test result: FAILED",
    re.I | re.M,
)
_PERMISSION = re.compile(r"permission denied|operation not permitted|EACCES|not authorized", re.I)
_MISSING = re.compile(r"does not exist|no such file|ENOENT|file not found|cannot find|not found:", re.I)
_TOOL = re.compile(
    r"^\[(?:exit -?[1-9]\d*|error|failed|cancelled|canceled)\]|^(?:error:|traceback \(most recent call last\)|npm (?:ERR!|error)\b|command failed)"
    r"|\b(?:exited with (?:status|code)|exit[_ ]code|exit status)[\"':= ]+-?[1-9]\d*\b",
    re.I | re.M,
)


@dataclass(frozen=True)
class FailureHit:
    session_id: str
    category: Category
    evidence: str
    seq: int
    kind: str
    prompt_seq: int | None


@dataclass
class SessionFailures:
    session_id: str
    title: str
    source: str
    hits: list[FailureHit] = field(default_factory=list)
    project: str = ""
    model: str = ""


@dataclass
class FailureReport:
    sessions_scanned: int
    sessions_with_failures: int
    by_category: dict[str, int]
    sessions: list[SessionFailures]
    hit_counts: dict[str, int] = field(default_factory=dict)

    def summary(self) -> dict:
        return dict(
            sessions_scanned=self.sessions_scanned,
            sessions_with_failures=self.sessions_with_failures,
            by_category=self.by_category,
            hit_counts=self.hit_counts,
        )

    def page(self, limit: int, offset: int = 0, category: Category | None = None) -> dict:
        sessions = self.sessions
        if category:
            sessions = [s for s in sessions if any(h.category == category for h in s.hits)]
        items = []
        for session in sessions[offset : offset + limit]:
            hits = [h for h in session.hits if not category or h.category == category]
            items.append(
                dict(
                    session_id=session.session_id,
                    title=session.title,
                    source=session.source,
                    model=session.model,
                    project=session.project,
                    hits=[asdict(h) for h in hits[:12]],
                    hit_count=len(hits),
                )
            )
        return {**self.summary(), "sessions": items, "matching": len(sessions)}


def _scan(index: Index, session_id: str) -> list[FailureHit]:
    hits = []
    prompt = None
    answered = False
    for row in index.messages(session_id):
        kind, text, seq = row["kind"], row["text"] or "", row["seq"]
        categories = []
        if kind == "user":
            # A correction is evidence about the preceding attempt.
            if prompt is not None and _CORRECTION.search(text):
                hits.append(
                    FailureHit(session_id, Category.USER_CORRECTION, excerpt(text), seq, kind, prompt)
                )
            prompt, answered = seq, False
        elif kind == "output" and row["final"]:
            answered = True
        elif kind == "event":
            if _API.search(text):
                categories.append(Category.API_ERROR)
            if _ABORT.search(text):
                categories.append(Category.TURN_ABORTED)
            if (
                text.partition(":")[0].lower() in {"compaction", "context-compaction"}
                or "conversation compacted" in text.lower()
            ):
                categories.append(Category.CONTEXT_PRESSURE)
        elif kind == "tool_result":
            if _TEST.search(text):
                categories.append(Category.TEST_FAILURE)
            if _PERMISSION.search(text):
                categories.append(Category.PERMISSION_DENIED)
            if _MISSING.search(text):
                categories.append(Category.MISSING_PATH)
            if row["tool"] == "error" or _TOOL.search(text):
                categories.append(Category.TOOL_ERROR)
        if categories:
            evidence = excerpt(text) or "Tool reported an error"
            hits.extend(FailureHit(session_id, cat, evidence, seq, kind, prompt) for cat in categories)
    if prompt is not None and not answered:
        hits.append(
            FailureHit(
                session_id,
                Category.INCOMPLETE,
                "No final answer after the last prompt",
                prompt,
                "user",
                prompt,
            )
        )
    return hits


def mine_session(index: Index, session_id: str) -> list[FailureHit]:
    if index.session(session_id) is None:
        raise KeyError(session_id)
    return _scan(index, session_id)


class SignalCache:
    """A bounded cache for long-lived clients. No index handles or transcript files."""

    def __init__(self):
        from threading import Lock

        self.lock = Lock()
        self.entries = OrderedDict()

    def hits(self, index, row):
        stat = index.path.stat()
        key = (
            stat.st_dev,
            stat.st_ino,
            row["id"],
            row["content_version"],
            row["updated_at"],
            row["n_messages"],
        )
        with self.lock:
            if key in self.entries:
                self.entries.move_to_end(key)
                return self.entries[key]
        hits = _scan(index, row["id"])
        if len(hits) <= 100:
            with self.lock:
                self.entries[key] = hits
                if len(self.entries) > 2048:
                    self.entries.popitem(last=False)
        return hits


def mine_index(
    index: Index,
    *,
    source=None,
    project=None,
    category=None,
    limit=None,
    cache: SignalCache | None = None,
) -> FailureReport:
    rows = index.visible_sessions(source, project, limit)
    sessions = []
    affected, totals = Counter(), Counter()
    for row in rows:
        hits = cache.hits(index, row) if cache else _scan(index, row["id"])
        if category:
            hits = [h for h in hits if h.category == category]
        if hits:
            counts = Counter(h.category.value for h in hits)
            affected.update(counts.keys())
            totals.update(counts)
            sessions.append(
                SessionFailures(
                    row["id"],
                    excerpt(row["title"]) or "(untitled)",
                    row["source"],
                    hits,
                    excerpt(row["project"]),
                    excerpt(row["model"]),
                )
            )
    sessions.sort(key=lambda s: -len(s.hits))
    return FailureReport(len(rows), len(sessions), dict(affected.most_common()), sessions, dict(totals))
