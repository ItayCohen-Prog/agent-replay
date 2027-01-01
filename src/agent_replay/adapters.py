"""A solver sees only the reviewed prompt and workspace. Costs are never inferred from model names."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Protocol

import httpx
from pydantic import ValidationError

from .agents import Reply
from .evals import MAX_BYTES, Submission, read_bytes
from .sandbox import ExecutionError, Sandbox

_PROVIDER = Path(__file__).with_name("provider.py")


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
            return InvalidAnswer(output="")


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

    records_tools = False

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

    def _request(self, headers, body):
        # Resolver calls can block in native code even after async cancellation.
        # Pipe the prompt and credentials privately and reap the process on timeout.
        payload = dict(endpoint=self.endpoint, headers=headers, body=body, limit=MAX_BYTES)
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(_PROVIDER)],
                input=json.dumps(payload).encode(),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=self.timeout,
                env={},
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError("provider timed out") from None
        if proc.returncode:
            raise ExecutionError("provider connection or transport error")
        status, _, raw = proc.stdout.partition(b"\n")
        if status == b"oversized":
            raise ExecutionError("provider response exceeded 2 MiB")
        if status.isdigit():
            raise ExecutionError(f"provider returned HTTP {int(status)}")
        if status != b"ok":
            raise ExecutionError("invalid provider transport response")
        return raw

    def _complete(self, system: str, content: str) -> tuple[object, InvalidAnswer]:
        """Return the model's message with metrics taken only from provider counters."""
        headers = {}
        if key := os.environ.get("AGENT_REPLAY_API_KEY"):
            headers["Authorization"] = f"Bearer {key}"
        body = {
            "model": self.name,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
            "response_format": {"type": "json_object"},
        }
        try:
            raw = self._request(headers, body)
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
                output="",
                cost_usd=cost,
                served_model=result.get("model"),
                input_tokens=usage["prompt_tokens"] if counters else None,
                output_tokens=usage["completion_tokens"] if counters else None,
            )
        except (
            ValueError,
            TypeError,
            IndexError,
            AttributeError,
            KeyError,
            OverflowError,
            RecursionError,
        ):
            raise ExecutionError("invalid provider response or connection error") from None
        return message.get("content"), metrics

    def ask(self, system: str, prompt: str) -> Reply:
        text, metrics = self._complete(system, prompt)
        return Reply(
            text if isinstance(text, str) else "",
            [],
            metrics.served_model,
            metrics.input_tokens or 0,
            0,
            metrics.output_tokens or 0,
            metrics.cost_usd,
        )

    def solve(self, prompt, files):
        content, metrics = self._complete(
            _SYSTEM, json.dumps({"prompt": prompt, "files": files}, ensure_ascii=False)
        )
        try:
            payload = json.loads(content)
            if not isinstance(payload, dict):
                raise ValueError
            return Submission(
                **{key: payload[key] for key in ("output", "files") if key in payload},
                **metrics.model_dump(exclude={"files", "output"}),
            )
        except (ValueError, TypeError, RecursionError):
            return metrics
