import json

import pytest

from agent_replay.adapters import Chat
from agent_replay.evals import CommandGrader, ContainsGrader, EvalTask, FileGrader, Submission
from agent_replay.fixes import Edit, Evidence, Fix
from agent_replay.history import history, record, save_fixes, saved_fixes
from agent_replay.runner import Trial, run_suite, summarize
from agent_replay.taxonomy import FailureCategory as Category

FIX = Fix(
    title="Add a trigger",
    cause="missing",
    root_cause="No rule covers this.",
    expected="It improves.",
    edits=[Edit(path="AGENTS.md", new="- When a test fails, print its log before editing.")],
)


class Fixture:
    name = "fixture"
    fingerprint = "fixture"

    def solve(self, prompt, files):
        assert "hidden answer" not in prompt
        if prompt == "timeout":
            raise TimeoutError("deadline")
        if ("print its log" in files["AGENTS.md"]) == (prompt == "improve"):
            return Submission(output="hidden answer", files={"a": "correct"}, cost_usd=0)
        return Submission(output="wrong")


def task(name):
    return EvalTask(
        version=1,
        id=name,
        prompt=name,
        categories=[Category.TEST_FAILURE],
        files={"a": "initial", "AGENTS.md": "# Rules\n"},
        checks=[ContainsGrader(needles=["Hidden Answer"]), FileGrader(path="a", equals="correct")],
    )


def test_pairs_and_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_REPLAY_HOME", str(tmp_path / "private"))
    assert history() == [] and not list(tmp_path.iterdir())
    tasks = [task("improve"), task("regress"), task("timeout")]
    result = run_suite(tasks, Fixture(), repeat=2, fix=FIX)
    assert result["comparison"] == dict(improved=2, regressed=2, ungraded=2, unchanged=0, p_value=1.0)
    assert result["fix"] == {"id": FIX.id, "title": "Add a trigger", "paths": ["AGENTS.md"]}
    assert result["summary"]["baseline"]["success_rate"] == 0.5
    assert result["summary"]["proposed"]["timeout"] == 2
    assert tasks[0].files == {"a": "initial", "AGENTS.md": "# Rules\n"}
    assert result["trials"][2]["variant"] == "proposed"
    assert "hidden answer" not in json.dumps(result)
    record(result)
    assert history(run_id=result["id"]) == [result]
    assert "trials" not in history()[0]
    assert history(run_id="invalid") == []
    with pytest.raises(ValueError, match="improve: the task does not include AGENTS.md"):
        run_suite([task("improve").model_copy(update={"files": {}})], Fixture(), fix=FIX)


def test_parallel_trials_keep_their_order_and_pairs():
    tasks = [task("improve"), task("regress")]
    one, many = (run_suite(tasks, Fixture(), repeat=6, fix=FIX, jobs=n) for n in (1, 6))
    key = [(t["task_id"], t["attempt"], t["variant"], t["status"]) for t in one["trials"]]
    assert key == [(t["task_id"], t["attempt"], t["variant"], t["status"]) for t in many["trials"]]
    assert many["by_task"]["improve"] == {"baseline": "0/6", "proposed": "6/6"}
    assert run_suite([tasks[0]], Fixture(), repeat=6, fix=FIX)["comparison"]["p_value"] == 0.03125


def test_a_run_that_cannot_be_graded_is_refused_or_ignored(tmp_path, monkeypatch):
    acted = task("improve").model_copy(update={"checks": [CommandGrader(pattern="npm test")]})
    chat = Chat("http://127.0.0.1:1/v1/chat/completions", "m", 1)
    with pytest.raises(ValueError, match="command and tool checks need"):
        run_suite([acted], chat)
    monkeypatch.setenv("AGENT_REPLAY_HOME", str(tmp_path))
    save_fixes([{**FIX.model_dump(), "id": FIX.id}])
    good = run_suite([task("improve")], Fixture(), fix=FIX)
    record(good)
    # Every trial of this rerun times out, so it must not replace the result above.
    record(run_suite([task("timeout")], Fixture(), fix=FIX))
    assert saved_fixes(1)[0]["result"]["id"] == good["id"]


def test_a_reworded_fix_replaces_the_untested_one_in_the_list(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_REPLAY_HOME", str(tmp_path))

    def save(new, *seqs, path="AGENTS.md"):
        turns = [Evidence(session_id="s", seq=n) for n in seqs]
        edit = Edit(path=path, old="# Rules", new=f"# Rules\n\n{new}")
        fix = FIX.model_copy(update={"title": new, "edits": [edit], "evidence": turns})
        save_fixes([{**fix.model_dump(), "id": fix.id}])
        return fix

    def listed():
        return [f["title"] for f in saved_fixes()]

    first = save("Ask before a deploy.", 1, 2)
    save("Ask before a paid run.", 9)
    save("Ask before you deploy.", 2, 3)
    save("Ask before a deploy, elsewhere.", 2, path="other/AGENTS.md")
    assert listed() == [
        "Ask before a deploy, elsewhere.",
        "Ask before you deploy.",
        "Ask before a paid run.",
    ]
    assert len(saved_fixes(2)) == 2 and saved_fixes(fix_id=first.id)[0]["title"] == first.title
    # A tested fix stays, because its result belongs to its own wording.
    record(run_suite([task("improve")], Fixture(), fix=first))
    assert listed()[-1] == first.title and len(listed()) == 4


def test_kept_answers_explain_a_score_and_never_overwrite(tmp_path):
    folder = tmp_path / "answers"
    run_suite([task("improve"), task("timeout")], Fixture(), fix=FIX, keep=folder)
    # A trial without an answer leaves no file.
    names = ["improve-1-baseline.json", "improve-1-proposed.json"]
    assert sorted(p.name for p in folder.iterdir()) == names
    saved = json.loads((folder / names[1]).read_text())
    assert (saved["status"], saved["output"], saved["trace"]) == ("pass", "hidden answer", None)
    assert saved["files"] == {"a": "correct"}
    assert [p.stat().st_mode & 0o777 for p in (folder, folder / names[1])] == [0o700, 0o600]
    with pytest.raises(ValueError, match="not empty"):
        run_suite([task("improve")], Fixture(), keep=folder)


def test_unknown_and_zero_cost_are_distinct():
    assert summarize([Trial("x", 1, "baseline")])["success_rate"] is None
    assert summarize([Trial("x", 1, "baseline")])["known_cost_usd"] is None
    assert summarize([Trial("x", 1, "baseline", cost_usd=0)])["known_cost_usd"] == 0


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
    first.files = {"z": "last", "a": "initial", "AGENTS.md": ""}
    second = first.model_copy(update={"files": dict(reversed(first.files.items()))})
    results = [run_suite([case], adapter, fix=FIX) for case in (first, second)]
    assert results[0]["tasks"] == results[1]["tasks"]
    assert payloads[:2] == payloads[2:]
    assert list(json.loads(payloads[1])["files"]) == ["AGENTS.md", "a", "z"]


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
    run = run_suite([pair], Fixture(), sandbox=verifier, fix=FIX)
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
