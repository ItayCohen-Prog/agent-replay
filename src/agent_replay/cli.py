"""Command line: ``agent-replay <command>``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .evals import extract_task, save_task
from .index import Index, IndexMissing
from .mining import mine_index
from .report import render_report
from .runner import list_adapters
from .suggestions import suggest_config


def _open_index() -> Index:
    return Index.open()


def cmd_report(args) -> int:
    try:
        idx = _open_index()
    except IndexMissing as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        report = mine_index(idx)
    finally:
        idx.close()
    if args.json:
        payload = {
            "sessions_scanned": report.sessions_scanned,
            "sessions_with_failures": report.sessions_with_failures,
            "by_category": report.by_category,
            "sessions": [
                {
                    "session_id": s.session_id,
                    "title": s.title,
                    "source": s.source,
                    "hits": [
                        {"category": h.category.value, "evidence": h.evidence, "seq": h.seq}
                        for h in s.hits
                    ],
                }
                for s in report.sessions
            ],
        }
        print(json.dumps(payload, indent=2))
    else:
        print(render_report(report), end="")
    return 0


def cmd_suggest(args) -> int:
    try:
        idx = _open_index()
    except IndexMissing as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        report = mine_index(idx)
    finally:
        idx.close()
    print(suggest_config(report, target=args.target), end="")
    return 0


def cmd_extract(args) -> int:
    try:
        idx = _open_index()
    except IndexMissing as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        task = extract_task(idx, args.session_id)
    except KeyError:
        print(f"session not found: {args.session_id}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        idx.close()
    if args.output:
        save_task(task, Path(args.output))
        print(args.output)
    else:
        print(json.dumps(task.model_dump(mode="json"), indent=2))
    return 0


def cmd_adapters(args) -> int:
    for name in list_adapters():
        print(f"{name}\tstub")
    return 0


def cmd_mcp(args) -> int:
    from .mcp_server import serve_stdio

    serve_stdio()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="agent-replay",
        description="Mine failures from archived agent sessions and serve them over MCP.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("report", help="print a failure report over the local index")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("suggest", help="suggest CLAUDE.md / AGENTS.md / Cursor rule lines")
    p.add_argument("--target", default="all", choices=["all", "claude", "codex", "cursor", "agents"])
    p.set_defaults(func=cmd_suggest)

    p = sub.add_parser("extract", help="write an eval task from one archived session")
    p.add_argument("session_id")
    p.add_argument("-o", "--output")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("adapters", help="list runner adapters (stubs in this release)")
    p.set_defaults(func=cmd_adapters)

    p = sub.add_parser("mcp", help="run the read-only MCP server on stdio")
    p.set_defaults(func=cmd_mcp)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
