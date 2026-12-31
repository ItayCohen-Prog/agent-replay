"""Discover and call Agent Replay through a disposable T3 Code host.

The T3 server, the Claude Code CLI and the MCP server are the installed programs. Only the model is
replaced: a loopback endpoint asks for one tool call, so no provider account or live profile is used.
"""

import json
import os
import re
import signal
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from replay_index import FIXTURE_SESSIONS, write_index

pytestmark = pytest.mark.skipif(
    os.environ.get("REPLAY_TEST_HOSTS") != "1", reason="requires installed T3 Code and Claude Code CLIs"
)
ROOT = Path(__file__).resolve().parents[1]
TOOL = "mcp__agent-replay__failure_stats"


class ScriptedModel(BaseHTTPRequestHandler):
    """A minimal Messages API that loads the Replay tool, calls it once and then stops."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(404)
        self.end_headers()

    do_HEAD = do_GET

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
        body = json.loads(raw)
        self.server.offered |= set(re.findall(r"mcp__agent-replay__(\w+)", raw))
        results = {
            block["tool_use_id"]: block["content"]
            for message in body.get("messages", [])
            if isinstance(message["content"], list)
            for block in message["content"]
            if block["type"] == "tool_result"
        }
        listed = {tool.get("name") for tool in body.get("tools", [])}
        stop, block = "end_turn", {"type": "text", "text": "done"}
        if "call" in results:
            self.server.result = results["call"]
        elif "load" in results or TOOL in listed:
            stop, block = "tool_use", self.call("call", TOOL, {"recent": 10})
        elif "ToolSearch" in listed and TOOL in raw:
            stop, block = "tool_use", self.call("load", "ToolSearch", {"query": f"select:{TOOL}"})
        self.stream(body.get("model"), stop, block)

    @staticmethod
    def call(call_id, name, arguments):
        return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}

    def stream(self, model, stop, block):
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        message = {
            "id": "msg_synthetic",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        if block["type"] == "text":
            start, delta = {**block, "text": ""}, {"type": "text_delta", "text": block["text"]}
        else:
            start = {**block, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        for event in (
            {"type": "message_start", "message": message},
            {"type": "content_block_start", "index": 0, "content_block": start},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop, "stop_sequence": None},
                "usage": {"output_tokens": 1},
            },
            {"type": "message_stop"},
        ):
            self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())


@pytest.fixture
def model():
    server = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    server.offered, server.result = set(), None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def host(tmp_path, model):
    index = tmp_path / ".local/share/session-viewer/index.db"
    index.parent.mkdir(parents=True)
    write_index(index, FIXTURE_SESSIONS)
    state = tmp_path / "t3/userdata"
    for path in (state, tmp_path / "project", tmp_path / ".claude", tmp_path / "scratch"):
        path.mkdir(parents=True)
    # Install the shipped example exactly as documented, with no per-test launch options.
    (state / "settings.json").write_text(
        (ROOT / "plugins/t3-code/mcp-settings.snippet.json").read_text()
    )
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "TMPDIR": str(tmp_path / "scratch"),
        "LANG": "C.UTF-8",
        "T3CODE_HOME": str(tmp_path / "t3"),
        "T3CODE_TELEMETRY_ENABLED": "false",
        "T3CODE_DISABLE_AUTO_UPDATE": "1",
        "CLAUDE_CONFIG_DIR": str(tmp_path / ".claude"),
        "CLAUDE_CODE_TMPDIR": str(tmp_path / "scratch"),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{model.server_port}",
        "ANTHROPIC_API_KEY": "synthetic",
    }
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    with (tmp_path / "serve.log").open("w") as log:
        server = subprocess.Popen(
            ["t3", "serve", "--host", "127.0.0.1", "--port", port, tmp_path / "project"],
            cwd=tmp_path,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 60
            while not (state / "server-runtime.json").exists():
                assert server.poll() is None and time.monotonic() < deadline, "T3 Code did not start"
                time.sleep(0.2)
            yield env
        finally:
            os.killpg(server.pid, signal.SIGTERM)
            try:
                server.wait(20)
            except subprocess.TimeoutExpired:
                os.killpg(server.pid, signal.SIGKILL)
                server.wait()


def test_t3_thread_discovers_and_calls_replay(host, model):
    project = Path(host["HOME"]) / "project"

    def t3(*args):
        return subprocess.run(
            ["t3", *args],
            cwd=host["HOME"],
            env=host,
            capture_output=True,
            text=True,
            timeout=90,
            check=True,
        ).stdout

    t3("project", "add", project)
    thread = json.loads(
        t3(
            "thread",
            "start",
            project,
            "Which failures repeat?",
            "--provider",
            "claudeAgent",
            "--model",
            "claude-haiku-5-5",
            "--wait",
            "--json",
        )
    )
    assert (thread["status"], thread["reply"]) == ("completed", "done")
    assert model.offered == {
        "failure_stats",
        "list_failures",
        "suggest_fixes",
        "list_fixes",
        "eval_runs",
        "search_sessions",
    }
    text = model.result if isinstance(model.result, str) else model.result[0]["text"]
    stats = json.loads(text)
    assert stats["sessions_scanned"] == 4 and stats["read_only"] is True
