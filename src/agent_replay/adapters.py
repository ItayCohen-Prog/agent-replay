"""A solver sees only the reviewed prompt and workspace. Costs are never inferred from model names."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from typing import Protocol

import httpx
from pydantic import ValidationError

from .evals import MAX_BYTES, Submission, read_bytes
from .sandbox import ExecutionError, Sandbox


class InvalidAnswer(Submission):
    """A completed call with billing metadata but no usable candidate."""


class Adapter(Protocol):
    name: str
    fingerprint: str

    def solve(self, prompt: str, files: dict[str, str]) -> Submission: ...


def _parse(data: bytes | str) -> Submission:
    try:
        return Submission.model_validate_json(data)
    except ValidationError:
        raise ExecutionError("invalid submission JSON or workspace") from None


class Script:
    def __init__(self, path: Path, sandbox: Sandbox):
        self.sandbox = sandbox
        self.code = read_bytes(path).decode()
        self.fingerprint = hashlib.sha256(self.code.encode()).hexdigest()
        self.name = path.stem

    def solve(self, prompt, files):
        data = self.sandbox.run(role="solver", code=self.code, prompt=prompt, files=files)
        try:
            return _parse(data)
        except ExecutionError:
            return InvalidAnswer()


class Imported:
    def __init__(self, path: Path):
        data = read_bytes(path)
        self.fingerprint = hashlib.sha256(data).hexdigest()
        self.name = "import/" + path.stem
        self.submission = _parse(data)

    def solve(self, prompt, files):
        return self.submission


_SYSTEM = """Solve the user's task using the provided text files. Return one JSON object:
{"output": "your answer", "files": {"relative/path": "complete new file contents"}}
Include only new or modified files. Follow applicable repository instructions.
Do not wrap the object in Markdown."""


class Chat:
    """Single-turn chat/completions adapter with explicit endpoint, opt-in credentials and rates."""

    def __init__(
        self, endpoint: str, model: str, timeout: int, rates: tuple[float, float] | None = None
    ):
        try:
            url = httpx.URL(endpoint)
        except httpx.InvalidURL:
            raise ValueError("invalid provider endpoint") from None
        if (
            (
                url.scheme != "https"
                and not (url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"})
            )
            or url.userinfo
            or url.query
            or not url.host
        ):
            raise ValueError("use HTTPS or loopback HTTP without credentials or query parameters")
        self.endpoint = endpoint
        self.name = model
        self.timeout = timeout
        self.rates = rates
        self.fingerprint = hashlib.sha256(
            json.dumps([endpoint, model, _SYSTEM, rates]).encode()
        ).hexdigest()

    async def _request(self, headers, body):
        # HTTPX read timeouts reset on each incoming chunk, even mid-header.
        raw = bytearray()
        async with (
            asyncio.timeout(self.timeout),
            httpx.AsyncClient(timeout=self.timeout, trust_env=False, follow_redirects=False) as client,
            client.stream("POST", self.endpoint, headers=headers, json=body) as response,
        ):
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                if len(raw) + len(chunk) > MAX_BYTES:
                    raise ExecutionError("provider response exceeded 2 MiB")
                raw.extend(chunk)
        return raw

    def solve(self, prompt, files):
        headers = {}
        if key := os.environ.get("AGENT_REPLAY_API_KEY"):
            headers["Authorization"] = f"Bearer {key}"
        body = {
            "model": self.name,
            "messages": [
                {"role": "system", "content": _SYSTEM},
                {
                    "role": "user",
                    "content": json.dumps({"prompt": prompt, "files": files}, ensure_ascii=False),
                },
            ],
            "response_format": {"type": "json_object"},
        }
        try:
            raw = asyncio.run(self._request(headers, body))
            result = json.loads(raw)
            message = result["choices"][0]["message"]
            if not isinstance(message, dict):
                raise TypeError
            # Model-generated cost and time fields are untrusted. Only use provider counters.
            cost = None
            usage = result.get("usage") or {}
            counters = all(
                type(usage.get(k)) is int and usage[k] >= 0
                for k in ("prompt_tokens", "completion_tokens")
            )
            if self.rates and counters:
                cost = (
                    usage["prompt_tokens"] * self.rates[0] + usage["completion_tokens"] * self.rates[1]
                ) / 1_000_000
            metrics = InvalidAnswer(
                cost_usd=cost,
                served_model=result.get("model"),
                input_tokens=usage["prompt_tokens"] if counters else None,
                output_tokens=usage["completion_tokens"] if counters else None,
            )
        except (TimeoutError, httpx.TimeoutException):
            raise TimeoutError("provider timed out") from None
        except httpx.HTTPStatusError as e:
            raise ExecutionError(f"provider returned HTTP {e.response.status_code}") from None
        except (
            httpx.HTTPError,
            ValueError,
            TypeError,
            IndexError,
            AttributeError,
            KeyError,
            OverflowError,
            RecursionError,
        ):
            raise ExecutionError("invalid provider response or connection error") from None

        try:
            payload = json.loads(message.get("content"))
            if not isinstance(payload, dict) or not ("output" in payload or "files" in payload):
                raise ValueError
            return Submission(
                output=payload.get("output", ""),
                files=payload.get("files", {}),
                **metrics.model_dump(exclude={"files", "output"}),
            )
        except (ValueError, TypeError, RecursionError):
            return metrics
