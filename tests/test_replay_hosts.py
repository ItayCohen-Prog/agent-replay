"""Optional acceptance checks with the installed native clients and disposable profiles."""

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from replay_index import FIXTURE_SESSIONS, write_index

pytestmark = pytest.mark.skipif(
    os.environ.get("REPLAY_TEST_HOSTS") != "1", reason="requires installed Claude Code and Codex CLIs"
)
ROOT = Path(__file__).resolve().parents[1]
PLUGIN = "agent-replay@session-viewer"


@pytest.fixture
def profile(tmp_path):
    # Deliberately do not inherit provider keys, agent config or auth directories.
    index = tmp_path / ".local/share/session-viewer/index.db"
    index.parent.mkdir(parents=True)
    write_index(index, FIXTURE_SESSIONS)
    for name in (".codex", ".claude", "scratch"):
        (tmp_path / name).mkdir()
    return {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "TMPDIR": str(tmp_path / "scratch"),
        "LANG": "C.UTF-8",
        "CODEX_HOME": str(tmp_path / ".codex"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / ".claude"),
        "CLAUDE_CODE_TMPDIR": str(tmp_path / "scratch"),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "AGENT_REPLAY_DB": str(index),
    }


def cli(profile, *args):
    return subprocess.check_output(args, cwd=profile["HOME"], env=profile, text=True, timeout=45)


def test_claude_plugin_connects(profile):
    cli(profile, "claude", "plugin", "marketplace", "add", ROOT)
    cli(profile, "claude", "plugin", "install", PLUGIN, "--json")
    plugins = json.loads(cli(profile, "claude", "plugin", "list", "--json"))
    installed = next(p for p in plugins if p["id"] == PLUGIN)
    assert installed["enabled"] and "agent-replay" in installed["mcpServers"]
    health = cli(profile, "claude", "mcp", "list")
    assert any(
        "plugin:agent-replay:agent-replay" in line and "Connected" in line
        for line in health.splitlines()
    ), health


def test_codex_plugin_calls_synthetic_index(profile):
    cli(profile, "codex", "plugin", "marketplace", "add", ROOT, "--json")
    cli(profile, "codex", "plugin", "add", PLUGIN, "--json")
    servers = json.loads(cli(profile, "codex", "mcp", "list", "--json"))
    assert any(s["name"] == "agent-replay" and s["enabled"] for s in servers)
    asyncio.run(_codex_stats(profile))


async def _codex_stats(profile):
    # Exercise the plugin through the host without starting any model turn.
    process = await asyncio.create_subprocess_exec(
        "codex",
        "app-server",
        "--listen",
        "stdio://",
        cwd=profile["HOME"],
        env=profile,
        limit=4 * 1024 * 1024,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )

    async def send(method, params, request_id=None):
        message = {"method": method, "params": params}
        if request_id is not None:
            message["id"] = request_id
        process.stdin.write(json.dumps(message).encode() + b"\n")
        await process.stdin.drain()
        if request_id is not None:
            while line := await process.stdout.readline():
                reply = json.loads(line)
                if reply.get("id") == request_id and "method" not in reply:
                    assert "error" not in reply, reply
                    return reply["result"]
            pytest.fail(f"Codex closed during {method}")

    try:
        async with asyncio.timeout(45):
            await send(
                "initialize",
                {
                    "clientInfo": {"name": "replay_test", "version": "1.0"},
                    "capabilities": {"experimentalApi": True},
                },
                1,
            )
            await send("initialized", {})
            result = await send(
                "thread/start",
                {
                    "ephemeral": True,
                    "cwd": profile["HOME"],
                    "sandbox": "read-only",
                    "approvalPolicy": "never",
                },
                2,
            )
            thread = result["thread"]["id"]
            status = await send(
                "mcpServerStatus/list", {"threadId": thread, "serverName": "agent-replay"}, 3
            )
            server = next(s for s in status["data"] if s["name"] == "agent-replay")
            assert set(server["tools"]) == {
                "failure_stats",
                "list_failures",
                "suggest_fixes",
                "list_fixes",
                "eval_runs",
                "search_sessions",
            }
            response = await send(
                "mcpServer/tool/call",
                {
                    "threadId": thread,
                    "server": "agent-replay",
                    "tool": "failure_stats",
                    "arguments": {"recent": 10},
                },
                4,
            )
            assert not response.get("isError")
            assert response["structuredContent"]["sessions_scanned"] == 4
    finally:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.communicate(), timeout=5)
        except TimeoutError:
            process.kill()
            await process.communicate()
