"""Heuristic failure mining over indexed sessions.

This is intentionally cheap and local: regular expressions over message kinds
the Session Viewer parsers already emit. Later milestones can add a model
classifier; the report shape stays the same.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .index import Index
from .taxonomy import FailureCategory

EVIDENCE_LIMIT = 240

_API_ERROR = re.compile(r"\bAPI error\b|\brate limited\b|\bstatus(?: code)? 5\d\d\b", re.I)
_ABORTED = re.compile(
    r"Turn aborted|Request interrupted|Turn ended \((?!success)|interrupted\)",
    re.I,
)
_COMPACTED = re.compile(r"Conversation compacted", re.I)
_TEST_FAIL = re.compile(
    r"\bFAILED\b|\bAssertionError\b|=== \d+ failed|npm ERR!|ERROR:.*test",
    re.I,
)
_PERMISSION = re.compile(r"permission denied|operation not permitted|EACCES|not authorized", re.I)
_MISSING = re.compile(
    r"does not exist|no such file|ENOENT|file not found|cannot find|not found:",
    re.I,
)
_TOOLISH = re.compile(r"\berror\b|\bfailed\b|\bexception\b|\btraceback\b", re.I)
_CORRECTION = re.compile(
    r"that's wrong|that is wrong|not what I asked|try again|incorrect|"
    r"doesn't work|does not work|still failing|you missed|wrong[,.]|undo that",
    re.I,
)


@dataclass(frozen=True)
class FailureHit:
    session_id: str
    category: FailureCategory
    evidence: str
    seq: int | None = None
    kind: str | None = None


@dataclass
class SessionFailures:
    session_id: str
    title: str
    source: str
    hits: list[FailureHit] = field(default_factory=list)


@dataclass
class FailureReport:
    sessions_scanned: int
    sessions_with_failures: int
    by_category: dict[str, int]
    sessions: list[SessionFailures]


def _clip(text: str) -> str:
    text = " ".join((text or "").split())
    if len(text) <= EVIDENCE_LIMIT:
        return text
    return text[: EVIDENCE_LIMIT - 1] + "…"


def _add(hits: list[FailureHit], session_id: str, category: FailureCategory, text: str,
         seq: int | None, kind: str | None) -> None:
    hits.append(FailureHit(session_id, category, _clip(text), seq, kind))


def mine_session(index: Index, session_id: str) -> list[FailureHit]:
    row = index.session(session_id)
    if row is None:
        raise KeyError(session_id)
    messages = index.messages(session_id)
    hits: list[FailureHit] = []
    seen_user = False
    last_user_seq: int | None = None
    saw_final_after_user = False

    for m in messages:
        kind = m["kind"]
        text = m["text"] or ""
        seq = m["seq"]
        tool = m["tool"]

        if kind == "user":
            if seen_user and _CORRECTION.search(text):
                _add(hits, session_id, FailureCategory.USER_CORRECTION, text, seq, kind)
            seen_user = True
            last_user_seq = seq
            saw_final_after_user = False
            continue

        if kind == "event":
            if _API_ERROR.search(text) or text.lower().startswith("error:"):
                _add(hits, session_id, FailureCategory.API_ERROR, text, seq, kind)
            if _ABORTED.search(text):
                _add(hits, session_id, FailureCategory.TURN_ABORTED, text, seq, kind)
            if _COMPACTED.search(text):
                _add(hits, session_id, FailureCategory.CONTEXT_PRESSURE, text, seq, kind)
            continue

        if kind == "tool_result":
            if tool == "error" or _TOOLISH.search(text):
                _add(hits, session_id, FailureCategory.TOOL_ERROR, text, seq, kind)
            if _TEST_FAIL.search(text):
                _add(hits, session_id, FailureCategory.TEST_FAILURE, text, seq, kind)
            if _PERMISSION.search(text):
                _add(hits, session_id, FailureCategory.PERMISSION_DENIED, text, seq, kind)
            if _MISSING.search(text):
                _add(hits, session_id, FailureCategory.MISSING_PATH, text, seq, kind)
            continue

        if kind == "output" and m["final"]:
            saw_final_after_user = True

    if seen_user and last_user_seq is not None and not saw_final_after_user:
        _add(
            hits,
            session_id,
            FailureCategory.INCOMPLETE,
            "session ended without a final answer after the last user prompt",
            last_user_seq,
            "user",
        )
    return hits


def mine_index(index: Index) -> FailureReport:
    sessions: list[SessionFailures] = []
    by_category: dict[str, int] = {c.value: 0 for c in FailureCategory}
    scanned = 0
    with_failures = 0
    for row in index.visible_sessions():
        scanned += 1
        hits = mine_session(index, row["id"])
        if not hits:
            continue
        with_failures += 1
        for h in hits:
            by_category[h.category.value] = by_category.get(h.category.value, 0) + 1
        sessions.append(SessionFailures(
            session_id=row["id"],
            title=row["title"] or "(untitled)",
            source=row["source"],
            hits=hits,
        ))
    # Drop zero counts so the report stays short; callers that want the full
    # taxonomy can fill from FailureCategory.
    by_category = {k: v for k, v in by_category.items() if v}
    sessions.sort(key=lambda s: (-len(s.hits), s.session_id))
    return FailureReport(scanned, with_failures, by_category, sessions)
