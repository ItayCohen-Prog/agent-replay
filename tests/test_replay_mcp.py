"""Talk to the Agent Replay MCP server over stdio with newline-delimited JSON-RPC."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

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
        init = _rpc(proc, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        })
        assert init["result"]["serverInfo"]["name"] == "agent-replay"
        assert "tools" in init["result"]["capabilities"]
        _rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        listed = _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in listed["result"]["tools"]}
        assert names == {"search_sessions", "failure_stats"}

        search = _rpc(proc, {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "search_sessions", "arguments": {"query": "health", "limit": 5}},
        })
        body = json.loads(search["result"]["content"][0]["text"])
        ids = {item["session_id"] for item in body["items"]}
        assert "claude:fixture-ok" in ids
        assert "claude:fixture-hidden" not in ids

        stats = _rpc(proc, {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "failure_stats", "arguments": {}},
        })
        stats_body = json.loads(stats["result"]["content"][0]["text"])
        assert stats_body["sessions_scanned"] == 4
        assert stats_body["by_category"]["tool_error"] >= 1
        assert stats_body["read_only"] is True
    finally:
        proc.kill()
        proc.wait(timeout=5)
