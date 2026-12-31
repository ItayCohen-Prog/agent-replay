import json

import httpx
import pytest

from agent_replay.adapters import Chat, Imported
from agent_replay.sandbox import ExecutionError


def test_explicit_endpoint(monkeypatch):
    original = httpx.AsyncClient

    def handler(request):
        assert (
            request.method == "POST" and str(request.url) == "http://localhost:1234/v1/chat/completions"
        )
        assert request.headers["Authorization"] == "Bearer test"
        assert json.loads(json.loads(request.content)["messages"][1]["content"]) == {
            "prompt": "go",
            "files": {"a": "1"},
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"output": "done", "cost_usd": 999})}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 10},
            },
        )

    def client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setenv("AGENT_REPLAY_API_KEY", "test")
    for rates, cost in [(None, None), ((2, 3), 0.00004)]:
        adapter = Chat("http://localhost:1234/v1/chat/completions", "fixture", 10, rates)
        result = adapter.solve("go", {"a": "1"})
        assert result.cost_usd == cost and result.output == "done"
    for url in ["http://example.org", "https://user:noreply@example.org/path", "file:///etc"]:
        with pytest.raises(ValueError):
            Chat(url, "fixture", 10)


def test_imported_rejects_invalid_candidate(tmp_path):
    path = tmp_path / "invalid.json"
    path.write_text('{"files":{"../host":"secret"}}')
    with pytest.raises(ExecutionError, match="invalid submission"):
        Imported(path)


def test_deadline_includes_slow_headers():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread
    from time import monotonic

    stop = Event()
    started_headers = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.wfile.write(b"HTTP/1.1 200 OK\r\n")
            started_headers.set()
            for _ in range(10):
                if stop.wait(0.3):
                    return
                self.wfile.write(b"X-Progress: 1\r\n")
            self.wfile.write(b"\r\n{}")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            adapter = Chat(f"http://127.0.0.1:{http.server_port}", "fixture", timeout=1)
            start = monotonic()
            with pytest.raises(TimeoutError, match="provider timed out"):
                adapter.solve("go", {})
            assert started_headers.is_set() and monotonic() - start < 2.5
        finally:
            stop.set()
            http.shutdown()
            thread.join()
