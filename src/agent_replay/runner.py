"""Agent adapters that will re-run an eval task.

The adapters here are stubs: they document the interface and refuse to launch a
real CLI. A later milestone wires Claude Code, Codex and Gemini CLI for real,
with timeouts, worktrees and captured transcripts.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .evals import EvalTask, GradeResult


@dataclass
class RunResult:
    adapter: str
    output: str
    transcript_path: Path | None = None
    grade: GradeResult | None = None
    error: str | None = None


class AgentAdapter(Protocol):
    name: str

    def available(self) -> bool: ...

    def run(self, task: EvalTask, workdir: Path) -> RunResult: ...


class _StubAdapter:
    name: str
    cli_hint: str

    def available(self) -> bool:
        return False

    def run(self, task: EvalTask, workdir: Path) -> RunResult:
        raise NotImplementedError(
            f"{self.name} adapter is not implemented yet; install {self.cli_hint} "
            "and wait for the runner milestone in docs/ROADMAP.md"
        )


class ClaudeCodeAdapter(_StubAdapter):
    name = "claude-code"
    cli_hint = "the `claude` CLI"


class CodexAdapter(_StubAdapter):
    name = "codex"
    cli_hint = "the `codex` CLI"


class GeminiCliAdapter(_StubAdapter):
    name = "gemini-cli"
    cli_hint = "the `gemini` CLI"


_ADAPTERS = {
    ClaudeCodeAdapter.name: ClaudeCodeAdapter,
    CodexAdapter.name: CodexAdapter,
    GeminiCliAdapter.name: GeminiCliAdapter,
}


def get_adapter(name: str) -> AgentAdapter:
    try:
        return _ADAPTERS[name]()
    except KeyError as exc:
        known = ", ".join(sorted(_ADAPTERS))
        raise KeyError(f"unknown adapter {name!r}; expected one of: {known}") from exc


def list_adapters() -> list[str]:
    return sorted(_ADAPTERS)
