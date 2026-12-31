import json
from pathlib import Path

import pytest
from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.evals import ContainsGrader, EvalTask, FileGrader, Submission
from agent_replay.history import history, record
from agent_replay.index import Index
from agent_replay.mining import mine_index
from agent_replay.runner import Trial, run_suite, summarize
from agent_replay.suggestions import RULES, proposed_file, suggest_config
from agent_replay.taxonomy import FailureCategory as Category


class Fixture:
    name = "fixture"
    fingerprint = "fixture"

    def solve(self, prompt, files):
        assert "hidden answer" not in prompt
        if prompt == "timeout":
            raise TimeoutError("deadline")
        if ("AGENTS.md" in files) == (prompt == "improve"):
            return Submission(output="hidden answer", files={"a": "correct"}, cost_usd=0)
        return Submission(output="wrong")


def task(name):
    return EvalTask(
        version=1,
        id=name,
        prompt=name,
        categories=[Category.TEST_FAILURE],
        files={"a": "initial"},
        checks=[ContainsGrader(needles=["Hidden Answer"]), FileGrader(path="a", equals="correct")],
    )


def test_pairs_and_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_REPLAY_HOME", str(tmp_path / "private"))
    assert history() == [] and not list(tmp_path.iterdir())
    tasks = [task("improve"), task("regress"), task("timeout")]
    result = run_suite(tasks, Fixture(), repeat=2, rule=Category.TEST_FAILURE)
    assert result["comparison"] == dict(improved=2, regressed=2, ungraded=2, unchanged=0)
    assert result["summary"]["baseline"]["success_rate"] == 0.5
    assert result["summary"]["proposed"]["timeout"] == 2
    assert tasks[0].files == {"a": "initial"}
    assert result["trials"][2]["variant"] == "proposed"
    assert "hidden answer" not in json.dumps(result)
    record(result)
    assert history(run_id=result["id"]) == [result]
    assert "trials" not in history()[0]
    assert history(run_id="invalid") == []
    with pytest.raises(ValueError, match="tagged"):
        run_suite(tasks, Fixture(), rule=Category.API_ERROR)


def test_unknown_and_zero_cost_are_distinct():
    assert summarize([Trial("x", 1, "baseline")])["success_rate"] is None
    assert summarize([Trial("x", 1, "baseline")])["known_cost_usd"] is None
    assert summarize([Trial("x", 1, "baseline", cost_usd=0)])["known_cost_usd"] == 0


def test_suggestions_preview_only(tmp_path: Path):
    idx = Index.open(write_index(tmp_path / "index.db", FIXTURE_SESSIONS))
    report = mine_index(idx, category="test_failure")
    diff = suggest_config(report, "codex", repo=tmp_path)
    assert "codex:fixture-tests #2" in diff and "+++ b/AGENTS.md" in diff
    path = tmp_path / "AGENTS.md"
    assert not path.exists()
    path.write_text(RULES[Category.TEST_FAILURE])
    assert "already present" in suggest_config(report, "codex", repo=tmp_path)
    assert "No recurring" in suggest_config(report, minimum=2)
    assert "alwaysApply: true" in proposed_file("proposal.mdc", "", [Category.TEST_FAILURE])


def test_fingerprint_and_solver_see_same_workspace_order(monkeypatch):
    from agent_replay.adapters import Chat

    payloads = []

    def send(self, headers, body):
        payloads.append(body["messages"][1]["content"])
        return json.dumps(
            {"choices": [{"message": {"content": '{"output":"hidden answer","files":{"a":"correct"}}'}}]}
        )

    monkeypatch.setattr(Chat, "_request", send)
    adapter = Chat("http://localhost:1234", "fixture", 5)
    first = task("fixture")
    first.files = {"z": "last", "a": "initial"}
    second = first.model_copy(update={"files": dict(reversed(first.files.items()))})
    results = [run_suite([case], adapter, rule=Category.TEST_FAILURE) for case in (first, second)]
    assert results[0]["tasks"] == results[1]["tasks"]
    assert payloads[:2] == payloads[2:]
    assert list(json.loads(payloads[1])["files"]) == ["AGENTS.md", "a", "z"]


def test_mixed_suite_ignores_unrelated_runtime_requirements(tmp_path, monkeypatch, capsys):
    from agent_replay.adapters import Chat
    from agent_replay.cli import main
    from agent_replay.evals import PythonGrader, save_task

    selected = task("improve")
    unrelated = task("untagged")
    unrelated.categories = [Category.MISSING_PATH]
    unrelated.checks = [PythonGrader(code="assert False")]
    for case in [selected, unrelated]:
        save_task(case, tmp_path / (case.id + ".json"))
    assert (
        run_suite([selected, unrelated], Fixture(), rule=Category.TEST_FAILURE)["comparison"]["improved"]
        == 1
    )
    with pytest.raises(ValueError, match="require a sandbox"):
        run_suite([selected, unrelated], Fixture(), rule=Category.MISSING_PATH)
    monkeypatch.setenv("PATH", str(tmp_path))
    requests = []

    def exchange(self, headers, body):
        requests.append(body)
        return json.dumps(
            {"choices": [{"message": {"content": '{"output":"hidden answer","files":{"a":"correct"}}'}}]}
        )

    monkeypatch.setattr(Chat, "_request", exchange)
    status = main(
        [
            "run",
            str(tmp_path),
            "--compare-rule",
            "test_failure",
            "--endpoint",
            "http://localhost:1234",
            "--model",
            "local",
            "--allow-send",
            "--json",
            "--no-save",
        ]
    )
    assert status == 0 and len(requests) == 2
    result = json.loads(capsys.readouterr().out)
    assert list(result["tasks"]) == ["improve"] and result["engine"] is None


def test_first_failure_cannot_be_overwritten_by_later_verifier_errors():
    from agent_replay.evals import PythonGrader

    class Verifier:
        engine = image = "fixture"
        timeout = 1
        calls = 0

        def run(self, **request):
            self.calls += 1
            if request["files"]["a"] != "correct":
                raise TimeoutError("missing prerequisite")
            return b'"pass"'

    pair = task("improve")
    pair.checks = [pair.checks[1], PythonGrader(code="assert True")]
    verifier = Verifier()
    run = run_suite([pair], Fixture(), sandbox=verifier, rule=Category.TEST_FAILURE)
    assert verifier.calls == 1
    assert run["comparison"]["improved"] == 1
    assert run["trials"][0]["detail"] == "Failed #1 file"
    assert run["summary"]["baseline"]["success_rate"] == 0


@pytest.mark.parametrize("files", [{"price.py": "def f(): pass\0"}, {"é" * 128: "text"}])
def test_unmaterializable_model_files_are_graded_failures(monkeypatch, files):
    from agent_replay.adapters import Chat

    def exchange(self, headers, body):
        answer = json.dumps({"files": files})
        return json.dumps({"choices": [{"message": {"content": answer}}]})

    monkeypatch.setattr(Chat, "_request", exchange)
    run = run_suite([task("fixture")], Chat("http://localhost:1234", "fixture", 5))
    assert run["summary"]["baseline"]["fail"] == 1
    assert run["summary"]["baseline"]["success_rate"] == 0
