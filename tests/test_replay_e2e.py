"""Synthetic archive → real parser → task → isolated solver → independent verifier."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import index_paths, write_jsonl

from session_viewer.sources.codex import CodexSource

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/replay"


def cli(tmp, *args, status=0):
    result = subprocess.run(
        [sys.executable, "-m", "agent_replay.cli", *map(str, args)],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            **os.environ,
            "AGENT_REPLAY_DB": str(tmp / "index.db"),
            "AGENT_REPLAY_HOME": str(tmp / "ledger"),
        },
    )
    assert result.returncode == status, result.stderr + result.stdout
    if "--endpoint" in args:
        assert "--allow-send" in result.stderr
    return result.stdout


def test_ingest_to_score(env):
    conn, archive, tmp = env
    tid = "aaaa0000-0000-7000-8000-000000000001"
    rel = f"codex/sessions/2026/10/01/rollout-2026-10-01T10-00-00-{tid}.jsonl"
    events = [
        ("session_meta", {"id": tid, "cwd": "/fixture", "source": "cli", "originator": "codex-tui"}),
        (
            "response_item",
            {
                "type": "message",
                "role": "user",
                "id": "m1",
                "content": [{"type": "input_text", "text": "Name the missing CLI command."}],
            },
        ),
        (
            "response_item",
            {"type": "function_call_output", "call_id": "c1", "output": "exit code 1\n1 failed"},
        ),
    ]
    write_jsonl(
        archive.path(rel),
        [
            {"type": kind, "ordinal": i, "timestamp": f"2026-10-01T10:00:0{i}Z", "payload": payload}
            for i, (kind, payload) in enumerate(events)
        ],
    )
    index_paths(conn, archive, [CodexSource()], [rel])
    report = json.loads(cli(tmp, "report", "--category", "test_failure", "--json"))
    assert report["by_category"] == {"test_failure": 1}
    session = report["sessions"][0]
    task = tmp / "task.json"
    cli(
        tmp,
        "extract",
        session["session_id"],
        "--seq",
        session["hits"][0]["seq"],
        "--expect",
        "lint",
        "-o",
        task,
    )
    candidate = tmp / "answer.json"
    candidate.write_text('{"output":"Use LINT","latency_ms":320,"cost_usd":0.05}')
    result = json.loads(cli(tmp, "run", task, "--submission", candidate, "--json"))
    assert result["summary"]["baseline"]["success_rate"] == 1
    assert result["summary"]["baseline"]["median_latency_ms"] == 320
    assert json.loads(cli(tmp, "runs", result["id"], "--json")) == [result]
    assert "Use LINT" not in str(result)
    cli(tmp, "run", task, "--endpoint", "https://example.invalid", status=1)


@pytest.mark.skipif(not os.getenv("REPLAY_TEST_ENGINE"), reason="requires pre-pulled sandbox image")
def test_real_controls_and_config_comparison(tmp_path):
    args = ["run", EXAMPLES / "tasks", "--engine", os.environ["REPLAY_TEST_ENGINE"], "--json"]
    bad = json.loads(cli(tmp_path, *args, "--submission", EXAMPLES / "unchanged.json", status=1))
    assert bad["trials"][0]["status"] == "fail"
    good = json.loads(
        cli(tmp_path, *args, "--agent", EXAMPLES / "solver.py", "--compare-rule", "test_failure")
    )
    assert good["comparison"]["unchanged"] == 1
    assert good["summary"]["baseline"]["pass"] == good["summary"]["proposed"]["pass"] == 1
    assert good["image"] and good["tasks"] == bad["tasks"]
