"""Session-derived eval tasks and a small grader interface.

A task is a reproducible spec: the original user prompt, provenance back to the
archived session, and a grader. Graders shipped here are deliberately simple;
model-based graders belong in a later milestone.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

from .index import Index


@dataclass(frozen=True)
class GradeResult:
    passed: bool
    score: float
    detail: str


class Grader(Protocol):
    def grade(self, output: str) -> GradeResult: ...


@dataclass(frozen=True)
class ContainsGrader:
    needles: list[str]
    kind: str = "contains"

    def grade(self, output: str) -> GradeResult:
        hay = output or ""
        missing = [n for n in self.needles if n.lower() not in hay.lower()]
        if missing:
            return GradeResult(False, 0.0, "missing: " + ", ".join(missing))
        return GradeResult(True, 1.0, "all needles present")


@dataclass(frozen=True)
class ManualGrader:
    rubric: str = "A human compares the new answer with the original session."
    kind: str = "manual"

    def grade(self, output: str) -> GradeResult:
        return GradeResult(False, 0.0, "manual grading required: " + self.rubric)


def grader_from_dict(raw: dict) -> ContainsGrader | ManualGrader:
    kind = raw.get("kind") or "manual"
    if kind == "contains":
        return ContainsGrader(needles=list(raw.get("needles") or []))
    if kind == "manual":
        return ManualGrader(rubric=raw.get("rubric") or ManualGrader.rubric)
    raise ValueError(f"unknown grader kind: {kind}")


@dataclass(frozen=True)
class EvalTask:
    id: str
    source_session_id: str
    prompt: str
    harness: str | None = None
    model: str | None = None
    project: str | None = None
    source: str | None = None
    grader: ContainsGrader | ManualGrader = field(default_factory=ManualGrader)
    metadata: dict = field(default_factory=dict)

    def grade(self, output: str) -> GradeResult:
        return self.grader.grade(output)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, raw: dict) -> EvalTask:
        grader = grader_from_dict(raw.get("grader") or {"kind": "manual"})
        return cls(
            id=raw["id"],
            source_session_id=raw["source_session_id"],
            prompt=raw["prompt"],
            harness=raw.get("harness"),
            model=raw.get("model"),
            project=raw.get("project"),
            source=raw.get("source"),
            grader=grader,
            metadata=dict(raw.get("metadata") or {}),
        )


def extract_task(index: Index, session_id: str) -> EvalTask:
    row = index.session(session_id)
    if row is None or row["hidden"]:
        raise KeyError(session_id)
    messages = index.messages(session_id)
    prompt = next((m["text"] for m in messages if m["kind"] == "user" and (m["text"] or "").strip()), None)
    if not prompt:
        raise ValueError(f"session {session_id} has no user prompt to replay")
    final = next((m["text"] for m in reversed(messages) if m["kind"] == "output" and m["final"]), None)
    if final and final.strip():
        grader: ContainsGrader | ManualGrader = ContainsGrader(needles=[final.strip()[:400]])
    else:
        grader = ManualGrader()
    digest = hashlib.sha256(f"{session_id}\n{prompt}".encode()).hexdigest()[:12]
    return EvalTask(
        id=f"eval-{digest}",
        source_session_id=session_id,
        prompt=prompt,
        harness=row["harness"],
        model=row["model"],
        project=row["project"],
        source=row["source"],
        grader=grader,
        metadata={"title": row["title"], "n_messages": row["n_messages"]},
    )


def save_task(task: EvalTask, path: Path) -> None:
    path.write_text(json.dumps(task.to_dict(), indent=2) + "\n")


def load_task(path: Path) -> EvalTask:
    return EvalTask.from_dict(json.loads(path.read_text()))
