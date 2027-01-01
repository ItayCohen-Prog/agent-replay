"""Talk to the Agent Replay MCP server over stdio with newline-delimited JSON-RPC."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from replay_index import FIXTURE_SESSIONS, write_index


def _rpc(proc: subprocess.Popen, payload: dict) -> dict | None:
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()
    if "id" not in payload:
        return None
    line = proc.stdout.readline()
    assert line, f"server closed stdout; stderr={proc.stderr.read() if proc.stderr else ''}"
    return json.loads(line)


def test_mcp_lists_and_calls_read_only_tools(tmp_path):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    env = os.environ.copy()
    env["SESSION_VIEWER_DATA_DIR"] = str(tmp_path)
    # The server reads the index path from the environment override used in tests.
    env["AGENT_REPLAY_DB"] = str(db)
    proc = subprocess.Popen(
        [sys.executable, "-m", "agent_replay.mcp_server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        init = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            },
        )
        assert init["result"]["serverInfo"]["name"] == "agent-replay"
        assert "tools" in init["result"]["capabilities"]
        _rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        listed = _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in listed["result"]["tools"]}
        assert names == {
            "search_sessions",
            "failure_stats",
            "list_failures",
            "suggest_fixes",
            "list_fixes",
            "eval_runs",
        }

        search = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "search_sessions", "arguments": {"query": "health", "limit": 5}},
            },
        )
        body = json.loads(search["result"]["content"][0]["text"])
        ids = {item["session_id"] for item in body["items"]}
        assert "claude:fixture-ok" in ids
        assert "claude:fixture-hidden" not in ids

        stats = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "failure_stats", "arguments": {}},
            },
        )
        stats_body = json.loads(stats["result"]["content"][0]["text"])
        assert stats_body["sessions_scanned"] == 4
        assert stats_body["by_category"]["tool_error"] >= 1
        assert stats_body["read_only"] is True
        assert "most used recently" in str(stats_body["models"]["selected"])
    finally:
        proc.kill()
        proc.wait(timeout=5)


def exercise_client(tmp_path, command, args, *, execute=False):
    """Start exactly the transport advertised to the host and use an independent SDK client."""
    import asyncio

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    params = StdioServerParameters(
        command=command,
        args=args,
        env={**os.environ, "AGENT_REPLAY_DB": str(db), "AGENT_REPLAY_HOME": str(tmp_path / "private")},
    )

    async def check():
        async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()
            names = {t.name for t in (await client.list_tools()).tools}
            search = await client.call_tool("search_sessions", {"query": "health"})
            assert search.structuredContent["items"][0]["session_id"] == "claude:fixture-ok"
            assert (await client.call_tool("search_sessions", {"query": "a", "limit": 999})).isError
            stats = await client.call_tool("failure_stats", {"source": "codex"})
            assert stats.structuredContent["sessions_scanned"] == 1
            signals = await client.call_tool("list_failures", {"category": "test_failure"})
            assert signals.structuredContent["sessions"][0]["hits"][0]["prompt_seq"] == 0
            assert "AssertionError" not in str(signals)
            scoped = await client.call_tool("failure_stats", {"models": ["gpt-fixture"]})
            assert scoped.structuredContent["sessions_scanned"] == 1
            assert scoped.structuredContent["models"]["sessions_excluded"] == 3
            plan = await client.call_tool("suggest_fixes", {"usage_limit_percent": 10})
            assert plan.structuredContent["status"] == "done"
            assert plan.structuredContent["model"]["usage"]["calls"] == 0
            assert "--analyst claude" in plan.structuredContent["next"]
            assert (await client.call_tool("suggest_fixes", {"usage_limit_percent": 0})).isError
            fixes = await client.call_tool("list_fixes", {})
            assert fixes.structuredContent == {"fixes": []}
            if execute:
                tasks = await client.call_tool("list_evals", {})
                assert tasks.structuredContent["tasks"] == ["discount-floor"]
                assert (await client.call_tool("run_eval", {"task_id": "../another.json"})).isError
                result = await client.call_tool("run_eval", {"task_id": "discount-floor"})
                assert result.structuredContent["summary"]["baseline"]["pass"] == 1
            else:
                assert "run_eval" not in names
            runs = await client.call_tool("eval_runs", {})
            assert len(runs.structuredContent["runs"]) == int(execute)

    asyncio.run(check())


def test_operator_pinned_execution(tmp_path):
    import pytest

    if not os.getenv("REPLAY_TEST_ENGINE"):
        pytest.skip("requires OCI runtime")
    exercise_client(
        tmp_path,
        sys.executable,
        [
            "-m",
            "agent_replay.cli",
            "mcp",
            "--suite",
            "examples/replay/tasks",
            "--agent",
            "examples/replay/solver.py",
            "--engine",
            os.environ["REPLAY_TEST_ENGINE"],
        ],
        execute=True,
    )


def test_bundled_host_transports(tmp_path):
    import shutil
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    shared = root / "plugins/agent-replay"
    assert shutil.which("agent-replay"), "install the package and put its console scripts on PATH"
    for host in ("claude", "codex"):
        plugin = json.loads((shared / f".{host}-plugin/plugin.json").read_text())
        assert plugin["name"] == "agent-replay"
        manifest = (
            root / (".agents/plugins" if host == "codex" else ".claude-plugin") / "marketplace.json"
        )
        item = json.loads(manifest.read_text())["plugins"][0]
        source = item["source"]["path"] if host == "codex" else item["source"]
        assert root / source == shared
    assert (shared / "skills/replay/SKILL.md").is_file()
    launch = json.loads((shared / ".mcp.json").read_text())["mcpServers"]["agent-replay"]
    t3 = json.loads((root / "plugins/t3-code/mcp-settings.snippet.json").read_text())["mcpServers"][
        "agent-replay"
    ]
    assert t3["enabled"] and t3["transport"]["type"] == "stdio"
    assert launch == {k: t3["transport"][k] for k in ("command", "args")}
    exercise_client(tmp_path, **launch)


def test_a_slow_diagnosis_is_collected_by_a_second_call(tmp_path, monkeypatch):
    import asyncio
    import time

    from replay_corpus import ScriptedAnalyst, build

    from agent_replay import mcp_server

    monkeypatch.setenv("AGENT_REPLAY_DB", str(build(tmp_path)))
    monkeypatch.setenv("AGENT_REPLAY_HOME", str(tmp_path / "private"))
    monkeypatch.setattr(mcp_server, "WAIT_SECONDS", 0.05)

    class Slow(ScriptedAnalyst):
        def ask(self, prompt):
            time.sleep(1)
            return super().ask(prompt)

    started = []
    monkeypatch.setattr(mcp_server, "make_analyst", lambda *_, **__: started.append(1) or Slow())

    async def check():
        server = mcp_server.build_server(analyst="claude")

        async def call(**args):
            return (await server.call_tool("suggest_fixes", args))[1]

        assert (await call())["status"] == "running"
        # Two callers can collect the same result.
        monkeypatch.setattr(mcp_server, "WAIT_SECONDS", 20)
        result, twin = await asyncio.gather(call(), call())
        assert result["status"] == "done" and twin == result
        assert len(result["fixes"]) == 2 and len(started) == 1
        saved = (await server.call_tool("list_fixes", {}))[1]["fixes"]
        assert {f["id"] for f in saved} == {f["id"] for f in result["fixes"]}

    asyncio.run(check())
