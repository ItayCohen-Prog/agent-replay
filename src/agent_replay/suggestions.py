"""Evidence-linked instruction changes for review and paired replay."""

from __future__ import annotations

from dataclasses import dataclass
from difflib import unified_diff
from pathlib import Path

from .mining import FailureReport
from .taxonomy import FailureCategory as Category

RULES = {
    Category.API_ERROR: "If a provider request fails, report the status and identify which work remains unverified.",
    Category.TURN_ABORTED: "Before a long operation, record its purpose and the next safe step for resuming it.",
    Category.TOOL_ERROR: "Check the exit code and stderr before relying on a tool result. Verify the result after retrying.",
    Category.TEST_FAILURE: "Run the failing test before editing, then rerun it and the related suite. Report the commands and results.",
    Category.PERMISSION_DENIED: "On permission denial, identify the blocked resource and ask before escalating privileges.",
    Category.MISSING_PATH: "Confirm the repository root and locate the target with tracked files before editing a missing path.",
    Category.USER_CORRECTION: "Turn each requested behavior into a checklist and verify the result against it before handoff.",
    Category.INCOMPLETE: "End with the verified outcome and list any blocked or unfinished work.",
    Category.CONTEXT_PRESSURE: "For long tasks, summarize decisions, changed files and pending checks before compaction.",
}
TARGETS = {"claude": "CLAUDE.md", "codex": "AGENTS.md", "cursor": ".cursor/rules/agent-replay.mdc"}


def proposed_file(path: str, current: str, categories: list[Category]) -> str:
    lines = [f"- {RULES[c]}" for c in categories if RULES[c] not in current]
    if not lines:
        return current
    if not current and path.endswith(".mdc"):
        current = "---\ndescription: Lessons from reviewed agent trials\nalwaysApply: true\n---\n"
    return current + ("\n" if current and not current.endswith("\n") else "") + "\n".join(lines) + "\n"


@dataclass(frozen=True)
class Proposal:
    category: str
    rule: str
    sessions: int
    examples: list[tuple[str, int]]


def proposals(report: FailureReport, minimum: int = 1) -> list[Proposal]:
    items = []
    for key, count in report.by_category.items():
        if count < minimum:
            continue
        samples = []
        for session in report.sessions:
            hit = next((h for h in session.hits if h.category == key), None)
            if hit:
                samples.append((session.session_id, hit.seq))
            if len(samples) == 3:
                break
        items.append(Proposal(key, RULES[Category(key)], count, samples))
    return items


def suggest_config(
    report: FailureReport, target: str = "all", *, repo: Path | None = None, minimum: int = 1
) -> str:
    targets = (
        TARGETS.values() if target == "all" else [TARGETS["codex" if target == "agents" else target]]
    )
    items = proposals(report, minimum)
    if not items:
        return "No recurring failures meet the selected threshold.\n"
    lines = [
        "# Agent Replay config suggestions",
        "",
        "Review and test each rule before applying it.",
        "",
    ]
    for item in items:
        refs = ", ".join(f"{sid} #{seq}" for sid, seq in item.examples)
        lines.append(f"- {item.category} ({item.sessions} sessions) — {refs}")
    for path in targets:
        lines.extend(["", f"## {path}"])
        current = ""
        if repo:
            file = repo / path
            if not file.resolve().is_relative_to(repo.resolve()):
                raise ValueError("config path escapes the repository")
            if file.is_file():
                current = file.read_text()
        new = proposed_file(path, current, [Category(item.category) for item in items])
        if new == current:
            lines.append("All rules already present.")
        elif repo:
            lines.extend(
                line.rstrip("\n")
                for line in unified_diff(
                    current.splitlines(True),
                    new.splitlines(True),
                    fromfile="a/" + path if (repo / path).exists() else "/dev/null",
                    tofile="b/" + path,
                )
            )
        else:
            lines.append(new)
    return "\n".join(lines) + "\n"
