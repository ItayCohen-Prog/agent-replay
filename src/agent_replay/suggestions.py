"""Turn a failure report into suggested edits for agent config files.

Suggestions are templates keyed by failure category. They are meant to be
reviewed by a human before landing in CLAUDE.md, AGENTS.md or Cursor rules.
"""

from __future__ import annotations

from .mining import FailureReport
from .taxonomy import FailureCategory

# One concrete rule per category. Wording is imperative so it can be pasted.
_RULES: dict[FailureCategory, str] = {
    FailureCategory.API_ERROR: (
        "When a provider call fails, report the error and stop; do not invent a successful result."
    ),
    FailureCategory.TURN_ABORTED: (
        "Keep each turn small enough to finish; if you must stop, leave a short status of what is done."
    ),
    FailureCategory.TOOL_ERROR: (
        "If a tool call fails, quote the error and try a different approach; never claim the tool succeeded."
    ),
    FailureCategory.TEST_FAILURE: (
        "After changing code, run the project's tests and fix failures before saying the work is done."
    ),
    FailureCategory.PERMISSION_DENIED: (
        "Do not retry a permission error with elevated rights unless the user asked for that."
    ),
    FailureCategory.MISSING_PATH: (
        "Read a path or list the directory before editing; do not assume a file exists."
    ),
    FailureCategory.USER_CORRECTION: (
        "When the user says the result is wrong, restate the request and confirm the fix against their words."
    ),
    FailureCategory.INCOMPLETE: (
        "End every task with a final answer that addresses the user's request, including what was not done."
    ),
    FailureCategory.CONTEXT_PRESSURE: (
        "When the conversation is long, summarize decisions and file paths before continuing so compaction loses less."
    ),
}

_TARGETS = {
    "claude": [("CLAUDE.md", "Claude Code")],
    "codex": [("AGENTS.md", "Codex")],
    "cursor": [(".cursor/rules", "Cursor")],
    "agents": [("AGENTS.md", "Codex / generic agents")],
}


def suggest_config(report: FailureReport, target: str = "all") -> str:
    if target == "all":
        files = [("CLAUDE.md", "Claude Code"), ("AGENTS.md", "Codex"), (".cursor/rules", "Cursor")]
    elif target in _TARGETS:
        files = _TARGETS[target]
    else:
        raise ValueError(f"unknown target {target!r}; expected claude, codex, cursor, agents, or all")

    ranked = sorted(report.by_category.items(), key=lambda kv: (-kv[1], kv[0]))
    lines = ["# Agent Replay config suggestions", ""]
    if not ranked:
        lines.append("No recurring failures in the scanned sessions. No config change suggested.")
        lines.append("")
        return "\n".join(lines)

    lines.append("These lines are grounded in failure categories mined from the local archive.")
    lines.append("Review them before pasting; they are suggestions, not an automatic patch.")
    lines.append("")
    rules = []
    for cat, n in ranked:
        rule = _RULES.get(FailureCategory(cat))
        if rule:
            rules.append((cat, n, rule))

    for filename, label in files:
        lines.append(f"## {filename} ({label})")
        lines.append("")
        for cat, n, rule in rules:
            lines.append(f"- ({cat}, {n} hit{'s' if n != 1 else ''}) {rule}")
        lines.append("")
    return "\n".join(lines)
