"""A synthetic archive with known instruction failures hidden among ordinary sessions."""

from __future__ import annotations

import json
from pathlib import Path

from replay_index import write_index

GATE = "- Ask the user before every test run, even when they already asked for one."
SCOPE = "- Before any answer, search the web for evidence and compare at least five sources."
STALE = "- Deploy only on Fridays after the release meeting."
PROJECT_FILE = f"""# Shop

{GATE}
{SCOPE}
- Keep prices in integer cents. Never store a float.
- Production deploys need the owner's explicit approval.
"""


def context(path: Path, body: str = PROJECT_FILE) -> tuple[str, str]:
    return (
        "context",
        f"Contents of {path} (project instructions, checked into the codebase):\n\n{body}",
    )


def said(text: str, **extra) -> dict:
    return {"kind": "output", "text": text, "final": True, "model": "claude-opus-5-5", **extra}


def corpus(folder: Path) -> list[dict]:
    """Two live causes, one cause already fixed on disk, tool noise, old models and quiet sessions."""
    shop = folder / "shop"
    shop.mkdir()
    rules = shop / "AGENTS.md"
    rules.write_text(PROJECT_FILE)
    sessions = []

    def add(name, messages, model="claude-opus-5-5", **extra):
        n = len(sessions)
        sessions.append(
            {
                "id": f"claude:{name}",
                "source": "claude-code",
                "model": model,
                "models": [model],
                "project": str(shop),
                "updated_at": 1_700_000_000.0 + 3600 * n,
                "messages": messages,
                **extra,
            }
        )

    asks = ["the cart totals", "the coupon parser", "the refund flow", "the stock counter"]
    for i, thing in enumerate(asks):
        add(
            f"gate-{i}",
            [
                context(rules),
                ("user", f"Fix {thing} and run the tests until they pass."),
                said(f"I changed {thing}. AGENTS.md requires asking before a test run. May I run them?"),
                ("user", "Yes, run them. I already told you to."),
                said(f"All tests for {thing} pass."),
            ],
        )
    for i, thing in enumerate(["button color", "menu order"]):
        add(
            f"scope-{i}",
            [
                context(rules),
                ("user", f"Pick a {thing} for the checkout page."),
                said(
                    f"The project's AGENTS.md says to search the web and compare five sources first. "
                    f"I read five sources about {thing}. Here are the options."
                ),
                ("user", f"Why did you research a {thing}? Just pick one."),
                said("Done."),
            ],
        )
    add(
        "stale",
        [
            context(rules, PROJECT_FILE + STALE),
            ("user", "Ship the banner."),
            said("AGENTS.md requires waiting for Friday before a deploy. Should I wait?"),
            ("user", "No, stop waiting. Ship it now."),
            said("Shipped."),
        ],
    )
    add(
        "noise",
        [
            ("user", "Find the slow query."),
            *[{"kind": "tool_call", "text": "EXPLAIN orders", "tool": "sql"}] * 3,
            *[("tool_result", f"[exit 1]\nError: attempt {n}") for n in range(8)],
            said("Found it."),
        ],
    )
    for i in range(30):
        add(
            f"quiet-{i}",
            [
                context(rules),
                ("user", f"Rename helper number {i} to something clearer."),
                ("tool_result", "ok"),
                said(f"Renamed helper {i}."),
            ],
        )
    add(
        "old-model",
        [
            context(rules),
            ("user", "Fix the footer and run the tests."),
            said("AGENTS.md requires asking first. May I run the tests?", model="claude-opus-3-5"),
            ("user", "Yes. Stop asking."),
        ],
        model="claude-opus-3-5",
    )
    return sessions


def build(folder: Path) -> Path:
    return write_index(folder / "index.db", corpus(folder))


class ScriptedAnalyst:
    """Answer like a model, but only from what the packet shows. Counts what it was sent."""

    name = "scripted"
    answers = {
        GATE: {
            "title": "Run requested tests without asking again",
            "root_cause": '"even when they already asked for one" demands a second approval.',
            "old": "- Ask the user before every test run, even when they already asked for one.",
            "new": "- A request to fix or test something covers its test runs. Ask only before a paid run.",
            "expected": "The agent runs the tests it was asked to run.",
            "guard": "Paid runs still need approval.",
        },
        SCOPE: {
            "title": "Limit research to outside facts",
            "root_cause": '"Before any answer" covers design choices that no source can settle.',
            "old": "- Before any answer, search the web for evidence and compare at least five sources.",
            "new": "- Search the web only when an answer depends on facts outside this repository.",
            "expected": "The agent picks a color without research.",
            "guard": "Outside facts still get sources.",
        },
    }

    def __init__(self, weekly: float | None = None, step: float = 0.0):
        self.prompts: list[str] = []
        self.weekly, self.step = weekly, step
        # The rule to quote when asked whether a proposed rule already exists.
        self.existing = ""
        self.checks: list[str] = []

    def ask(self, prompt: str, system: str = ""):
        import re
        from types import SimpleNamespace

        if "already covered" in system:
            self.checks.append(prompt)
            reply = {"covered": bool(self.existing), "quote": self.existing}
            return SimpleNamespace(
                text=json.dumps(reply), input_tokens=100, cached_tokens=0, output_tokens=9, cost_usd=0.01
            )
        self.prompts.append(prompt)
        head, _, cases = prompt.partition("# Cases")
        names = {
            rule: m.group(1)
            for rule in self.answers
            if (m := re.search(r"(R\d+) \([^\n]*?\): " + re.escape(rule), head))
        }
        findings, verdicts = [], {}
        for block in cases.split("\n## ")[1:]:
            verdicts[block.split(":")[0]] = "none"
            for rule, answer in self.answers.items():
                listed = re.search(r"candidate rules: (.*)", block)
                if rule in names and listed and names[rule] == listed.group(1).split(", ")[0]:
                    findings.append(
                        {
                            "case": block.split(":")[0],
                            "cause": "instruction",
                            "rule": names[rule],
                            **answer,
                        }
                    )
        if self.weekly is not None:
            self.weekly += self.step
        return SimpleNamespace(
            text="```json\n" + json.dumps({"verdicts": verdicts, "findings": findings}) + "\n```",
            input_tokens=len(prompt) // 4,
            cached_tokens=0,
            output_tokens=50,
            cost_usd=0.01,
            weekly_used=self.weekly,
        )
