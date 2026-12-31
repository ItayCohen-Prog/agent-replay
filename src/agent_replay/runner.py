"""Run every trial from the same starting state and record only structured outcomes."""

from __future__ import annotations

import json
import statistics
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from .adapters import Adapter, Imported, InvalidAnswer
from .evals import ContainsGrader, EvalTask, FileGrader, PythonGrader, Submission, validate_tree
from .index import excerpt
from .sandbox import ExecutionError, Sandbox
from .suggestions import RULES, TARGETS, proposed_file
from .taxonomy import FailureCategory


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
    output_tokens: int | None = None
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


def _trial(task, attempt, variant, files, adapter, sandbox) -> Trial:
    trial = Trial(task.id, attempt, variant)
    start = time.monotonic()
    try:
        # Match the canonical file order in EvalTask.fingerprint, in both arms.
        answer = adapter.solve(task.prompt, dict(sorted(files.items())))
        trial.latency_ms = (
            answer.latency_ms
            if isinstance(adapter, Imported)
            else round((time.monotonic() - start) * 1000)
        )
        trial.cost_usd = answer.cost_usd
        trial.served_model = excerpt(answer.served_model) or None
        trial.input_tokens = answer.input_tokens
        trial.output_tokens = answer.output_tokens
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
    )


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


def select_tasks(tasks: list[EvalTask], rule: FailureCategory | None) -> list[EvalTask]:
    if rule:
        tasks = [task for task in tasks if rule in task.categories]
        if not tasks:
            raise ValueError("no tasks tagged with that signal")
    return tasks


def run_suite(
    tasks: list[EvalTask],
    adapter: Adapter,
    *,
    sandbox: Sandbox | None = None,
    repeat: int = 1,
    rule: FailureCategory | None = None,
    target: str = "codex",
) -> dict:
    tasks = select_tasks(tasks, rule)
    if not tasks or not 1 <= repeat <= 50 or any(not t.checks for t in tasks):
        raise ValueError("supply reviewed tasks with checks and 1 to 50 trials")
    if isinstance(adapter, Imported) and (len(tasks) != 1 or repeat != 1 or rule):
        raise ValueError("an imported submission scores one task once")
    if not sandbox and any(isinstance(c, PythonGrader) for t in tasks for c in t.checks):
        raise ValueError("Python checks require a sandbox")
    started = datetime.now(UTC).isoformat()
    trials = []
    path = TARGETS[target]
    if rule:
        for task in tasks:
            existing = task.files.get(path, "")
            if RULES[rule] in existing:
                raise ValueError(f"{task.id} already contains the proposed rule")
            validate_tree(task.files | {path: proposed_file(path, existing, [rule])})
    for task in tasks:
        variants = [("baseline", task.files)]
        if rule:
            new = proposed_file(path, task.files.get(path, ""), [rule])
            variants.append(("proposed", task.files | {path: new}))
        for attempt in range(1, repeat + 1):
            # Alternate which variant runs first to reduce order effects.
            for variant, files in variants if attempt % 2 else reversed(variants):
                trials.append(_trial(task, attempt, variant, files, adapter, sandbox))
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
        rule=rule.value if rule else None,
        target=path if rule else None,
        instruction=RULES[rule] if rule else None,
        summary={
            name: summarize([t for t in trials if t.variant == name])
            for name in ("baseline", "proposed")
            if rule or name == "baseline"
        },
        comparison=_compare(trials) if rule else None,
        trials=[asdict(t) for t in trials],
    )


def render_run(run: dict) -> str:
    lines = [f"Run {run['id']} · {run['adapter']}"]
    for name, s in run["summary"].items():
        rate = f"{s['success_rate']:.1%}" if s["graded"] else "n/a"
        latency = f"{s['median_latency_ms']:g} ms" if s["median_latency_ms"] is not None else "unknown"
        cost = f"${s['known_cost_usd']:.6f}" if s["cost_samples"] else "unknown"
        lines.append(
            f"  {name}  {s['pass']}/{s['graded']} passed ({rate})  {s['error']} errors  "
            f"{s['timeout']} timeouts  median {latency}  cost {cost} ({s['cost_samples']}/{s['trials']} known)"
        )
    if pairs := run.get("comparison"):
        lines.append("  Paired trials  " + "  ".join(f"{n} {k}" for k, n in pairs.items()))
    for trial in run.get("trials", []):
        if trial["status"] != "pass":
            lines.append(
                f"  {trial['task_id']} #{trial['attempt']} {trial['variant']} "
                f"{trial['status']}: {trial['detail']}"
            )
    return "\n".join(lines)
