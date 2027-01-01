"""Choose which models' failures matter now, from session metadata alone."""

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from difflib import get_close_matches
from pathlib import Path

from .index import Index

DAY = 86_400
HALF_LIFE_DAYS = 30
_FAMILIES = (
    ("claude", re.compile(r"claude|\b(?:fable|opus|sonnet|haiku)\b")),
    # Open-weight models are a line of their own, not a newer or older GPT.
    ("gpt-oss", re.compile(r"^gpt-oss\b")),
    ("gpt", re.compile(r"^(?:gpt|chatgpt|codex|o\d)\b")),
    ("gemini", re.compile(r"^gemini")),
    ("grok", re.compile(r"^grok")),
)
# A router picked the model, so the label does not say which one answered.
_ROUTED = re.compile(r"default|^(?:auto|premium|unknown)$")
_DATE = re.compile(r"[-@](?:20\d{6}|20\d\d-\d\d-\d\d|latest)$")
_EFFORT = re.compile(r"-(?:minimal|low|medium|high|xhigh|max|thinking|fast)$")


def canonical(model: str) -> str:
    """Treat dated snapshots, context windows and effort suffixes as one model."""
    name = re.sub(r"\[[^\]]*\]$", "", model.strip().lower()).rpartition("/")[2]
    if "claude" in name:  # Bedrock: global.anthropic.claude-opus-5-5-20261001-v1:0
        name = re.sub(r"^(?:[a-z]+\.)?anthropic\.|(?<!claude)-v\d+(?::\d+\w*)*$", "", name)
    previous = None
    while previous != name:
        previous = name
        name = _DATE.sub("", name)
        # These are separate releases, not settings of the base model.
        if not re.search(r"codex-max$|^grok-[34](?:\.1)?-fast$", name):
            name = _EFFORT.sub("", name)
    return _one_spelling(name)


def _one_spelling(name: str) -> str:
    """Clients spell a release differently. Use the provider's own form, such as claude-opus-5-5."""
    if found := re.fullmatch(r"claude-(\d+(?:[.-]\d{1,2})?)-([a-z]+)", name):
        name = f"claude-{found[2]}-{found[1]}"
    if name.startswith("claude-"):
        return name.replace(".", "-")
    name = re.sub(r"^gpt-35\b", "gpt-3.5", name)
    return re.sub(r"^(gpt|gemini|grok|composer)-(\d)-(\d{1,2})(?=-|$)", r"\1-\2.\3", name)


def family(model: str) -> str:
    name = canonical(model)
    return next(
        (label for label, pattern in _FAMILIES if pattern.search(name)), re.split(r"[-\d:]", name)[0]
    )


def version(model: str) -> tuple[int, ...]:
    """Read claude-opus-5-6, gpt-6.3-astra and qwen3 as versions, but not sizes such as 20b or 32k."""
    found = re.search(
        r"(?<![\d.])(\d{1,2})(?:[.p-](\d{1,2})(?![\d.]*[bkmt]\b|\d))?(?![\d.]*[bkmt]\b|\d|x\d)",
        canonical(model),
    )
    return tuple(int(part or 0) for part in found.groups()) if found else ()


@dataclass
class Choice:
    family: str
    model: str
    reasons: list[str]
    sessions: int = 0
    messages: int = 0
    last_used: str | None = None
    similar: str | None = None


@dataclass
class Selection:
    """The models in scope and why. An empty selection means every model is in scope."""

    choices: list[Choice] = field(default_factory=list)
    mode: str = "default"
    other_models: dict[str, int] = field(default_factory=dict)
    sessions_excluded: int = 0

    @property
    def names(self) -> set[str]:
        return {choice.model for choice in self.choices}

    def includes(self, model: str | None) -> bool:
        return not self.choices or (bool(model) and canonical(model) in self.names)

    def describe(self) -> dict:
        return {
            "mode": self.mode,
            "selected": [asdict(choice) for choice in self.choices],
            "excluded_models": self.other_models,
            "sessions_excluded": self.sessions_excluded,
        }

    def lines(self) -> list[str]:
        if not self.choices:
            return ["Models: all" + (" (the index names none)" if self.mode == "unlabelled" else "")]
        rows = [f"Models in scope ({self.mode}):"]
        for c in self.choices:
            sessions = f"{c.sessions} session{'' if c.sessions == 1 else 's'}"
            volume = f"{c.messages} messages" if c.messages else "after a switch"
            usage = f"{sessions}, {volume}, last used {c.last_used}" if c.sessions else "no sessions yet"
            if c.similar:
                usage += f", did you mean {c.similar}?"
            rows.append(f"  {c.model} [{c.family}]  {' and '.join(c.reasons)}  ({usage})")
        if self.sessions_excluded:
            top = ", ".join(list(self.other_models)[:4])
            rows.append(
                f"  Skipped {self.sessions_excluded} session{'' if self.sessions_excluded == 1 else 's'} on other or unlabelled models"
                + (f" ({top}{', …' if len(self.other_models) > 4 else ''})" if top else "")
                + ". Use --all-models or --use-model to change this."
            )
        return rows


def available_models() -> list[str]:
    """Models a local client lists for this account, without a network request."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        listed = json.loads((home / "models_cache.json").read_text())["models"]
        return [m["slug"] for m in listed if m.get("visibility") == "list"]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _usage(index: Index):
    rows = index.conn.execute(
        "SELECT model, count(*) AS sessions, sum(n_messages) AS messages, min(started_at) AS first, "
        "max(updated_at) AS last, sum(n_messages * exp((updated_at - :now) * ln(2) / :half)) AS weight "
        "FROM sessions WHERE hidden=0 AND n_messages>0 AND model IS NOT NULL AND model<>'<synthetic>' "
        "GROUP BY model",
        # Anchor recency to the archive, so an old or imported index still has a current model.
        {
            "now": index.conn.execute("SELECT max(updated_at) FROM sessions").fetchone()[0] or 0,
            "half": HALF_LIFE_DAYS * DAY,
        },
    )
    usage = {}
    for row in rows:
        seen = usage.setdefault(
            canonical(row["model"]), dict(sessions=0, messages=0, first=None, last=0, weight=0.0)
        )
        seen["sessions"] += row["sessions"]
        seen["messages"] += row["messages"] or 0
        seen["weight"] += row["weight"] or 0
        seen["last"] = max(seen["last"], row["last"] or 0)
        seen["first"] = min(filter(None, (seen["first"], row["first"])), default=None)
    # A model the user switched to halfway counts as used, without a share of the messages.
    for row in index.conn.execute(
        "SELECT j.value AS model, count(*) AS sessions, min(started_at) AS first, max(updated_at) AS last "
        "FROM sessions, json_each(CASE WHEN json_valid(models) THEN models ELSE '[]' END) AS j "
        "WHERE hidden=0 AND n_messages>0 AND j.type='text' AND j.value NOT IN ('', '<synthetic>') "
        "AND j.value IS NOT model GROUP BY j.value"
    ):
        name = canonical(row["model"])
        if name not in usage:
            usage[name] = dict(
                sessions=row["sessions"],
                messages=0,
                first=row["first"],
                last=row["last"] or 0,
                weight=0.0,
            )
    return usage


def _choice(name, reasons, usage):
    seen = usage.get(name)
    if not seen:
        return Choice(family(name), name, reasons)
    return Choice(
        family(name),
        name,
        reasons,
        seen["sessions"],
        seen["messages"],
        time.strftime("%Y-%m-%d", time.gmtime(seen["last"])) if seen["last"] else None,
    )


def select_models(
    index: Index, *, use: list[str] | None = None, all_models: bool = False, available=None
) -> Selection:
    """Default to each family's most used and newest model. An explicit choice always wins."""
    if all_models:
        return Selection(mode="all")
    usage = _usage(index)
    if not usage and not use:
        # An index without model labels cannot be filtered.
        return Selection(mode="unlabelled")
    if use:
        names = list(dict.fromkeys(canonical(name) for name in use))
        selection = Selection([_choice(n, ["requested"], usage) for n in names], "requested")
        for choice in selection.choices:
            if not choice.sessions:
                near = [n for n in usage if choice.model in n] or get_close_matches(
                    choice.model, usage, 1
                )
                choice.similar = max(near, key=lambda n: usage[n]["weight"], default=None)
    else:
        listed = {canonical(n) for n in (available_models() if available is None else available)}
        families: dict[str, dict[str, list[str]]] = {}
        named = {n for n in {*usage, *listed} if not _ROUTED.search(n)}
        for label in sorted({family(n) for n in named}):
            members = {n for n in named if family(n) == label}
            # Unversioned aliases and service models cannot be ranked against real releases.
            candidates = {n for n in members if version(n)} or members
            used = [n for n in candidates if n in usage] or [n for n in members if n in usage]
            picks: dict[str, list[str]] = {}
            if used:
                top = max(used, key=lambda n: (usage[n]["weight"], n))
                picks[top] = ["most used recently"]
            newest = max(
                candidates, key=lambda n: (version(n), n in usage, usage.get(n, {}).get("first") or 0)
            )
            picks.setdefault(newest, []).append("newest in family")
            families[label] = picks
        selection = Selection(
            [_choice(n, why, usage) for picks in families.values() for n, why in picks.items()]
        )
        selection.choices.sort(key=lambda c: (-usage.get(c.model, {}).get("weight", 0), c.model))
    others = Counter({n: u["sessions"] for n, u in usage.items() if n not in selection.names})
    selection.other_models = dict(others.most_common(12))
    return selection
