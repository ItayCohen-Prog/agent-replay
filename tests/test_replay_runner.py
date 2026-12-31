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
