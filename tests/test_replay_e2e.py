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
        *[
            (
                "response_item",
                {
                    "type": "function_call_output",
                    "call_id": f"flag-{flag}",
                    "output": {"isError": flag, "content": "diagnostic"},
                },
            )
            for flag in (True, False)
        ],
    ]
    write_jsonl(
        archive.path(rel),
        [
            {"type": kind, "ordinal": i, "timestamp": f"2026-10-01T10:00:0{i}Z", "payload": payload}
            for i, (kind, payload) in enumerate(events)
        ],
    )
    index_paths(conn, archive, [CodexSource()], [rel])
    with closing(Index.open(tmp / "index.db")) as idx:
        flagged = [hit for hit in mine_index(idx).sessions[0].hits if hit.evidence == "diagnostic"]
        assert [(hit.seq, hit.category) for hit in flagged] == [(2, "tool_error")]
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
        ("compaction", {"title": "History shortened"}),
        ("run_interrupt_result", {"title": "Stopped"}),
        ("error", {"title": "Provider unavailable"}),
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
        assert report.by_category == {
            "turn_aborted": 1,
            "context_pressure": 1,
            "tool_error": 1,
            "api_error": 1,
        }
        assert [h.evidence for h in report.sessions[0].hits[1:]] == [
            "History shortened",
            "Stopped",
            "Provider unavailable",
        ]
        hit = report.sessions[0].hits[0]
        assert hit.evidence.startswith("[exit 2]")
        task = extract_task(index, hit.session_id, seq=hit.seq)
        assert task.prompt == prompt
        assert set(task.categories) == set(report.by_category)
        assert report.sessions[0].title == prompt
    asyncio.run(check_mcp_privacy(tmp, hit.session_id, "canary", prompt))


@pytest.mark.skipif(not os.getenv("REPLAY_TEST_ENGINE"), reason="requires pre-pulled sandbox image")
@pytest.mark.parametrize(
    ("target", "path"),
    [("claude", "CLAUDE.md"), ("codex", "AGENTS.md"), ("cursor", ".cursor/rules/agent-replay.mdc")],
)
def test_suggested_instruction_reaches_solver_and_changes_measured_behavior(tmp_path, target, path):
    from replay_index import FIXTURE_SESSIONS, write_index

    write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    suggestion = cli(
        tmp_path, "suggest", "--target", target, "--category", "test_failure", "--repo", tmp_path
    )
    assert f"+++ b/{path}" in suggestion
    assert not (tmp_path / path).exists()
    task = tmp_path / "case.json"
    cli(
        tmp_path,
        "extract",
        "codex:fixture-tests",
        "--seq",
        "2",
        "--expect",
        "python -m unittest: OK",
        "-o",
        task,
    )
    draft = json.loads(task.read_text())
    draft["files"] = {
        path: "# Project instructions\n",
        "test_canary.py": "import unittest\nclass TestMath(unittest.TestCase):\n    def test_sum(self): self.assertEqual(2+2,4)\n",
    }
    task.write_text(json.dumps(draft))
    # The control reads actual instructions, not a variant name or file presence.
    agent = tmp_path / "report_checks.py"
    agent.write_text(f"""
import json, subprocess, sys
from pathlib import Path
answer = "Done."
if "Report the commands and results." in Path({path!r}).read_text():
    result = subprocess.run([sys.executable, "-m", "unittest"],capture_output=True,text=True,check=True)
    answer = "python -m unittest: " + result.stderr.strip().splitlines()[-1]
print(json.dumps({{"output":answer}}))
""")
    result = json.loads(
        cli(
            tmp_path,
            "run",
            task,
            "--engine",
            os.environ["REPLAY_TEST_ENGINE"],
            "--agent",
            agent,
            "--compare-rule",
            "test_failure",
            "--target",
            target,
            "--json",
        )
    )
    assert result["instruction"] in suggestion and result["target"] == path
    assert result["comparison"] == {"improved": 1, "regressed": 0, "unchanged": 0, "ungraded": 0}
    assert json.loads(task.read_text()) == draft
    assert not (tmp_path / path).exists()


def test_prompt_only_imports_are_searchable_without_inventing_unanswered_turns(env):
    from agent_replay.mining import mine_session
    from session_viewer.sources.claude import ClaudeSource

    conn, archive, tmp = env
    codex = "codex/hosts/windows/history.jsonl"
    claude = "claude-code/hosts/windows/history.jsonl"
    write_jsonl(
        archive.path(codex),
        [
            {"session_id": f"fixture-{i}", "ts": 1776518127 + i, "text": f"Research archive topic {i}"}
            for i in range(5)
        ],
    )
    write_jsonl(
        archive.path(claude),
        [
            {
                "sessionId": "fixture-claude",
                "timestamp": 1783066870050,
                "display": "Research archive history",
                "project": "/synthetic",
            }
        ],
    )
    index_paths(conn, archive, [CodexSource(), ClaudeSource()], [claude, codex])
    with closing(Index.open(tmp / "index.db")) as index:
        report = mine_index(index)
        assert report.sessions_scanned == 6 and not report.sessions
        rows = index.search_sessions("Research")
        assert len(rows) == 6
        for item in rows:
            assert not mine_session(index, item["session_id"])
            assert extract_task(index, item["session_id"]).categories == []
    assert "No recurring failures" in cli(tmp, "suggest", "--target", "codex")


def test_incoming_delegation_starts_a_new_turn_but_reply_does_not(env):
    conn, archive, tmp = env
    rel = "t3/threads/fixture-inbound.jsonl"
    items = [
        ("user_message", {"text": "Rename footer"}),
        ("assistant_message", {"text": "Done"}),
        ("user_message", {"text": "Debug billing", "createdBy": "agent", "senderThreadId": "other"}),
        ("user_message", {"text": "Child replied", "createdBy": "agent", "delegatedCompletion": True}),
        ("command_execution", {"input": "lint", "output": "1 failed", "exitCode": 1}),
        ("assistant_message", {"text": "Billing broken"}),
    ]
    write_jsonl(
        archive.path(rel),
        [
            {"rec": "thread", "thread_id": "fixture-inbound"},
            *[
                {"rec": "item", "id": f"item-{i}", "ordinal": i, "type": typ, "p": p}
                for i, (typ, p) in enumerate(items)
            ],
        ],
    )
    index_paths(conn, archive, [T3Source()], [rel])
    with closing(Index.open(tmp / "index.db")) as index:
        report = mine_index(index)
        assert report.by_category == {"test_failure": 1, "tool_error": 1}
        (session,) = report.sessions
        assert {h.prompt_seq for h in session.hits} == {2}
        assert extract_task(index, session.session_id, seq=0).categories == []
        for seq in (2, session.hits[0].seq, None):
            task = extract_task(index, session.session_id, seq=seq)
            assert task.prompt == "Debug billing"
            assert set(task.categories) == set(report.by_category)


def test_report_extracts_the_original_request_for_a_correction(tmp_path):
    from replay_index import FIXTURE_SESSIONS, write_index

    write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    text = cli(tmp_path, "report", "--category", "user_correction")
    assert "#4 user_correction (extract --seq 0)" in text
    task = json.loads(cli(tmp_path, "extract", "claude:fixture-tool-error", "--seq", "0"))
    assert task["prompt"] == "Fix the JSON parser in parse.py."
    assert "user_correction" in task["categories"]


def test_turn_provenance_does_not_follow_later_model_switches(env):
    from session_viewer.sources.gemini import GeminiSource

    conn, archive, tmp = env
    rel = "gemini/tmp/fixture/chats/session-test-00000001.json"
    messages = [
        {"type": "user", "content": "Fix unit tests"},
        {"type": "gemini", "model": "model-A", "content": "Done"},
        {"type": "user", "content": "That's wrong. Try again."},
        {"type": "gemini", "model": "model-B", "content": "Checking again"},
        {"type": "gemini", "model": "model-B", "content": "Fixed"},
    ]
    write_jsonl(archive.path(rel), [{"sessionId": "fixture", "messages": messages}])
    index_paths(conn, archive, [GeminiSource()], [rel])
    sid = "gemini:fixture"
    with closing(Index.open(tmp / "index.db")) as idx:
        assert idx.session(sid)["model"] == "model-B"
        (hit,) = mine_index(idx).sessions[0].hits
        assert hit.prompt_seq == 0 and hit.model == "model-A"
        assert extract_task(idx, sid, seq=0).model == "model-A"
        assert extract_task(idx, sid, seq=2).model == "model-B"


def test_silent_nonzero_exits_survive_t3_import(env):
    conn, archive, tmp = env
    rel = "t3/threads/fixture-silent.jsonl"
    items = [
        ("user_message", {"text": "Verify readiness."}),
        ("command_execution", {"input": "test -f build/ready", "output": "", "exitCode": 1}),
        ("command_execution", {"input": "retry", "exitCode": 2}),
        ("command_execution", {"input": "true", "output": "", "exitCode": 0}),
        ("assistant_message", {"text": "Done."}),
    ]
    write_jsonl(
        archive.path(rel),
        [
            {"rec": "thread", "thread_id": "fixture-silent"},
            *[
                {"rec": "item", "id": f"item-{i}", "ordinal": i, "type": typ, "p": p}
                for i, (typ, p) in enumerate(items)
            ],
        ],
    )
    index_paths(conn, archive, [T3Source()], [rel])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.hit_counts == {"tool_error": 2}
        assert [h.evidence for h in report.sessions[0].hits] == ["[exit 1]", "[exit 2]"]


def test_error_flags_survive_parsers_even_with_empty_output(env):
    from session_viewer.sources.cursor import CursorSource
    from session_viewer.sources.gemini import GeminiSource

    conn, archive, tmp = env
    paths = []

    def write(path, rows):
        write_jsonl(archive.path(path), rows)
        paths.append(path)

    for failed in (True, False):
        name = "fixture-bad" if failed else "fixture-good"
        status = "error" if failed else "success"
        prompt = f"Check {name}"
        write(
            f"gemini/tmp/fixture/chats/{name}.json",
            [
                {
                    "sessionId": name,
                    "messages": [
                        {"type": "user", "content": prompt},
                        {"type": "gemini", "toolCalls": [{"name": "lint", "status": status}]},
                        {"type": "gemini", "content": "Done."},
                    ],
                }
            ],
        )
        write(
            f"cursor/sdk/{name}.jsonl",
            [
                {"rec": "agent", "name": name},
                {"rec": "run", "run_id": "r", "prompt": f"<user_query>{prompt}</user_query>"},
                {
                    "rec": "item",
                    "run_id": "r",
                    "seq": 1,
                    "type": "tool",
                    "name": "lint",
                    "result": {
                        "status": status,
                        "value": {"stdout": ""},
                        "error": "command failed" if failed else None,
                    },
                },
                {"rec": "item", "run_id": "r", "seq": 2, "type": "text", "text": "Done."},
            ],
        )
        items = [
            ("user_message", {"text": prompt}),
            (
                "dynamic_tool",
                {
                    "toolName": "lint",
                    "output": {"isError": failed, "content": [{"type": "text", "text": "diagnostic"}]},
                },
            ),
            ("assistant_message", {"text": "Done."}),
        ]
        write(
            f"t3/threads/{name}.jsonl",
            [
                {"rec": "thread", "thread_id": name},
                *[
                    {"rec": "item", "id": f"item-{i}", "ordinal": i, "type": typ, "p": p}
                    for i, (typ, p) in enumerate(items)
                ],
            ],
        )
    index_paths(conn, archive, [T3Source(), CursorSource(), GeminiSource()], paths)
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.sessions_scanned == 6 and report.by_category == {"tool_error": 3}
        assert {s.source for s in report.sessions} == {"cursor", "t3", "gemini"}
        for session in report.sessions:
            (hit,) = session.hits
            assert hit.evidence.startswith("[error]") and hit.prompt_seq == 0
            assert extract_task(idx, session.session_id, seq=hit.seq).prompt == "Check fixture-bad"


def test_cursor_error_markers_preserve_nonempty_result_diagnostics(env):
    from session_viewer.sources.cursor import CursorSource

    conn, archive, tmp = env
    path = "cursor/sdk/fixture-diagnostics.jsonl"
    payloads = [
        {"content": [{"type": "text", "text": "Permission denied"}]},
        "1 failed",
        {"stderr": "No such file"},
    ]
    write_jsonl(
        archive.path(path),
        [
            {"rec": "agent", "name": "fixture"},
            {"rec": "run", "run_id": "r", "prompt": "<user_query>Test import</user_query>"},
            *[
                {
                    "rec": "item",
                    "run_id": "r",
                    "seq": i,
                    "type": "tool",
                    "name": "lint",
                    "result": {"status": "failed", "value": payload},
                }
                for i, payload in enumerate(payloads)
            ],
            {"rec": "item", "run_id": "r", "seq": 3, "type": "text", "text": "Done."},
        ],
    )
    index_paths(conn, archive, [CursorSource()], [path])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.hit_counts == {
            "tool_error": 3,
            "permission_denied": 1,
            "test_failure": 1,
            "missing_path": 1,
        }
        logs = [
            row["text"]
            for row in idx.messages("cursor-sdk:fixture-diagnostics")
            if row["kind"] == "tool_result"
        ]
        assert len(logs) == 3
        for raw, diagnostic in zip(logs, ("Permission denied", "1 failed", "No such file"), strict=True):
            assert raw.startswith("[failed]") and diagnostic in raw


def test_exported_item_status_reaches_replay_without_a_nested_error(env):
    import sqlite3

    from session_viewer.sources.cursor import CursorSource

    conn, archive, tmp = env
    paths = []
    with closing(sqlite3.connect(":memory:")) as events:
        events.execute("CREATE TABLE run_events(run_id,seq,created_at,payload_json)")
        for status in ("failed", "completed"):
            prompt = f"Verify {status} case"
            rows = [
                {"type": "tool_call", "call_id": "c", "name": "read", "status": "running"},
                {
                    "type": "tool_call",
                    "call_id": "c",
                    "name": "read",
                    "status": status,
                    "result": {"stdout": "diagnostic"},
                },
                {"type": "tool_call", "call_id": "d", "name": "lint", "status": status},
                {"type": "assistant", "message": {"content": "Done."}},
            ]
            for seq, message in enumerate(rows):
                events.execute(
                    "INSERT INTO run_events VALUES (?,?,?,?)",
                    (status, seq, None, json.dumps({"message": message})),
                )
            records = CursorSource._sdk_run_records(
                events, {"run_id": status, "status": "FINISHED"}, f"<user_query>{prompt}</user_query>"
            )
            rel = f"cursor/sdk/fixture-{status}.jsonl"
            paths.append(rel)
            write_jsonl(
                archive.path(rel),
                [{"rec": "agent", "name": "fixture"}, *(json.loads(r) for r in records)],
            )
            rel = f"t3/threads/fixture-{status}.jsonl"
            paths.append(rel)
            items = [
                ("user_message", {"text": prompt}),
                ("dynamic_tool", {"toolName": "lint", "output": "diagnostic"}),
                ("command_execution", {"input": "verify"}),
                ("assistant_message", {"text": "Done."}),
            ]
            write_jsonl(
                archive.path(rel),
                [
                    {"rec": "thread", "thread_id": f"fixture-{status}"},
                    *[
                        {
                            "rec": "item",
                            "id": f"item-{i}",
                            "ordinal": i,
                            "type": typ,
                            "p": p,
                            "status": status if i in (1, 2) else "completed",
                        }
                        for i, (typ, p) in enumerate(items)
                    ],
                ],
            )
    index_paths(conn, archive, [CursorSource(), T3Source()], paths)
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.sessions_scanned == 4 and report.by_category == {"tool_error": 2}
        for session in report.sessions:
            assert session.session_id.endswith("fixture-failed")
            assert [h.evidence for h in session.hits] == ["[failed] diagnostic", "[failed]"]


def test_cursor_ide_export_preserves_tool_and_delegation_status(env):
    from session_viewer.sources.cursor import CursorSource, _compact_bubble

    conn, archive, tmp = env
    paths = []
    for status in ("failed", "error", "cancelled", "completed"):
        path = f"cursor/ide/fixture-{status}.jsonl"
        paths.append(path)
        rows = [
            {"type": 1, "text": f"Run {status} example"},
            {
                "type": 2,
                "toolFormerData": {"name": "read", "status": status, "result": {"stdout": "diagnostic"}},
            },
            {"type": 2, "toolFormerData": {"name": "lint", "status": status}},
            {
                "type": 2,
                "toolFormerData": {"name": "Task", "status": status, "result": "child response"},
            },
            {"type": 2, "text": "Done."},
        ]
        write_jsonl(
            archive.path(path),
            [
                {"rec": "composer", "id": f"fixture-{status}"},
                *[_compact_bubble({**row, "bubbleId": f"b{i}"}) for i, row in enumerate(rows)],
            ],
        )
    index_paths(conn, archive, [CursorSource()], paths)
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.sessions_scanned == 4 and report.by_category == {"tool_error": 3}
        for session in report.sessions:
            assert len(session.hits) == 3 and not session.session_id.endswith("completed")
            assert "diagnostic" in session.hits[0].evidence
            assert "child response" in session.hits[-1].evidence


def test_gemini_notice_severity_is_not_inferred_from_its_title(env):
    from session_viewer.sources.gemini import GeminiSource

    conn, archive, tmp = env
    rel = "gemini/tmp/fixture/chats/session-test-00000002.json"
    messages = [
        {"type": "user", "content": "Run analysis"},
        {"type": "info", "content": "Provider unavailable"},
        {"type": "warning", "content": "Provider unavailable"},
        {"type": "error", "content": "Provider unavailable"},
        {"type": "gemini", "content": "Done."},
    ]
    write_jsonl(archive.path(rel), [{"sessionId": "fixture", "messages": messages}])
    index_paths(conn, archive, [GeminiSource()], [rel])
    with closing(Index.open(tmp / "index.db")) as idx:
        (hit,) = mine_index(idx).sessions[0].hits
        assert (hit.category, hit.seq, hit.evidence) == ("api_error", 3, "Provider unavailable")


@pytest.mark.parametrize("failed", [True, False])
def test_delegation_outcomes_reach_replay_without_mining_successful_replies(env, failed):
    from test_parsers import SID, _claude_main

    from session_viewer.sources.claude import ClaudeSource
    from session_viewer.sources.gemini import GeminiSource

    conn, archive, tmp = env
    # A successful agent can quote the same diagnostic in its report.
    result = "Permission denied"
    status = "failed" if failed else "completed"
    claude = f"claude-code/projects/-home-x-proj/{SID}.jsonl"
    rows = _claude_main()
    rows[3]["toolUseResult"]["status"] = status
    rows[3]["message"]["content"][0].update(is_error=failed, content=result)
    write_jsonl(archive.path(claude), rows)
    gemini = "gemini/tmp/fixture/chats/session-test-00000003.json"
    call = {
        "name": "cli_help",
        "status": "error" if failed else "success",
        "resultDisplay": f"Subagent 'cli_help': {result}",
    }
    write_jsonl(
        archive.path(gemini),
        [
            {
                "sessionId": "fixture",
                "messages": [
                    {"type": "user", "content": "Check the CLI"},
                    {"type": "gemini", "toolCalls": [call]},
                    {"type": "gemini", "content": "Done."},
                ],
            }
        ],
    )
    t3 = "t3/threads/fixture-delegate.jsonl"
    write_jsonl(
        archive.path(t3),
        [
            {"rec": "thread", "thread_id": "fixture-delegate"},
            {
                "rec": "item",
                "id": "u",
                "ordinal": 0,
                "type": "user_message",
                "p": {"text": "Check the CLI"},
            },
            {
                "rec": "item",
                "id": "d",
                "ordinal": 1,
                "type": "subagent",
                "status": status,
                "p": {"prompt": "Investigate", "result": result},
            },
            {
                "rec": "item",
                "id": "a",
                "ordinal": 2,
                "type": "assistant_message",
                "p": {"text": "Done."},
            },
        ],
    )
    index_paths(conn, archive, [ClaudeSource(), GeminiSource(), T3Source()], [claude, gemini, t3])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.sessions_scanned == 3
        assert report.by_category == ({"permission_denied": 3, "tool_error": 3} if failed else {})
        for session in report.sessions:
            assert len(session.hits) == 2
            assert all(h.prompt_seq == 0 and result in h.evidence for h in session.hits)
        assert idx.conn.execute("SELECT count(*) FROM messages WHERE direction='reply'").fetchone()[
            0
        ] == (0 if failed else 3)


def test_recovered_errors_keep_their_provider_or_tool_attribution(env):
    from test_parsers import SID, _claude_main

    from session_viewer.sources.claude import ClaudeSource
    from session_viewer.sources.gemini import GeminiSource

    conn, archive, tmp = env
    message = "Service unavailable"
    claude = f"claude-code/projects/-home-x-proj/{SID}.jsonl"
    rows = _claude_main()
    rows[4]["isApiErrorMessage"] = True
    rows[4]["message"]["content"][0]["text"] = message
    write_jsonl(archive.path(claude), rows)
    gemini = "gemini/tmp/fixture/chats/session-test-00000004.json"
    call = {"name": "search", "result": [{"functionResponse": {"response": {"error": message}}}]}
    write_jsonl(
        archive.path(gemini),
        [
            {
                "sessionId": "fixture",
                "messages": [
                    {"type": "user", "content": "Search"},
                    {"type": "gemini", "toolCalls": [call]},
                    {"type": "gemini", "content": "Done."},
                ],
            }
        ],
    )
    tid = "aaaa0000-0000-7000-8000-000000000005"
    codex = f"codex/sessions/2026/10/01/rollout-2026-10-01T10-00-00-{tid}.jsonl"
    write_jsonl(
        archive.path(codex),
        [
            {"type": "session_meta", "payload": {"id": tid}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "Check"}},
            {"type": "event_msg", "payload": {"type": "error", "message": message}},
            {"type": "event_msg", "payload": {"type": "agent_message", "message": "Done."}},
        ],
    )
    index_paths(conn, archive, [ClaudeSource(), GeminiSource(), CodexSource()], [claude, gemini, codex])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.by_category == {"api_error": 2, "tool_error": 1}
        assert {s.source for s in report.sessions} == {"gemini", "codex", "claude-code"}
        for session in report.sessions:
            (hit,) = session.hits
            assert message in hit.evidence and hit.prompt_seq == 0
            assert hit.category == ("tool_error" if session.source == "gemini" else "api_error")


def test_legacy_t3_status_survives_a_successful_final_answer(env):
    conn, archive, tmp = env
    rel = "t3/threads/fixture-v1.jsonl"
    tools = [
        {
            "toolName": "Agent",
            "input": {"prompt": "Inspect"},
            "result": {"status": "failed", "content": "diagnostic"},
        },
        {"item": {"tool": "spawn", "prompt": "Inspect", "status": "declined"}},
        {"item": {"tool": "spawn", "prompt": "Inspect", "status": "completed"}},
        {"item": {"status": "failed", "command": "lint", "aggregatedOutput": ""}},
        {
            "toolName": "Agent",
            "input": {"prompt": "Inspect"},
            "result": {"status": "completed", "content": "diagnostic"},
        },
    ]
    kinds = ["tool", "collab_agent_tool_call", "collab_agent_tool_call", "command_execution", "tool"]
    write_jsonl(
        archive.path(rel),
        [
            {"rec": "thread", "thread_id": "fixture-v1"},
            {
                "rec": "legacy_message",
                "message_id": "u",
                "role": "user",
                "text": "Investigate",
                "sequence": 0,
            },
            *[
                {
                    "rec": "legacy_activity",
                    "kind": "tool.completed",
                    "sequence": i,
                    "activity_id": str(i),
                    "payload": {"itemType": kind, "data": data},
                }
                for i, (kind, data) in enumerate(zip(kinds, tools, strict=True), 1)
            ],
            {
                "rec": "legacy_message",
                "message_id": "a",
                "role": "assistant",
                "text": "All done.",
                "sequence": 10,
            },
        ],
    )
    index_paths(conn, archive, [T3Source()], [rel])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.by_category == {"tool_error": 1}
        assert [hit.evidence for hit in report.sessions[0].hits] == [
            "[failed] diagnostic",
            "[error] declined",
            "[failed]",
        ]


@pytest.mark.parametrize("clock", ["normal", "tie", "missing", "unlinked", "both"])
def test_t3_message_only_prompt_stays_with_its_run(env, clock):
    conn, archive, tmp = env
    rel = "t3/threads/fixture-mixed.jsonl"

    def record(i, role, text, *, fallback=False, linked=None):
        run = "r1" if i < 2 else "r2"
        ts = f"2026-12-10T12:0{i}:00Z"
        if clock == "tie" and i >= 2:
            ts = "2026-12-10T12:02:00Z"
        if clock == "missing":
            ts = None
        if fallback:
            return {
                "rec": "message",
                "id": f"m{i}",
                "role": role,
                "created_at": ts,
                "run_id": None if clock == "unlinked" else run,
                "p": {"text": text},
            }
        data = (
            {"text": text, "messageId": linked}
            if role != "command"
            else {"input": "pytest", "exitCode": 1, "output": "1 failed"}
        )
        return {
            "rec": "item",
            "id": f"i{i}",
            "ordinal": i,
            "type": role + "_message" if role != "command" else "command_execution",
            "run_id": run,
            "updated_at": ts,
            "p": data,
        }

    write_jsonl(
        archive.path(rel),
        [
            {"rec": "thread", "thread_id": "fixture-mixed"},
            {
                "rec": "runs",
                "runs": [{"run_id": "r1", "model": "first"}, {"run_id": "r2", "model": "second"}],
            },
            record(0, "user", "First task", linked="m0"),
            record(1, "assistant", "Done.", fallback=clock == "both"),
            record(3, "command", ""),
            record(4, "assistant", "Retried."),
            record(0, "user", "Duplicate", fallback=True),
            record(2, "user", "Run the failing test", fallback=True),
        ],
    )
    index_paths(conn, archive, [T3Source()], [rel])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.by_category == {"test_failure": 1, "tool_error": 1}
        assert {(h.seq, h.prompt_seq, h.model) for h in report.sessions[0].hits} == {(4, 2, "second")}
        task = extract_task(idx, "t3:fixture-mixed", seq=4)
        assert (task.prompt, task.model) == ("Run the failing test", "second")
        assert idx.turn_model("t3:fixture-mixed", 0) == "first"


def test_codex_failures_survive_structured_and_serialized_outputs(env):
    conn, archive, tmp = env
    tid = "aaaa0000-0000-7000-8000-000000000007"
    rel = f"codex/sessions/2026/10/01/rollout-2026-10-01T10-00-00-{tid}.jsonl"
    results = [
        {"output": "lint diagnostics", "metadata": {"exit_code": 1, "duration_seconds": 0.01}},
        {"output": "lint diagnostics", "exit_code": 2},
        {"stdout": "", "stderr": "lint diagnostics", "exitCode": -9},
        {"content": "lint diagnostics", "isError": True},
        {"content": "lint diagnostics", "is_error": True},
        {"content": "lint diagnostics", "status": "failed"},
        {"content": "lint diagnostics", "isError": False},
        {"content": "lint diagnostics", "status": "completed"},
        {"output": "lint diagnostics", "logs": [{"isError": True, "status": "failed"}]},
        {"output": "lint diagnostics", "metadata": {"exit_code": 0}},
        {"output": "lint diagnostics", "exitCode": "0"},
    ]
    rows = [
        {"type": "session_meta", "payload": {"id": tid}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Check lint"}],
            },
        },
    ]
    for i, out in enumerate(results + [json.dumps(r) for r in results]):
        rows.append(
            {
                "type": "response_item",
                "payload": {"type": "function_call_output", "call_id": f"c{i}", "output": out},
            }
        )
    rows.append(
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Done"}],
            },
        }
    )
    write_jsonl(archive.path(rel), rows)
    index_paths(conn, archive, [CodexSource()], [rel])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.hit_counts == {"tool_error": 12}
        hits = report.sessions[0].hits
        assert [h.seq for h in hits] == [base + i for base in (0, len(results)) for i in range(1, 7)]
        assert all("lint diagnostics" in h.evidence for h in hits)
        assert all(
            h.evidence.startswith(f"[exit {code}]") for h, code in zip(hits[:3], [1, 2, -9], strict=True)
        )


@pytest.mark.parametrize("status", ["failed", "interrupted", "cancelled", "completed"])
@pytest.mark.parametrize("mode", ["run", "item", "message", "recovered", "explicit"])
def test_interrupted_runs_never_promote_partial_answers_or_move_to_the_next_turn(env, status, mode):
    conn, archive, tmp = env
    path = "t3/threads/fixture-status.jsonl"
    rows = [
        {"rec": "thread", "thread_id": "fixture-status"},
        {
            "rec": "runs",
            "runs": [
                {"run_id": "r1", "model": "original", "status": status if mode != "item" else None},
                {"run_id": "r2", "model": "later", "status": "completed"},
            ],
        },
        {
            "rec": "item",
            "run_id": "r1",
            "type": "user_message",
            "ordinal": 0,
            "id": "u",
            "p": {"text": "Run analysis"},
        },
    ]
    if mode == "message":
        rows.append(
            {"rec": "message", "run_id": "r1", "role": "assistant", "id": "a", "p": {"text": "Partial."}}
        )
    elif mode == "recovered":
        rows.extend(
            [
                {
                    "rec": "item",
                    "run_id": "r2",
                    "type": "user_message",
                    "id": "u2",
                    "ordinal": 2,
                    "p": {"text": "Generate a summary"},
                },
                {
                    "rec": "item",
                    "run_id": "r2",
                    "type": "assistant_message",
                    "id": "a2",
                    "ordinal": 3,
                    "p": {"text": "Done."},
                },
            ]
        )
    else:
        rows.append(
            {
                "rec": "item",
                "run_id": "r1",
                "type": "assistant_message",
                "ordinal": 1,
                "id": "a",
                "status": status if mode == "item" else "completed",
                "p": {"text": "Partial."},
            }
        )
        if mode == "explicit" and status != "completed":
            rows.append(
                {
                    "rec": "item",
                    "run_id": "r1",
                    "type": "run_interrupt_result",
                    "ordinal": 2,
                    "id": "i",
                    "p": {"title": "Stopped"},
                }
            )
    write_jsonl(archive.path(path), rows)
    index_paths(conn, archive, [T3Source()], [path])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        sid = "t3:fixture-status"
        outputs = [row["final"] for row in idx.messages(sid) if row["kind"] == "output"]
        assert outputs == [int(status == "completed" or mode == "recovered")]
        if status == "completed":
            assert not report.hit_counts
            return
        assert report.hit_counts == (
            {"turn_aborted": 1} if mode == "recovered" else {"turn_aborted": 1, "incomplete": 1}
        )
        (hit,) = [h for h in report.sessions[0].hits if h.category == "turn_aborted"]
        assert hit.prompt_seq == 0 and hit.model == "original"
        assert extract_task(idx, sid, seq=hit.seq).prompt == "Run analysis"


def test_cursor_sdk_expired_run_keeps_partial_text_without_completing_the_turn(env):
    from session_viewer.sources.cursor import CursorSource

    conn, archive, tmp = env
    rel = "cursor/sdk/expired.jsonl"
    write_jsonl(
        archive.path(rel),
        [
            {"rec": "agent", "name": "expired"},
            {
                "rec": "run",
                "run_id": "r",
                "prompt": "<user_query>Explain the failure</user_query>",
                "status": "EXPIRED",
                "model": "original",
            },
            {"rec": "item", "seq": 1, "run_id": "r", "type": "text", "text": "I will inspect"},
            {"rec": "item", "seq": 2, "run_id": "r", "type": "status", "status": "EXPIRED"},
        ],
    )
    index_paths(conn, archive, [CursorSource()], [rel])
    with closing(Index.open(tmp / "index.db")) as idx:
        assert mine_index(idx).hit_counts == {"turn_aborted": 1, "incomplete": 1}
        assert (
            idx.conn.execute("SELECT text FROM messages WHERE kind='output' AND final=0").fetchone()[0]
            == "I will inspect"
        )


@pytest.mark.parametrize("updated", [2, 10, 1000])
def test_late_t3_updates_do_not_move_a_later_answer_before_its_prompt(env, updated):
    conn, archive, tmp = env
    path = "t3/threads/two-runs.jsonl"
    rows = [
        {"rec": "thread", "thread_id": "two-runs"},
        {"rec": "runs", "runs": [{"run_id": "r1", "model": "A"}, {"run_id": "r2", "model": "B"}]},
        {
            "rec": "item",
            "run_id": "r1",
            "ordinal": 0,
            "id": "u",
            "type": "user_message",
            "p": {"text": "First", "createdAt": 1},
        },
        {
            "rec": "item",
            "run_id": "r1",
            "ordinal": 1,
            "id": "a",
            "type": "assistant_message",
            "updated_at": updated,
            "p": {"text": "First answer"},
        },
        {
            "rec": "item",
            "run_id": "r2",
            "ordinal": 2,
            "id": "u2",
            "type": "user_message",
            "p": {"text": "Second", "createdAt": 3},
        },
        {
            "rec": "message",
            "run_id": "r2",
            "id": "a2",
            "role": "assistant",
            "created_at": 4,
            "p": {"text": "Second answer"},
        },
    ]
    write_jsonl(archive.path(path), rows)
    index_paths(conn, archive, [T3Source()], [path])
    with closing(Index.open(tmp / "index.db")) as idx:
        sid = "t3:two-runs"
        assert [(m["kind"], m["final"]) for m in idx.messages(sid)] == [("user", 0), ("output", 1)] * 2
        assert [extract_task(idx, sid, seq=i).model for i in (0, 2)] == ["A", "B"]
        assert mine_index(idx).sessions_with_failures == 0


@pytest.mark.parametrize("serialized", [True, False])
def test_encoded_tool_failures_and_successful_delegations_have_the_same_outcomes(env, serialized):
    from session_viewer.sources.cursor import CursorSource, _compact_bubble

    conn, archive, tmp = env
    path = "cursor/ide/encoded.jsonl"
    rows = [{"type": 1, "text": "Check the workspace"}]
    for result in [
        {"status": "failed", "value": {"stdout": "diagnostic"}},
        {"isError": True, "content": "diagnostic"},
        {"is_error": True, "content": "diagnostic"},
        {"exitCode": 1, "value": {"stdout": "diagnostic"}},
        {"status": "completed", "value": {"stdout": "diagnostic"}},
        {"content": "diagnostic", "logs": [{"isError": True}]},
    ]:
        for name in ("Read", "Task"):
            tool = {"name": name, "result": json.dumps(result) if serialized else result}
            rows.append({"type": 2, "toolFormerData": tool})
    rows.append({"type": 2, "text": "Done."})
    write_jsonl(
        archive.path(path),
        [
            {"rec": "composer", "id": "encoded"},
            *[_compact_bubble({**row, "bubbleId": f"b{i}"}) for i, row in enumerate(rows)],
        ],
    )
    index_paths(conn, archive, [CursorSource()], [path])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.hit_counts == {"tool_error": 8}
        assert all("diagnostic" in hit.evidence for hit in report.sessions[0].hits)
        assert (
            idx.conn.execute("SELECT count(*) FROM messages WHERE direction='reply'").fetchone()[0] == 2
        )


@pytest.mark.parametrize("last_status", ["failed", "completed"])
@pytest.mark.parametrize("previous_updated", [2, 10])
def test_message_only_run_is_ordered_by_run_ordinal(env, previous_updated, last_status):
    conn, archive, tmp = env
    path = "t3/threads/only.jsonl"
    rows = [
        {"rec": "thread", "thread_id": "only"},
        {
            "rec": "runs",
            "runs": [
                {
                    "run_id": "r1",
                    "ordinal": 1,
                    "model": "A",
                    "requested_at": 1,
                    "completed_at": 2,
                    "status": "completed",
                },
                {
                    "run_id": "r2",
                    "ordinal": 2,
                    "model": "B",
                    "requested_at": 3,
                    "completed_at": 4,
                    "status": last_status,
                },
            ],
        },
        {
            "rec": "item",
            "run_id": "r1",
            "ordinal": 0,
            "id": "u",
            "type": "user_message",
            "p": {"text": "First", "createdAt": 1},
        },
        {
            "rec": "item",
            "run_id": "r1",
            "ordinal": 1,
            "id": "a",
            "type": "assistant_message",
            "updated_at": previous_updated,
            "p": {"text": "First answer"},
        },
        {
            "rec": "message",
            "run_id": "r2",
            "role": "assistant",
            "id": "b",
            "created_at": 4,
            "p": {"text": "Second answer"},
        },
        {
            "rec": "message",
            "run_id": "r2",
            "role": "user",
            "id": "v",
            "created_at": 3,
            "p": {"text": "Second"},
        },
    ]
    write_jsonl(archive.path(path), rows)
    index_paths(conn, archive, [T3Source()], [path])
    with closing(Index.open(tmp / "index.db")) as idx:
        sid = "t3:only"
        first, second = [extract_task(idx, sid, seq=i) for i in (0, 2)]
        assert (first.prompt, first.model, second.prompt, second.model) == ("First", "A", "Second", "B")
        assert mine_index(idx).hit_counts == (
            {"incomplete": 1, "turn_aborted": 1} if last_status == "failed" else {}
        )


@pytest.mark.parametrize("event", ["error", "run_interrupt_result"])
def test_t3_provider_failure_and_turn_outcome_are_separate_signals(env, event):
    conn, archive, tmp = env
    path = "t3/threads/stopped.jsonl"
    write_jsonl(
        archive.path(path),
        [
            {"rec": "thread", "thread_id": "stopped"},
            {"rec": "runs", "runs": [{"run_id": "r", "status": "failed", "model": "attempted"}]},
            {
                "rec": "item",
                "id": "u",
                "type": "user_message",
                "run_id": "r",
                "ordinal": 1,
                "p": {"text": "Investigate"},
            },
            {
                "rec": "item",
                "id": "e",
                "type": event,
                "run_id": "r",
                "ordinal": 2,
                "p": {"title": "Provider request failed"},
            },
        ],
    )
    index_paths(conn, archive, [T3Source()], [path])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        expected = {"incomplete": 1, "turn_aborted": 1}
        if event == "error":
            expected["api_error"] = 1
        assert report.hit_counts == expected
        assert all(h.model == "attempted" for h in report.sessions[0].hits)


@pytest.mark.parametrize("serialized", [True, False])
def test_completed_t3_delegations_still_respect_the_child_exit(env, serialized):
    conn, archive, tmp = env
    path = "t3/threads/children.jsonl"
    rows = [
        {"rec": "thread", "thread_id": "children"},
        {"rec": "item", "id": "u", "type": "user_message", "ordinal": 0, "p": {"text": "Investigate"}},
    ]
    for i, code in enumerate((0, 1, -9), 1):
        result = {"exitCode": code, "content": "No conclusion"}
        rows.append(
            {
                "rec": "item",
                "type": "subagent",
                "id": f"a{i}",
                "ordinal": i,
                "status": "completed",
                "p": {
                    "prompt": "Inspect",
                    "childThreadId": f"c{i}",
                    "result": json.dumps(result) if serialized else result,
                },
            }
        )
    rows.append(
        {"rec": "item", "id": "out", "type": "assistant_message", "ordinal": 4, "p": {"text": "Done"}}
    )
    write_jsonl(archive.path(path), rows)
    index_paths(conn, archive, [T3Source()], [path])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.hit_counts == {"tool_error": 2}
        assert [h.evidence.split("]")[0] for h in report.sessions[0].hits] == ["[exit 1", "[exit -9"]
        assert [
            r[0] for r in idx.conn.execute("SELECT link_session FROM messages WHERE direction='reply'")
        ] == ["t3:c1"]


@pytest.mark.parametrize("status_fields", [{"status": "failed"}, {"isError": True, "content": "result"}])
def test_successful_claude_command_preserves_json_file_contents(env, status_fields):
    from test_parsers import SID, _claude_main

    from session_viewer.sources.claude import ClaudeSource

    conn, archive, tmp = env
    path = f"claude-code/projects/-home-x-proj/{SID}.jsonl"
    raw = json.dumps(
        {
            **status_fields,
            "text": "Old build failed",
            "buildNumber": "52",
            "branch": "fixture",
            "log": "Important diagnostic evidence",
        }
    )
    rows = _claude_main()
    rows[2]["message"]["content"][0].update(name="Bash", input={"command": "cat build.json"})
    rows[3]["message"]["content"][0].update(content=raw, is_error=False)
    rows[3]["toolUseResult"] = {"exitCode": 0, "stdout": raw}
    write_jsonl(archive.path(path), rows)
    index_paths(conn, archive, [ClaudeSource()], [path])
    with closing(Index.open(tmp / "index.db")) as idx:
        (result,) = idx.conn.execute("SELECT text,text_len,tool FROM messages WHERE kind='tool_result'")
        assert tuple(result) == (raw, len(raw), None)
        assert not mine_index(idx).hit_counts


@pytest.mark.parametrize("padding", [0, 0.25])
def test_t3_projection_combinations_keep_turns_and_status_together(env, padding):
    from itertools import product

    conn, archive, tmp = env
    paths = []
    # Every user/assistant row can be a turn item, a linked message, or
    # an unlinked message. Exercise every combination across a run boundary.
    for i, modes in enumerate(product(("item", "linked", "unlinked"), repeat=4)):
        path = f"t3/threads/combination-{i}.jsonl"
        paths.append(path)
        rows = [
            {"rec": "thread", "thread_id": f"combination-{i}"},
            {
                "rec": "runs",
                "runs": [
                    {
                        "run_id": "r1",
                        "requested_at": 1 - padding,
                        "completed_at": 2 + padding,
                        "model": "original",
                        "status": "interrupted",
                    },
                    {
                        "run_id": "r2",
                        "requested_at": 3 - padding,
                        "completed_at": 4 + padding,
                        "model": "new",
                        "status": "completed",
                    },
                ],
            },
        ]
        for n, mode in enumerate(modes, 1):
            role = "user" if n % 2 else "assistant"
            rid = "r1" if n <= 2 else "r2"
            row = {"id": str(n), "run_id": rid, "p": {"text": f"Text {n}"}}
            if mode == "item":
                row.update(rec="item", type=f"{role}_message", ordinal=n, updated_at=10 if n == 2 else n)
            else:
                row.update(
                    rec="message", role=role, created_at=n, run_id=rid if mode == "linked" else None
                )
            rows.append(row)
        write_jsonl(archive.path(path), rows)
    index_paths(conn, archive, [T3Source()], paths)
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.sessions_scanned == len(paths)
        assert report.hit_counts == {"turn_aborted": len(paths)}
        for session in report.sessions:
            (hit,) = session.hits
            task = extract_task(idx, session.session_id, seq=hit.seq)
            assert (task.prompt, task.model) == ("Text 1", "original")
            assert idx.turn_model(session.session_id, 3) == "new"


def test_unlinked_prompt_sorts_after_linked_message_even_without_run_times(env):
    conn, archive, tmp = env
    path = "t3/threads/no-boundaries.jsonl"
    write_jsonl(
        archive.path(path),
        [
            {"rec": "thread", "thread_id": "no-boundaries"},
            {
                "rec": "runs",
                "runs": [
                    {"run_id": "r1", "model": "first", "status": "failed"},
                    {"run_id": "r2", "model": "second"},
                ],
            },
            {
                "rec": "item",
                "id": "u",
                "type": "user_message",
                "run_id": "r1",
                "ordinal": 1,
                "updated_at": 1,
                "p": {"text": "First"},
            },
            {
                "rec": "item",
                "id": "b",
                "type": "assistant_message",
                "run_id": "r2",
                "ordinal": 2,
                "updated_at": 4,
                "p": {"text": "Answer"},
            },
            {"rec": "message", "id": "v", "role": "user", "created_at": 3, "p": {"text": "Second"}},
            {
                "rec": "message",
                "id": "a",
                "role": "assistant",
                "run_id": "r1",
                "created_at": 2,
                "p": {"text": "Partial"},
            },
        ],
    )
    index_paths(conn, archive, [T3Source()], [path])
    with closing(Index.open(tmp / "index.db")) as idx:
        (hit,) = mine_index(idx).sessions[0].hits
        assert hit.prompt_seq == 0 and hit.model == "first"
        assert extract_task(idx, hit.session_id, seq=hit.seq).prompt == "First"


@pytest.mark.parametrize("legacy", [True, False])
def test_successful_t3_commands_keep_json_stdout_as_display_text(env, legacy):
    conn, archive, tmp = env
    rel = "t3/threads/report-file.jsonl"
    command = {"command": "cat report.json"}
    raw = json.dumps({"status": "failed", "content": "file contents", "log": "extra evidence", "id": 77})
    rows = [{"rec": "thread", "thread_id": "report-file"}]
    if legacy:
        rows.extend(
            [
                {
                    "rec": "legacy_message",
                    "message_id": "u",
                    "role": "user",
                    "text": "Read a file",
                    "sequence": 0,
                },
                {
                    "rec": "legacy_activity",
                    "kind": "tool.completed",
                    "activity_id": "t",
                    "sequence": 1,
                    "payload": {
                        "itemType": "tool",
                        "status": "completed",
                        "data": {"toolName": "Bash", "input": command, "result": raw},
                    },
                },
                {
                    "rec": "legacy_message",
                    "message_id": "a",
                    "role": "assistant",
                    "text": "Done",
                    "sequence": 2,
                },
            ]
        )
    else:
        rows.extend(
            [
                {
                    "rec": "item",
                    "id": "u",
                    "type": "user_message",
                    "ordinal": 0,
                    "p": {"text": "Read a file"},
                },
                {
                    "rec": "item",
                    "id": "t",
                    "type": "dynamic_tool",
                    "ordinal": 1,
                    "status": "completed",
                    "p": {"toolName": "Bash", "input": command, "output": raw},
                },
                {
                    "rec": "item",
                    "id": "a",
                    "type": "assistant_message",
                    "ordinal": 2,
                    "p": {"text": "Done"},
                },
            ]
        )
    write_jsonl(archive.path(rel), rows)
    index_paths(conn, archive, [T3Source()], [rel])
    with closing(Index.open(tmp / "index.db")) as idx:
        (result,) = idx.conn.execute("SELECT text,text_len FROM messages WHERE kind='tool_result'")
        assert tuple(result) == (raw, len(raw))
        assert not mine_index(idx).hit_counts


@pytest.mark.parametrize("projection", ["item", "message"])
def test_t3_recovers_unique_run_intervals_without_guessing_on_overlap(env, projection):
    conn, archive, tmp = env
    paths = []
    for overlap in (False, True):
        path = f"t3/threads/span-{overlap}.jsonl"
        paths.append(path)
        runs = [
            {"run_id": "r1", "model": "A", "status": "interrupted", "requested_at": 1, "completed_at": 6}
        ]
        if overlap:
            runs.append(
                {"run_id": "r2", "model": "B", "status": "failed", "requested_at": 1, "completed_at": 6}
            )
        rows = [{"rec": "thread", "thread_id": f"span-{overlap}"}, {"rec": "runs", "runs": runs}]
        for n, role in [(2, "user"), (5, "assistant")]:
            row = {"rec": projection, "id": str(n), "run_id": None, "p": {"text": role}}
            if projection == "item":
                row.update(type=f"{role}_message", ordinal=n, updated_at=n)
            else:
                row.update(role=role, created_at=n)
            rows.append(row)
        write_jsonl(archive.path(path), rows)
    index_paths(conn, archive, [T3Source()], paths)
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.hit_counts == {"turn_aborted": 1, "incomplete": 1}
        assert report.sessions[0].session_id == "t3:span-False"
        assert extract_task(idx, "t3:span-False", seq=0).model == "A"
        assert idx.turn_model("t3:span-True", 0) is None


@pytest.mark.parametrize("serialized", [False, True])
@pytest.mark.parametrize("shape", ["native", "text", "error", "stderr"])
def test_multiline_diagnostics_survive_encoding_before_mining_and_masking(env, serialized, shape):
    from session_viewer.sources.cursor import CursorSource, _compact_bubble

    conn, archive, tmp = env
    tid = "aaaa0000-0000-7000-8000-000000000009"
    codex = f"codex/sessions/2026/10/01/rollout-2026-10-01T10-00-00-{tid}.jsonl"
    cursor = "cursor/ide/diagnostic.jsonl"
    t3 = "t3/threads/diagnostic.jsonl"
    diagnostic = "go test ./...\n--- FAIL: TestFloor (0.00s)\n    floor_test.go:42: got -5, want 0\nFAIL\nexit status 1\nAPI_KEY=fixture-private"

    def encode(value):
        value = {
            "native": value,
            "text": {"is_error": True, "text": diagnostic},
            "error": {"status": "failed", "error": diagnostic},
            "stderr": {"exitCode": 1, "text": diagnostic, "stderr": "coverage report omitted"},
        }[shape]
        return json.dumps(value) if serialized else value

    output = encode({"output": diagnostic, "metadata": {"exit_code": 1, "duration_seconds": 0.3}})
    write_jsonl(
        archive.path(codex),
        [
            {"type": "session_meta", "payload": {"id": tid}},
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Fix floor"}],
                },
            },
            {
                "type": "response_item",
                "payload": {"type": "function_call_output", "call_id": "c", "output": output},
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Done"}],
                },
            },
        ],
    )
    write_jsonl(
        archive.path(cursor),
        [
            {"rec": "composer", "id": "diagnostic"},
            _compact_bubble({"type": 1, "bubbleId": "u", "text": "Fix floor"}),
            _compact_bubble(
                {
                    "type": 2,
                    "bubbleId": "t",
                    "toolFormerData": {
                        "name": "Task",
                        "result": encode({"status": "failed", "value": {"stdout": diagnostic}}),
                    },
                }
            ),
            _compact_bubble({"type": 2, "bubbleId": "a", "text": "Done"}),
        ],
    )
    write_jsonl(
        archive.path(t3),
        [
            {"rec": "thread", "thread_id": "diagnostic"},
            {"rec": "item", "id": "u", "ordinal": 1, "type": "user_message", "p": {"text": "Fix floor"}},
            {
                "rec": "item",
                "id": "t",
                "ordinal": 2,
                "type": "dynamic_tool",
                "p": {
                    "toolName": "mcp__tests",
                    "output": encode({"isError": True, "content": diagnostic}),
                },
            },
            {"rec": "item", "id": "a", "ordinal": 3, "type": "assistant_message", "p": {"text": "Done"}},
        ],
    )
    index_paths(conn, archive, [CodexSource(), CursorSource(), T3Source()], [codex, cursor, t3])
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.hit_counts == {"test_failure": 3, "tool_error": 3}
        for session in report.sessions:
            task = extract_task(idx, session.session_id, seq=session.hits[0].seq)
            assert "test_failure" in task.categories
            for hit in session.hits:
                assert "TestFloor" in hit.evidence and "fixture-private" not in hit.evidence
                if shape == "stderr":
                    assert "coverage report omitted" in hit.evidence
        if serialized:
            assert (
                output
                in idx.conn.execute(
                    "SELECT text FROM messages WHERE kind='tool_result' AND session_id=?",
                    ("codex:" + tid,),
                ).fetchone()[0]
            )


@pytest.mark.parametrize("first_answer", ["after", "before", "absent"])
def test_overlapping_t3_runs_keep_explicit_ownership_for_every_interleaving(env, first_answer):
    from itertools import combinations

    conn, archive, tmp = env
    a = [
        ("user_message", {"text": "Fix price rounding"}),
        ("command_execution", {"input": "lint", "exitCode": 0}),
    ]
    failed = ("command_execution", {"input": "test", "output": "1 failed", "exitCode": 1})
    partial = ("assistant_message", {"text": "Working"})
    a.extend({"before": [partial, failed], "after": [failed, partial], "absent": [failed]}[first_answer])
    b = [("user_message", {"text": "Edit the README"}), ("assistant_message", {"text": "Done."})]
    paths = []
    for case, positions in enumerate(combinations(range(len(a) + len(b)), len(a))):
        path = f"t3/threads/overlap-{case}.jsonl"
        paths.append(path)
        rows = [
            {"rec": "thread", "thread_id": f"overlap-{case}"},
            {
                "rec": "runs",
                "runs": [
                    {
                        "run_id": "r1",
                        "ordinal": 1,
                        "status": "failed",
                        "model": "A",
                        "requested_at": 1,
                        "completed_at": 5,
                    },
                    {
                        "run_id": "r2",
                        "ordinal": 2,
                        "status": "completed",
                        "model": "B",
                        "requested_at": 4,
                        "completed_at": 6,
                    },
                ],
            },
        ]
        streams = {"r1": iter(a), "r2": iter(b)}
        for n in range(len(a) + len(b)):
            rid = "r1" if n in positions else "r2"
            kind, payload = next(streams[rid])
            rows.append(
                {"rec": "item", "id": str(n), "type": kind, "ordinal": n, "run_id": rid, "p": payload}
            )
        write_jsonl(archive.path(path), rows)
    index_paths(conn, archive, [T3Source()], paths)
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.hit_counts == {
            tag: len(paths) for tag in ("tool_error", "test_failure", "turn_aborted")
        }
        for session in report.sessions:
            assert {(hit.prompt_seq, hit.model) for hit in session.hits} == {(0, "A")}
            for seq in (None, session.hits[0].seq):
                task = extract_task(idx, session.session_id, seq=seq)
                assert (task.prompt, task.model) == ("Fix price rounding", "A")
            second = [row["seq"] for row in idx.messages(session.session_id) if row["kind"] == "user"][1]
            assert idx.turn_model(session.session_id, second) == "B"


@pytest.mark.parametrize("linked", ["message", "item", "neither"])
@pytest.mark.parametrize("empty_item", [True, False])
def test_duplicate_projection_keeps_best_run_link_before_time_inference(env, linked, empty_item):
    conn, archive, tmp = env
    rel = "t3/threads/copies.jsonl"
    rows = [
        {"rec": "thread", "thread_id": "copies"},
        {
            "rec": "runs",
            "runs": [
                {
                    "run_id": "r1",
                    "ordinal": 1,
                    "model": "A",
                    "status": "completed",
                    "requested_at": 1,
                    "completed_at": 5,
                },
                {
                    "run_id": "r2",
                    "ordinal": 2,
                    "model": "B",
                    "status": "failed",
                    "requested_at": 4,
                    "completed_at": 6,
                },
            ],
        },
        {
            "rec": "item",
            "id": "t",
            "type": "command_execution",
            "ordinal": 2,
            "run_id": "r1",
            "p": {"input": "test", "output": "1 failed", "exitCode": 1},
        },
        {
            "rec": "item",
            "id": "v",
            "type": "user_message",
            "ordinal": 3,
            "run_id": "r2",
            "p": {"text": "Edit README"},
        },
    ]
    for i, role, text, ts in [(1, "user", "Fix price", 1), (4, "assistant", "Fixed", 5)]:
        rows.extend(
            [
                {
                    "rec": "item",
                    "id": f"i{i}",
                    "ordinal": i,
                    "type": role + "_message",
                    "run_id": "r1" if linked == "item" else None,
                    "updated_at": 5.7,
                    "p": {"messageId": f"m{i}", "text": "" if empty_item else text},
                },
                {
                    "rec": "message",
                    "id": f"m{i}",
                    "role": role,
                    "created_at": ts,
                    "run_id": "r1" if linked == "message" else None,
                    "p": {"text": text},
                },
            ]
        )
    write_jsonl(archive.path(rel), rows)
    index_paths(conn, archive, [T3Source()], [rel])
    with closing(Index.open(tmp / "index.db")) as idx:
        sid = "t3:copies"
        report = mine_index(idx)
        assert report.hit_counts == {
            "test_failure": 1,
            "tool_error": 1,
            "turn_aborted": 1,
            "incomplete": 1,
        }
        assert [(h.prompt_seq, h.model) for h in report.sessions[0].hits] == [
            (0, "A"),
            (0, "A"),
            (4, "B"),
            (4, "B"),
        ]
        assert extract_task(idx, sid, seq=2).prompt == "Fix price"
        assert extract_task(idx, sid, seq=5).prompt == "Edit README"
        assert len(list(idx.messages(sid))) == 5


@pytest.mark.parametrize("serialized", [True, False])
def test_separate_error_stream_keeps_main_output_and_test_failure(env, serialized):
    from test_parsers import SID, _claude_main

    from session_viewer.sources.claude import ClaudeSource
    from session_viewer.sources.gemini import GeminiSource

    conn, archive, tmp = env
    paths = []

    def write(rel, rows):
        paths.append(rel)
        write_jsonl(archive.path(rel), rows)

    output = "checking coupon"
    stderr = "go test ./...\n--- FAIL: TestCoupon (0.00s)\nFAIL\nexit status 1"

    def result(key):
        data = {"status": "failed", key: output, "stderr": stderr}
        return json.dumps(data) if serialized else data

    rows = _claude_main()
    rows[2]["message"]["content"][0].update(name="Bash", input={"command": "go test ./..."})
    rows[3]["message"]["content"][0].update(content=output, is_error=True)
    rows[3]["toolUseResult"] = {"exitCode": 1, "stdout": output, "stderr": stderr}
    write(f"claude-code/projects/-home-x-proj/{SID}.jsonl", rows)
    call = {
        "name": "run_shell_command",
        "result": [{"functionResponse": {"response": result("output")}}],
    }
    write(
        "gemini/tmp/fixture/chats/session-test-00000010.json",
        [
            {
                "sessionId": "fixture",
                "messages": [
                    {"type": "user", "content": "Check coupons"},
                    {"type": "gemini", "toolCalls": [call]},
                    {"type": "gemini", "content": "Done."},
                ],
            }
        ],
    )
    for name in ("Agent", "mcp"):
        write(
            f"t3/threads/{name}.jsonl",
            [
                {"rec": "thread", "thread_id": name},
                {
                    "rec": "legacy_message",
                    "message_id": "u",
                    "role": "user",
                    "text": "Check coupons",
                    "sequence": 0,
                },
                {
                    "rec": "legacy_activity",
                    "kind": "tool.completed",
                    "activity_id": "t",
                    "sequence": 1,
                    "payload": {
                        "itemType": "tool" if name == "Agent" else "mcp_tool_call",
                        "data": {
                            "toolName": name,
                            "input": {"prompt": "Run tests"},
                            "result": result("content"),
                        },
                    },
                },
                {
                    "rec": "legacy_message",
                    "message_id": "a",
                    "role": "assistant",
                    "text": "Done",
                    "sequence": 2,
                },
            ],
        )
    index_paths(conn, archive, [ClaudeSource(), GeminiSource(), T3Source()], paths)
    with closing(Index.open(tmp / "index.db")) as idx:
        report = mine_index(idx)
        assert report.hit_counts == {"tool_error": 4, "test_failure": 4}
        for session in report.sessions:
            assert "test_failure" in extract_task(idx, session.session_id).categories
            for hit in session.hits:
                assert output in hit.evidence and "TestCoupon" in hit.evidence
