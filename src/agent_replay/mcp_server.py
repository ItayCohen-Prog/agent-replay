"""Read-only MCP server over the Session Viewer index.

Transport is stdio with newline-delimited JSON-RPC, which is what Claude Code,
Codex and T3 Code launch for a local MCP server. Stdout is the wire; logs go to
stderr.

Tools:

* ``search_sessions`` — title and full-text search over visible sessions
* ``failure_stats`` — category counts from the heuristic miner
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from . import __version__
from .index import Index, IndexMissing
from .mining import mine_index

log = logging.getLogger("agent_replay.mcp")

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "agent-replay"

TOOLS = [
    {
        "name": "search_sessions",
        "description": (
            "Search archived coding-agent sessions by title, project, id or message text. "
            "Read-only. Hidden mirror sessions are omitted."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Words to search for"},
                "limit": {"type": "integer", "description": "Max hits (1-50)", "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "failure_stats",
        "description": (
            "Count heuristic failure categories across visible archived sessions. "
            "Read-only. Does not return transcript text beyond short evidence snippets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Optional source id filter, e.g. claude-code, codex, gemini",
                },
            },
        },
    },
]


def _index() -> Index:
    return Index.open()


def call_tool(name: str, arguments: dict[str, Any] | None) -> dict:
    arguments = arguments or {}
    if name == "search_sessions":
        query = str(arguments.get("query") or "")
        limit = int(arguments.get("limit") or 10)
        with_index = _index()
        try:
            items = with_index.search_sessions(query, limit=limit)
        finally:
            with_index.close()
        payload = {"query": query, "items": items, "read_only": True}
        return _tool_text(payload)
    if name == "failure_stats":
        source = arguments.get("source")
        idx = _index()
        try:
            report = mine_index(idx)
            scanned = report.sessions_scanned
            sessions = report.sessions
            by_category = dict(report.by_category)
            with_failures = report.sessions_with_failures
            if source:
                scanned = sum(1 for row in idx.visible_sessions() if row["source"] == source)
                sessions = [s for s in report.sessions if s.source == source]
                by_category = {}
                for s in sessions:
                    for h in s.hits:
                        by_category[h.category.value] = by_category.get(h.category.value, 0) + 1
                with_failures = len(sessions)
        finally:
            idx.close()
        payload = {
            "sessions_scanned": scanned,
            "sessions_with_failures": with_failures,
            "by_category": by_category,
            "read_only": True,
        }
        return _tool_text(payload)
    raise KeyError(name)


def _tool_text(payload: dict) -> dict:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
        "structuredContent": payload,
        "isError": False,
    }


def handle(msg: dict) -> dict | None:
    method = msg.get("method")
    msg_id = msg.get("id")
    if method == "notifications/initialized" or (method and method.startswith("notifications/")):
        return None
    if method == "initialize":
        client_version = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION
        return _ok(msg_id, {
            "protocolVersion": client_version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
            "instructions": (
                "Read-only access to locally archived coding-agent sessions. "
                "Use search_sessions to find a session and failure_stats to see where agents fail. "
                "This server never writes the archive or the index."
            ),
        })
    if method == "ping":
        return _ok(msg_id, {})
    if method == "tools/list":
        return _ok(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        try:
            result = call_tool(name, params.get("arguments") or {})
        except IndexMissing as exc:
            return _ok(msg_id, {
                "content": [{"type": "text", "text": str(exc)}],
                "isError": True,
            })
        except KeyError:
            return _err(msg_id, -32602, f"unknown tool: {name}")
        except Exception as exc:  # noqa: BLE001 - surface a JSON-RPC error, keep serving
            log.exception("tool %s failed", name)
            return _ok(msg_id, {
                "content": [{"type": "text", "text": f"tool failed: {exc}"}],
                "isError": True,
            })
        return _ok(msg_id, result)
    if msg_id is None:
        return None
    return _err(msg_id, -32601, f"method not found: {method}")


def _ok(msg_id, result) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _err(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _read_message(stdin) -> dict | None:
    """Read one JSON-RPC message: newline-delimited JSON, or Content-Length frames."""
    header_or_line = stdin.readline()
    if header_or_line == "":
        return None
    if header_or_line.lower().startswith("content-length:"):
        length = int(header_or_line.split(":", 1)[1].strip())
        while True:
            line = stdin.readline()
            if line in ("", "\n", "\r\n"):
                break
        body = stdin.read(length)
        return json.loads(body)
    line = header_or_line.strip()
    if not line:
        return _read_message(stdin)
    return json.loads(line)


def serve_stdio() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    stdin = sys.stdin
    stdout = sys.stdout
    while True:
        try:
            msg = _read_message(stdin)
        except json.JSONDecodeError as exc:
            stdout.write(json.dumps(_err(None, -32700, f"parse error: {exc}")) + "\n")
            stdout.flush()
            continue
        if msg is None:
            return
        reply = handle(msg)
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()


def main() -> int:
    serve_stdio()
    return 0


if __name__ == "__main__":
    sys.exit(main())
