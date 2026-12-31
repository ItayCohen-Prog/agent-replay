import subprocess

import pytest
from pydantic import ValidationError
from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.evals import (
    ContainsGrader,
    EvalTask,
    Submission,
    extract_task,
    load_suite,
    load_task,
    save_task,
    snapshot,
)
from agent_replay.index import Index


def test_extract_selects_prompt_without_copying_answer(tmp_path):
    idx = Index.open(write_index(tmp_path / "index.db", FIXTURE_SESSIONS))
    task = extract_task(idx, "claude:fixture-ok")
    assert task.prompt == "Add a /health endpoint that returns ok."
    assert task.harness == "Claude Code CLI"
    assert task.source_session_id == "claude:fixture-ok"
    assert task.id.startswith("eval-")
    assert not task.checks and "Added GET" not in task.model_dump_json()
    path = tmp_path / "draft.json"
    save_task(task, path)
    assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        save_task(task, path)
    with pytest.raises(ValueError, match="draft"):
        load_suite(path)
    assert load_task(path) == task
    for sid in ("claude:missing", "claude:fixture-hidden"):
        with pytest.raises(KeyError):
            extract_task(idx, sid)


def test_turn_and_fingerprint(tmp_path):
    idx = Index.open(
        write_index(
            tmp_path / "index.db",
            [
                {
                    "id": "fixture",
                    "source": "codex",
                    "messages": [
                        ("user", "hello"),
                        ("user", "Fix token=hiddenValue"),
                        ("tool_result", "1 failed"),
                    ],
                }
            ],
        )
    )
    task = extract_task(idx, "fixture", seq=2, checks=[ContainsGrader(needles=["done"])])
    assert task.prompt_seq == 1 and "hiddenValue" not in task.prompt
    assert task.categories == ["incomplete", "test_failure"]
    assert extract_task(idx, "fixture").id == task.id
    assert task.fingerprint() != extract_task(idx, "fixture", seq=1).fingerprint()
    with pytest.raises(ValueError):
        extract_task(idx, "fixture", seq=100)
    save_task(task, tmp_path / "task.json")
    assert load_suite(tmp_path) == [task]
    save_task(task, tmp_path / "duplicate.json")
    with pytest.raises(ValueError, match="duplicate"):
        load_suite(tmp_path)


@pytest.mark.parametrize(
    "name",
    [
        "a/../../b",
        "/home/path",
        "a\\b",
        ".git/config",
        "a//b",
        "a/./b",
        "a\0b",
        "é" * 128,
        "folder/" + "א" * 128,
    ],
)
def test_path_validation(name):
    with pytest.raises(ValidationError):
        Submission(files={name: "x"})
    with pytest.raises(ValidationError):
        EvalTask(version=1, id="x", prompt="go", files={name: "x"})


def test_reject_binary_content_before_execution():
    files = {"price.py": "print(1)\0"}
    with pytest.raises(ValidationError, match="NUL"):
        Submission(files=files)
    with pytest.raises(ValidationError, match="NUL"):
        EvalTask(version=1, id="fixture", prompt="Fix", files=files)


def test_invalid_contracts():
    for raw in (
        {"version": 2},
        {"command": "anything"},
        {"prompt": " "},
        {"checks": [{"kind": "contains", "needles": []}]},
        {"files": {"a": "", "a/b": ""}},
    ):
        with pytest.raises(ValidationError):
            EvalTask.model_validate({"version": 1, "id": "x", "prompt": "go", **raw})
    with pytest.raises(ValidationError):
        Submission(cost_usd=float("nan"))


def test_snapshot_uses_committed_blobs_only(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True)

    git("init", "-q")
    (tmp_path / "module.py").write_text("original")
    (tmp_path / "other.py").write_text("unrelated")
    (tmp_path / "link").symlink_to("module.py")
    git("add", "module.py", "other.py", "link")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=noreply@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "synthetic",
    )
    (tmp_path / "module.py").write_text("dirty")
    data = snapshot(tmp_path, "HEAD", ["module.py"])
    assert data["files"] == {"module.py": "original"}
    assert len(data["commit"]) in {40, 64}
    for name in ("link", ".env.local", "*.py", "../path", "missing"):
        with pytest.raises(ValueError):
            snapshot(tmp_path, "HEAD", [name])


def test_preserve_exact_text_in_checks_code_and_prompt(tmp_path):
    from agent_replay.adapters import Imported
    from agent_replay.evals import PythonGrader
    from agent_replay.runner import run_suite

    literal = ContainsGrader(needles=[" ok "])
    code = PythonGrader(code="\nassert True\n")
    task = EvalTask(version=1, id="fixture", prompt="  fixed-width prompt\n", checks=[literal, code])
    save_task(task, tmp_path / "case.json")
    restored = load_task(tmp_path / "case.json")
    assert restored.checks[1].code == "\nassert True\n"
    assert restored.prompt == "  fixed-width prompt\n"
    assert restored.checks[0].needles == [" ok "]
    restored.checks.pop()
    path = tmp_path / "submission.json"
    path.write_text('{"output":"BROKEN"}')
    assert run_suite([restored], Imported(path))["summary"]["baseline"]["fail"] == 1
    path.write_text('{"output":"It is OK now"}')
    assert run_suite([restored], Imported(path))["summary"]["baseline"]["pass"] == 1
    with pytest.raises(ValueError):
        ContainsGrader(needles=[" \n "])


def test_namespace_conflicts_checked_before_imports(tmp_path, monkeypatch):
    import sys

    from agent_replay.worker import prepare_imports

    # Simulate a not-yet-imported regular package installed in the verifier image.
    name = "fixture_unloaded_package"
    package = tmp_path / "site" / name
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("raise AssertionError('must not import')")
    monkeypatch.syspath_prepend(str(package.parent))
    assert name not in sys.modules
    assert not prepare_imports({name + "/version.py": "def parse(s): return 'wrong'"}, tmp_path / "work")
    assert name not in sys.modules
