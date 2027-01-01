"""Plain-text failure report."""

from __future__ import annotations

from .mining import FailureReport
from .taxonomy import CATEGORY_HELP, FailureCategory


def render_report(report: FailureReport, *, max_sessions: int = 20) -> str:
    lines = [
        "Agent Replay failure report",
        *(report.selection.lines() if report.selection else []),
        *(
            [f"  Left out {report.hits_out_of_scope} signals from turns on other or unlabelled models"]
            if report.hits_out_of_scope
            else []
        ),
        f"Sessions scanned: {report.sessions_scanned}",
        f"Sessions with signals: {report.sessions_with_failures}",
        "",
        "By category (sessions, hits):",
    ]
    if not report.by_category:
        lines.append("  (none)")
    else:
        ranked = sorted(report.by_category.items(), key=lambda kv: (-kv[1], kv[0]))
        for cat, n in ranked:
            help_ = CATEGORY_HELP.get(FailureCategory(cat), "")
            lines.append(f"  {cat}: {n}, {report.hit_counts.get(cat, n)}  {help_}".rstrip())
    lines += ["", "Sessions:"]
    if not report.sessions:
        lines.append("  (none)")
    for sess in report.sessions[:max_sessions]:
        cats = ", ".join(sorted({h.category.value for h in sess.hits}))
        lines.append(f"  {sess.session_id}  [{sess.source}]  {sess.title}")
        lines.append(f"    {cats}")
        for hit in sess.hits[:4]:
            prompt = (
                f"extract --seq {hit.prompt_seq}" if hit.prompt_seq is not None else "no linked prompt"
            )
            lines.append(f"    - #{hit.seq} {hit.category.value} ({prompt}): {hit.evidence}")
    if len(report.sessions) > max_sessions:
        lines.append(f"  … {len(report.sessions) - max_sessions} more")
    lines.append("")
    return "\n".join(lines)
