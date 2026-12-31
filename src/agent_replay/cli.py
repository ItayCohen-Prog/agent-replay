"""Command line entry point for the local replay workflow."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from .adapters import Chat, Imported, Script
from .evals import (
    ContainsGrader,
    PythonGrader,
    extract_task,
    load_suite,
    read_bytes,
    save_task,
    snapshot,
)
from .history import history, record
from .index import Index
from .mining import mine_index
from .report import render_report
from .runner import render_run, run_suite, select_tasks
from .sandbox import DEFAULT_IMAGE, ExecutionError, Sandbox
from .suggestions import TARGETS, suggest_config
from .taxonomy import FailureCategory as Category


def positive(value):
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return n


def output(value):
    print(json.dumps(value, indent=2, ensure_ascii=False))


def inspect_archive(args):
    with closing(Index.open()) as idx:
        report = mine_index(
            idx,
            source=args.source,
            project=args.project,
            category=args.category,
            limit=args.recent,
            evidence=False,
        )
        if args.cmd == "report":
            report.load_evidence(idx, limit=args.limit, hits_per_session=12 if args.json else 4)
    if args.cmd == "suggest":
        print(suggest_config(report, args.target, repo=args.repo, minimum=args.minimum), end="")
    elif args.json:
        output(report.page(args.limit))
    else:
        print(render_report(report, max_sessions=args.limit), end="")


def extract(args):
    fields = snapshot(args.repo, args.rev, args.file) if args.file else {}
    checks = []
    if args.expect:
        checks.append(ContainsGrader(needles=args.expect))
    for path in args.check:
        checks.append(PythonGrader(code=read_bytes(path).decode()))
    with closing(Index.open()) as idx:
        task = extract_task(idx, args.session_id, seq=args.seq, checks=checks, **fields)
    if args.output:
        save_task(task, args.output)
        print(args.output)
    else:
        print(task.model_dump_json(indent=2))


def run(args):
    rule = Category(args.compare_rule) if args.compare_rule else None
    tasks = select_tasks(load_suite(args.suite), rule)
    executable = args.agent or any(isinstance(c, PythonGrader) for t in tasks for c in t.checks)
    if not 1 <= args.timeout <= 600:
        raise ValueError("timeout must be between 1 and 600 seconds")
    if args.endpoint:
        if not args.model or not args.allow_send:
            raise ValueError("--endpoint needs --model and --allow-send to transmit prompts and files")
        if args.rates and any(not math.isfinite(n) or n < 0 for n in args.rates):
            raise ValueError("rates must be finite nonnegative USD per million tokens")
    elif args.model or args.rates or args.allow_send:
        raise ValueError("model, rates and --allow-send require --endpoint")
    sandbox = Sandbox(args.engine, args.image, args.timeout) if executable else None
    if args.agent:
        adapter = Script(args.agent, sandbox)
    elif args.endpoint:
        adapter = Chat(args.endpoint, args.model, args.timeout, args.rates)
    else:
        adapter = Imported(args.submission)
    result = run_suite(
        tasks,
        adapter,
        sandbox=sandbox,
        repeat=args.repeat,
        rule=rule,
        target=args.target,
    )
    if not args.no_save:
        record(result)
    if args.json:
        output(result)
    else:
        print(render_run(result))
    if any(t["status"] in {"error", "timeout"} for t in result["trials"]):
        return 2
    # A paired experiment can legitimately start with a failing baseline.
    return int(
        any(
            t["status"] == "fail" and (not args.compare_rule or t["variant"] == "proposed")
            for t in result["trials"]
        )
    )


def runs(args):
    results = history(args.limit, run_id=args.id)
    if args.id and not results:
        raise ValueError("run not found")
    if args.json:
        output(results)
    else:
        print("\n".join(render_run(r) for r in results) or "No saved runs yet.")


def mcp(args):
    from .mcp_server import serve_stdio

    serve_stdio(
        suite=args.suite, agent=args.agent, engine=args.engine, image=args.image, timeout=args.timeout
    )


def parser():
    ap = argparse.ArgumentParser(
        prog="agent-replay", description="Find failure signals and run reviewed regression tasks."
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    categories = [c.value for c in Category]
    for name, handler, help_text in [
        ("report", inspect_archive, "rank signals by affected sessions"),
        ("suggest", inspect_archive, "preview evidence-linked instructions"),
        ("extract", extract, "turn a session into a private task draft"),
        ("run", run, "score a task or a directory of tasks"),
        ("runs", runs, "inspect saved run summaries or one run"),
        ("mcp", mcp, "serve local tools over stdio"),
    ]:
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(func=handler)
        if name in {"run", "report", "runs"}:
            p.add_argument("--json", action="store_true")
        if name in {"report", "runs"}:
            p.add_argument("--limit", type=positive, default=20, help="maximum results to display")
        if name in {"report", "suggest"}:
            p.add_argument("--source")
            p.add_argument("--project", help="exact indexed project")
            p.add_argument("--category", choices=categories)
            p.add_argument("--recent", type=positive, help="scan only N most recently updated sessions")
        if name in {"extract", "suggest"}:
            p.add_argument("--repo", type=Path, default=Path.cwd() if name == "extract" else None)
        if name in {"run", "mcp"}:
            p.add_argument("--engine", choices=["docker", "podman"])
            p.add_argument(
                "--image", default=DEFAULT_IMAGE, help="trusted local image containing python3"
            )
            p.add_argument(
                "--timeout", type=positive, default=30, help="seconds per solver or check (max 600)"
            )
        if name == "suggest":
            p.add_argument("--target", choices=[*TARGETS, "agents", "all"], default="all")
            p.add_argument(
                "--minimum", type=positive, default=1, help="minimum distinct affected sessions"
            )
        elif name == "extract":
            p.add_argument("session_id")
            p.add_argument("--seq", type=int, help="prompt or signal sequence number")
            p.add_argument("-o", "--output", type=Path)
            p.add_argument("--rev", default="HEAD")
            p.add_argument(
                "--file", action="append", default=[], help="include this committed text file"
            )
            p.add_argument("--expect", action="append", default=[], help="required output substring")
            p.add_argument(
                "--check",
                type=Path,
                action="append",
                default=[],
                help="include a Python assertion script",
            )
        elif name == "run":
            p.add_argument("suite", type=Path)
            solver = p.add_mutually_exclusive_group(required=True)
            solver.add_argument("--agent", type=Path, help="Python adapter executed inside the sandbox")
            solver.add_argument("--submission", type=Path, help="grade one candidate JSON file")
            solver.add_argument("--endpoint", help="full OpenAI-compatible chat completions URL")
            p.add_argument("--model")
            p.add_argument(
                "--allow-send",
                action="store_true",
                help="send reviewed prompts and files to the endpoint",
            )
            p.add_argument(
                "--rates",
                nargs=2,
                type=float,
                metavar=("INPUT", "OUTPUT"),
                help="USD per million tokens",
            )
            p.add_argument("--repeat", type=positive, default=1)
            p.add_argument(
                "--compare-rule",
                choices=categories,
                help="pair baseline and proposed instruction trials",
            )
            p.add_argument("--target", choices=TARGETS, default="codex")
            p.add_argument("--no-save", action="store_true")
        elif name == "runs":
            p.add_argument("id", nargs="?")
        elif name == "mcp":
            p.add_argument(
                "--suite", type=Path, help="explicitly enable offline runs for this reviewed suite"
            )
            p.add_argument("--agent", type=Path, help="fixed offline adapter for MCP runs")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.func(args) or 0
    except KeyError as e:
        print(f"session not found: {e}", file=sys.stderr)
    except (ValueError, OSError, ExecutionError, sqlite3.Error, subprocess.TimeoutExpired) as e:
        print(f"agent-replay: {e}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
