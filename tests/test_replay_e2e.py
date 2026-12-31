"""Synthetic archive → real parser → task → isolated solver → independent verifier."""

import asyncio
import json
import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from conftest import index_paths, write_jsonl
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from agent_replay.evals import extract_task
from agent_replay.index import Index
from agent_replay.mining import mine_index
from session_viewer.sources.codex import CodexSource
from session_viewer.sources.t3 import T3Source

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
    if "--endpoint" in args and "--allow-send" not in args:
        assert "--allow-send" in result.stderr
    return result.stdout


async def check_mcp_privacy(tmp, session_id, query, prompt):
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "agent_replay.mcp_server"],
        env={**os.environ, "AGENT_REPLAY_DB": str(tmp / "index.db")},
    )
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()
        for name, args in [
            ("search_sessions", {"query": query}),
            ("list_failures", {}),
            ("failure_stats", {}),
        ]:
            result = await client.call_tool(name, args)
            assert not result.isError
            assert session_id in str(result)
            assert prompt not in str(result)
            records = result.structuredContent.get("items", result.structuredContent.get("sessions", []))
            assert all("title" not in record for record in records)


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
    assert session["title"] == "Name the missing CLI command."
    asyncio.run(check_mcp_privacy(tmp, session["session_id"], "missing", session["title"]))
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


def test_chat_http_contract_and_provider_error(tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    # Use a real loopback socket, with no user credentials and no paid request.
    monkeypatch.setenv("AGENT_REPLAY_API_KEY", "fixture-key")
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((body, self.headers["Authorization"]))
            if len(received) == 2:
                self.send_error(429, "never persist this string")
                return
            content = {
                1: json.dumps({"output": "sample answer", "cost_usd": 999}),
                3: json.dumps({"files": {"../forbidden": "never persist"}}),
                4: "malformed JSON never persist",
                5: json.dumps({"files": {"a/nested": "never persist"}}),
            }[len(received)]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "model": "fixture-served-snapshot",
                        "usage": {"prompt_tokens": 12, "completion_tokens": 4},
                        "choices": [{"message": {"content": content}}],
                    }
                ).encode()
            )

    path = tmp_path / "case.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "id": "chat",
                "source_session_id": "private-origin",
                "prompt": "Solve this",
                "files": {"a": "hello"},
                "checks": [{"kind": "contains", "needles": ["sample"]}],
            }
        )
    )
    with HTTPServer(("127.0.0.1", 0), Handler) as http:
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            run = json.loads(
                cli(
                    tmp_path,
                    "run",
                    path,
                    "--model",
                    "fixture-alias",
                    "--allow-send",
                    "--endpoint",
                    f"http://127.0.0.1:{http.server_port}/v1/chat/completions",
                    "--rates",
                    "1",
                    "2",
                    "--repeat",
                    "5",
                    "--json",
                    status=2,
                )
            )
        finally:
            http.shutdown()
            thread.join()
    assert len(received) == 5
    payload, key = received[0]
    assert key == "Bearer fixture-key"
    assert json.loads(payload["messages"][1]["content"]) == {
        "prompt": "Solve this",
        "files": {"a": "hello"},
    }
    assert "private-origin" not in str(payload) and "sample" not in str(payload)
    assert run["adapter"] == "fixture-alias"
    assert run["trials"][0]["served_model"] == "fixture-served-snapshot"
    assert run["trials"][0]["cost_usd"] == 0.00002
    assert run["trials"][1]["detail"] == "provider returned HTTP 429"
    summary = run["summary"]["baseline"]
    assert summary["cost_samples"] == summary["latency_samples"] == summary["graded"] == 4
    assert summary["success_rate"] == 0.25 and summary["known_cost_usd"] == 0.00008
    assert summary["error"] == 1
    for trial in run["trials"][2:]:
        assert trial["status"] == "fail" and trial["input_tokens"] == 12 and trial["output_tokens"] == 4
        assert trial["served_model"] == "fixture-served-snapshot" and trial["latency_ms"] is not None
    assert json.loads(cli(tmp_path, "runs", run["id"], "--json")) == [run]
    assert "fixture-key" not in str(run) and "never persist" not in str(run)


def test_indexed_t3_signals_preserve_provenance(env, monkeypatch):
    conn, archive, tmp = env
    rel = "t3/threads/fixture.jsonl"
    prompt = "Only the local reader should see the canary-melody request."
    items = [
        ("user_message", {"text": prompt}),
        ("command_execution", {"input": "lint", "output": "Oops.", "exitCode": 2}),
        ("compaction", {}),
        ("run_interrupt_result", {}),
        ("assistant_message", {"text": "All done."}),
    ]
    write_jsonl(
        archive.path(rel),
        [
            {"rec": "thread", "thread_id": "fixture"},
            *[
                {"rec": "item", "id": f"item-{i}", "ordinal": i, "type": typ, "p": p}
                for i, (typ, p) in enumerate(items)
            ],
        ],
    )
    index_paths(conn, archive, [T3Source()], [rel])
    monkeypatch.setenv("AGENT_REPLAY_DB", str(tmp / "index.db"))
    with closing(Index.open()) as index:
        report = mine_index(index)
        assert report.by_category == {"turn_aborted": 1, "context_pressure": 1, "tool_error": 1}
        hit = report.sessions[0].hits[0]
        assert hit.evidence.startswith("[exit 2]")
        task = extract_task(index, hit.session_id, seq=hit.seq)
        assert task.prompt == prompt
        assert set(task.categories) == set(report.by_category)
        assert report.sessions[0].title == prompt
    asyncio.run(check_mcp_privacy(tmp, hit.session_id, "canary", prompt))
