"""Run every trial from the same starting state and record only structured outcomes."""

from __future__ import annotations

import json
import math
import os
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from .adapters import Adapter, Imported, InvalidAnswer
from .evals import (
    AnswerGrader,
    CommandGrader,
    ContainsGrader,
    EvalTask,
    FileGrader,
    PythonGrader,
    Submission,
    ToolGrader,
    validate_tree,
)
from .fixes import Fix, apply_fix
from .index import excerpt
from .sandbox import ExecutionError, Sandbox


@dataclass
class Trial:
    task_id: str
    attempt: int
    variant: str
    status: str = "error"
    latency_ms: int | None = None
    cost_usd: float | None = None
    served_model: str | None = None
    input_tokens: int | None = None
    cached_tokens: int | None = None
    output_tokens: int | None = None
    tool_calls: int | None = None
    elapsed_ms: int = 0
    passed_checks: int = 0
    detail: str = ""


def _grade(
    task: EvalTask, submission: Submission, start: dict[str, str], sandbox: Sandbox | None, trial: Trial
):
    workspace = dict(sorted((start | submission.files).items()))
    try:
        validate_tree(workspace)
    except ValueError:
        trial.status, trial.detail = (
            "fail",
            "Candidate conflicts with starting workspace or exceeds limits",
        )
        return
    for i, check in enumerate(task.checks, 1):
        if isinstance(check, ContainsGrader):
            answer = submission.output.casefold()
            ok = all(n.casefold() in answer for n in check.needles)
        elif isinstance(check, FileGrader):
            ok = workspace.get(check.path) == check.equals
        elif isinstance(check, AnswerGrader):
            ok = check.passes(submission.output)
        elif isinstance(check, CommandGrader | ToolGrader):
            if submission.trace is None:
                raise ExecutionError("a tool check needs a solver that records tool calls")
            ok = check.passes(submission.trace)
        else:
            if not sandbox:
                raise ExecutionError("a Python check requires a container runtime")
            status = json.loads(
                sandbox.run(
                    role="check",
                    output=submission.output,
                    files=workspace,
                    starting_paths=sorted(start),
                    code=check.code,
                )
            )
            if status == "candidate_conflict":
                trial.status, trial.detail = "fail", "Candidate introduced a conflicting Python module"
                return
            if status == "import_conflict":
                raise ExecutionError(
                    "Workspace import conflicts with a built-in, frozen or namespace module"
                )
            if status not in ("pass", "fail"):
                raise ExecutionError("unexpected verifier result")
            ok = status == "pass"
        if not ok:
            # The outcome is final. A later timeout must not erase this failure.
            trial.status, trial.detail = "fail", f"Failed #{i} {check.kind}"
            return
        trial.passed_checks += 1
    trial.status, trial.detail = "pass", "All checks passed"


def _keep(folder: Path, trial: Trial, answer: Submission):
    """Save what the agent did, so a surprising score can be explained."""
    path = folder / f"{trial.task_id}-{trial.attempt}-{trial.variant}.json"
    shown = answer.model_dump(mode="json", include={"trace", "output", "files"})
    with open(path, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
        json.dump(asdict(trial) | shown, f, indent=2, ensure_ascii=False)


def _trial(task, attempt, variant, files, home, adapter, sandbox, keep=None) -> Trial:
    trial, answer = Trial(task.id, attempt, variant), None
    start = time.monotonic()
    try:
        # Match the canonical file order in EvalTask.fingerprint, in both arms.
        extra = {"home": dict(sorted(home.items()))} if home else {}
        answer = adapter.solve(task.prompt, dict(sorted(files.items())), **extra)
        trial.latency_ms = (
            answer.latency_ms
            if isinstance(adapter, Imported)
            else round((time.monotonic() - start) * 1000)
        )
        trial.cost_usd = answer.cost_usd
        trial.served_model = excerpt(answer.served_model) or None
        trial.input_tokens = answer.input_tokens
        trial.cached_tokens = answer.cached_tokens
        trial.output_tokens = answer.output_tokens
        trial.tool_calls = None if answer.trace is None else len(answer.trace)
        if isinstance(answer, InvalidAnswer):
            trial.status, trial.detail = "fail", "Invalid candidate JSON or workspace"
        else:
            _grade(task, answer, files, sandbox, trial)
    except TimeoutError as e:
        trial.status = "timeout"
        trial.detail = str(e)
    except ExecutionError as e:
        trial.detail = str(e)
    except (ValueError, OSError):
        trial.detail = "Invalid workspace, verifier response or runtime"
    trial.elapsed_ms = round((time.monotonic() - start) * 1000)
    if keep and isinstance(answer, Submission):
        _keep(keep, trial, answer)
    return trial


def summarize(trials: list[Trial]) -> dict:
    counts = {key: sum(t.status == key for t in trials) for key in ("pass", "fail", "timeout", "error")}
    graded = counts["pass"] + counts["fail"]
    latencies = [t.latency_ms for t in trials if t.latency_ms is not None]
    costs = [t.cost_usd for t in trials if t.cost_usd is not None]
    return dict(
        trials=len(trials),
        **counts,
        graded=graded,
        success_rate=counts["pass"] / graded if graded else None,
        median_latency_ms=statistics.median(latencies) if latencies else None,
        latency_samples=len(latencies),
        known_cost_usd=round(sum(costs), 10) if costs else None,
        cost_samples=len(costs),
        input_tokens=sum(t.input_tokens or 0 for t in trials),
        cached_tokens=sum(t.cached_tokens or 0 for t in trials),
        output_tokens=sum(t.output_tokens or 0 for t in trials),
        token_samples=sum(t.input_tokens is not None for t in trials),
    )


def _sign_test(improved: int, regressed: int) -> float | None:
    """Exact two-sided chance of a split at least this uneven if the fix did nothing."""
    n = improved + regressed
    if not n:
        return None
    tail = sum(math.comb(n, k) for k in range(max(improved, regressed), n + 1)) / 2**n
    return min(1.0, 2 * tail)


def _compare(trials):
    verdicts = {(t.task_id, t.attempt, t.variant): t.status for t in trials}
    counts = dict(improved=0, regressed=0, unchanged=0, ungraded=0)
    for trial in trials:
        if trial.variant == "baseline":
            other = verdicts[trial.task_id, trial.attempt, "proposed"]
            if not {trial.status, other} <= {"pass", "fail"}:
                counts["ungraded"] += 1
            elif other == trial.status:
                counts["unchanged"] += 1
            elif other == "pass":
                counts["improved"] += 1
            else:
                counts["regressed"] += 1
    return counts


def _by_task(trials: list[Trial]) -> dict:
    """Passes per case, so one easy case cannot carry the average."""
    table: dict[str, dict[str, str]] = {}
    for trial in trials:
        table.setdefault(trial.task_id, {}).setdefault(trial.variant, [0, 0])
        cell = table[trial.task_id][trial.variant]
        cell[0] += trial.status == "pass"
        cell[1] += trial.status in {"pass", "fail"}
    return {task: {v: f"{p}/{n}" for v, (p, n) in cells.items()} for task, cells in table.items()}


def run_suite(
    tasks: list[EvalTask],
    adapter: Adapter,
    *,
    sandbox: Sandbox | None = None,
    repeat: int = 1,
    fix: Fix | None = None,
    jobs: int = 1,
    keep: Path | None = None,
) -> dict:
    if not tasks or not 1 <= repeat <= 50 or any(not t.checks for t in tasks):
        raise ValueError("supply reviewed tasks with checks and 1 to 50 trials")
    if not 1 <= jobs <= 16:
        raise ValueError("run 1 to 16 trials at a time")
    if isinstance(adapter, Imported) and (len(tasks) != 1 or repeat != 1 or fix):
        raise ValueError("an imported submission scores one task once")
    if any(t.home for t in tasks) and not getattr(adapter, "uses_home", False):
        raise ValueError("tasks with home files need --claude")
    if not getattr(adapter, "records_tools", True) and any(
        isinstance(c, CommandGrader | ToolGrader) for t in tasks for c in t.checks
    ):
        raise ValueError("command and tool checks need --claude or an agent that returns a trace")
    if not sandbox and any(isinstance(c, PythonGrader) for t in tasks for c in t.checks):
        raise ValueError("Python checks require a sandbox")
    if hasattr(adapter, "check_ready"):
        adapter.check_ready()
    if keep:
        keep.mkdir(parents=True, mode=0o700, exist_ok=True)
        if any(keep.iterdir()):
            raise ValueError(f"{keep} is not empty")
    started = datetime.now(UTC).isoformat()
    plan = []
    for task in tasks:
        variants = [("baseline", task.files, task.home)]
        if fix:
            try:
                variants.append(("proposed", *apply_fix(fix, task.files, task.home)))
            except ValueError as error:
                raise ValueError(f"{task.id}: {error}") from None
        for attempt in range(1, repeat + 1):
            # Alternate which variant runs first to reduce order effects.
            for variant, files, home in variants if attempt % 2 else reversed(variants):
                plan.append((task, attempt, variant, files, home, adapter, sandbox, keep))
    if jobs == 1:
        trials = [_trial(*item) for item in plan]
    else:
        with ThreadPoolExecutor(jobs) as pool:
            trials = list(pool.map(lambda item: _trial(*item), plan))
    comparison = None
    if fix:
        comparison = _compare(trials)
        comparison["p_value"] = _sign_test(comparison["improved"], comparison["regressed"])
    return dict(
        id=uuid.uuid4().hex,
        started_at=started,
        adapter=excerpt(adapter.name),
        rates_per_million=getattr(adapter, "rates", None),
        adapter_hash=adapter.fingerprint,
        tasks={t.id: t.fingerprint() for t in tasks},
        image=sandbox.image if sandbox else None,
        engine=sandbox.engine if sandbox else None,
        timeout=sandbox.timeout if sandbox else getattr(adapter, "timeout", None),
        fix=dict(id=fix.id, title=fix.title, paths=[e.path for e in fix.edits]) if fix else None,
        summary={
            name: summarize([t for t in trials if t.variant == name])
            for name in ("baseline", "proposed")
            if fix or name == "baseline"
        },
        comparison=comparison,
        by_task=_by_task(trials),
        trials=[asdict(t) for t in trials],
    )


def render_run(run: dict) -> str:
    lines = [f"Run {run['id']} · {run['adapter']}"]
    if fix := run.get("fix"):
        lines.append(f"  Fix {fix['id']}  {fix['title']}")
    for name, s in run["summary"].items():
        rate = f"{s['success_rate']:.1%}" if s["graded"] else "n/a"
        latency = f"{s['median_latency_ms']:g} ms" if s["median_latency_ms"] is not None else "unknown"
        cost = f"${s['known_cost_usd']:.6f}" if s["cost_samples"] else "unknown"
        lines.append(
            f"  {name}  {s['pass']}/{s['graded']} passed ({rate})  {s['error']} errors  "
            f"{s['timeout']} timeouts  median {latency}  cost {cost} ({s['cost_samples']}/{s['trials']} known)"
        )
        if s["token_samples"]:
            lines.append(
                f"    tokens  {s['input_tokens']:,} in ({s['cached_tokens']:,} cached)  "
                f"{s['output_tokens']:,} out"
            )
    if pairs := run.get("comparison"):
        counts = "  ".join(f"{n} {k}" for k, n in pairs.items() if k != "p_value")
        chance = pairs["p_value"]
        lines.append(f"  Paired trials  {counts}" + (f"  p={chance:.2g}" if chance is not None else ""))
        for task, cells in run["by_task"].items():
            lines.append(f"    {task}  {cells['baseline']} → {cells['proposed']}")
    for trial in run.get("trials", []):
        if trial["status"] != "pass":
            lines.append(
                f"  {trial['task_id']} #{trial['attempt']} {trial['variant']} "
                f"{trial['status']}: {trial['detail']}"
            )
    return "\n".join(lines)
