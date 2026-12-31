import json

import httpx
import pytest

from agent_replay.adapters import Chat, Imported
from agent_replay.sandbox import ExecutionError


def test_explicit_endpoint(monkeypatch):
    def stream(method, url, **kwargs):
        assert method == "POST" and url == "http://localhost:1234/v1/chat/completions"
        assert kwargs["headers"] == {"Authorization": "Bearer test"}
        assert kwargs["trust_env"] is False
        assert json.loads(kwargs["json"]["messages"][1]["content"]) == {
            "prompt": "go",
            "files": {"a": "1"},
        }
        return httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={
                        "choices": [
                            {"message": {"content": json.dumps({"output": "done", "cost_usd": 999})}}
                        ],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 10},
                    },
                )
            )
        ).stream("POST", url)

    monkeypatch.setattr(httpx, "stream", stream)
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
