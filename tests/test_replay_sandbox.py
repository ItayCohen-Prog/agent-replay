"""These tests require a pre-pulled Python image. CI explicitly enables them."""

import os
import subprocess

import pytest

from agent_replay.sandbox import ExecutionError, Sandbox

pytestmark = pytest.mark.skipif(
    not os.getenv("REPLAY_TEST_ENGINE"), reason="set REPLAY_TEST_ENGINE to run OCI tests"
)


def _sandbox():
    """Shared CI machines can stall a container for half a minute. Only one test measures time."""
    return Sandbox(os.environ["REPLAY_TEST_ENGINE"], timeout=180)


def test_boundary_and_clean_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("REPLAY_FIXTURE_SECRET", "do not forward")
    sandbox = _sandbox()
    code = """
import os,socket
assert os.getuid()!=0 and 'REPLAY_FIXTURE_SECRET' not in os.environ
assert [name for _,name in socket.if_nameindex()] == ['lo']
assert os.listdir('.')==['hello']
assert open('hello').read()=='world'
open('private','w').write('one trial only')
print('ok')
"""
    for _ in range(2):
        assert sandbox.run(role="solver", code=code, files={"hello": "world"}, prompt="go") == b"ok\n"


def test_limits_and_teardown():
    engine = os.environ["REPLAY_TEST_ENGINE"]
    sandbox = Sandbox(engine, timeout=3)

    def containers():
        return set(
            subprocess.check_output(
                [engine, "ps", "--filter", "name=agent-replay-", "--format", "{{.Names}}"]
            ).splitlines()
        )

    before = containers()
    for code, error in (
        ("while True: pass", TimeoutError),
        ("print('X'*3000000)", ExecutionError),
        ("raise RuntimeError('private')", ExecutionError),
    ):
        with pytest.raises(error) as outcome:
            sandbox.run(role="solver", code=code, files={}, prompt="go")
        assert "private" not in str(outcome.value)
        assert not containers() - before


def test_python_grading_separates_candidate_defects_from_broken_checks():
    from pathlib import Path

    from agent_replay.evals import PythonGrader, Submission, load_suite
    from agent_replay.runner import run_suite

    (task,) = load_suite(Path("examples/replay/tasks"))

    class Answers:
        name = fingerprint = "fixture"
        candidates = iter(
            [
                "def after_discount(a,b): return max(0,a-b)",
                "invalid python",
                "def unrelated(): pass",
                "def after_discount(a,b): return a / 0",
                "def after_discount(a): return a",
                "after_discount = None",
                "import sys; sys.exit(0)",
                "import argparse; argparse.ArgumentParser().error('bad')",
                "def after_discount(a,b): raise SystemExit(1)",
            ]
        )

        def solve(self, prompt, files):
            return Submission(files={"price.py": next(self.candidates)})

    sandbox = _sandbox()
    run = run_suite([task], Answers(), repeat=9, sandbox=sandbox)
    assert [t["status"] for t in run["trials"]] == ["pass"] + ["fail"] * 8
    assert run["summary"]["baseline"]["success_rate"] == 1 / 9

    for code in ("raise RuntimeError('grader malfunction')", "raise SystemExit(0)"):
        task.checks = [PythonGrader(code=code)]
        Answers.candidates = iter([""])
        broken = run_suite([task], Answers(), sandbox=sandbox)
        assert broken["trials"][0]["status"] == "error"
        assert broken["summary"]["baseline"]["success_rate"] is None


@pytest.mark.parametrize(
    ("files", "check", "expected"),
    [
        (
            {"statistics.py": "def mean(numbers): return -1"},
            "from statistics import mean\nassert mean([1,3])==2",
            "fail",
        ),
        (
            {"statistics.py": "def custom(): return 42"},
            "from statistics import custom\nassert custom()==42",
            "pass",
        ),
        ({"json.py": "def loads(value): return 0"}, "import json\nassert json.loads('1')==1", "fail"),
        ({"sys.py": "name='workspace'"}, "import sys", "import_conflict"),
        (
            {"pip/version.py": "version='broken'"},
            "import pip\nassert pip.__version__",
            "import_conflict",
        ),
        (
            {"pip/version.py": "version='submitted'", "pip/__init__.py": ""},
            "from pip.version import version\nassert version=='submitted'",
            "pass",
        ),
    ],
)
def test_grader_resolves_candidate_modules(files, check, expected):
    import json

    runtime = _sandbox()
    assert json.loads(runtime.run(role="check", files=files, code=check, output="")) == expected


def test_grader_protocol_is_separate_from_native_and_subprocess_output():
    from agent_replay.evals import EvalTask, PythonGrader, Submission
    from agent_replay.runner import run_suite

    check = PythonGrader(
        code="""
import os, subprocess, sys
os.write(1,b'diagnostic')
assert subprocess.run([sys.executable,'cli.py']).returncode == 0
"""
    )
    task = EvalTask(version=1, id="fixture-cli", prompt="Write the CLI", checks=[check])

    class Commands:
        name = fingerprint = "fixture"
        statuses = iter([0, 1])

        def solve(self, prompt, files):
            return Submission(
                files={
                    "cli.py": f"print('sample private output')\nraise SystemExit({next(self.statuses)})"
                }
            )

    run = run_suite([task], Commands(), repeat=2, sandbox=_sandbox())
    assert [t["status"] for t in run["trials"]] == ["pass", "fail"]
    assert run["summary"]["baseline"]["success_rate"] == 0.5
    assert "private output" not in str(run)


def test_import_collision_is_attributed_to_original_or_submitted_tree():
    from pathlib import Path

    from agent_replay.evals import Submission, load_suite
    from agent_replay.runner import run_suite

    (task,) = load_suite(Path("examples/replay/tasks"))
    sandbox = _sandbox()

    class Conflicts:
        name = fingerprint = "fixture"
        extras = iter([{"sys.py": ""}, {"price/__init__.py": ""}, {}])

        def solve(self, prompt, files):
            return Submission(
                files={"price.py": "def after_discount(a,b): return -1", **next(self.extras)}
            )

    run = run_suite([task], Conflicts(), repeat=2, sandbox=sandbox)
    assert [(t["status"], t["detail"]) for t in run["trials"]] == [
        ("fail", "Candidate introduced a conflicting Python module")
    ] * 2
    task.files["sys.py"] = ""
    broken = run_suite([task], Conflicts(), sandbox=sandbox)
    assert broken["summary"]["baseline"]["error"] == 1


def test_nested_module_and_package_collision_cannot_shadow_the_graded_function():
    import json

    sandbox = _sandbox()
    start = {"shop/__init__.py": "", "shop/price.py": "def f(): return -1"}
    combined = {**start, "shop/price/__init__.py": "def f(): return 2"}
    check = "from shop.price import f\nassert f()==2"
    for files, expected in [(start, "candidate_conflict"), (combined, "import_conflict")]:
        status = sandbox.run(
            role="check", files=combined, starting_paths=sorted(files), code=check, output=""
        )
        assert json.loads(status) == expected
