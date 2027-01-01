"""Edits to the instruction text that caused a failure, with checks that reject cosmetic advice."""

from __future__ import annotations

import hashlib
import json
import os
import re
from difflib import unified_diff
from pathlib import Path
from typing import Literal

from pydantic import Field

from .evals import Contract, read_bytes, validate_tree

# Advice that cannot be observed or tested is not a fix.
_VAGUE = re.compile(
    r"\b(?:be (?:more |extra |very )?(?:careful|mindful|cautious|aware|thorough|smart|thoughtful)|"
    r"(?:always |please )?(?:remember|try) to|make sure|pay (?:close |more )?attention|keep in mind|"
    r"use (?:good |your )?(?:best )?judg(?:e)?ment|take care|avoid mistakes|do better|"
    r"as (?:appropriate|needed)|when(?:ever)? (?:possible|appropriate)|"
    r"double[- ]check|think (?:carefully|harder))\b",
    re.I,
)
_TRIGGER = re.compile(
    r"\b(?:when|before|after|if|once|unless|until|while|for|during|on|in|only|never|always|do not|don'?t|every|each)\b",
    re.I,
)
_NARROWS = re.compile(
    r"\b(?:except|unless|only|not (?:for|needed|required|apply)|does not|do not|don'?t|no longer|without|"
    r"already|counts? as|covers?|is enough|up to|under|below|once|skip|limited to|instead)\b",
    re.I,
)
_WORD = re.compile(r"[^\W_]{2,}")
_RULES = re.compile(r"(?:^|/)(?:AGENTS|AGENTS\.override|CLAUDE|GEMINI)\.md$|\.mdc$")


class Edit(Contract):
    """Replace old with new in one file. An empty old appends, an empty new deletes."""

    path: str = Field(min_length=1, max_length=1_000)
    old: str = Field(default="", max_length=20_000)
    new: str = Field(default="", max_length=20_000)


class Evidence(Contract):
    session_id: str
    seq: int


class Fix(Contract):
    version: Literal[1] = 1
    title: str = Field(min_length=1, max_length=200)
    cause: Literal["instruction", "missing"]
    root_cause: str = Field(min_length=1, max_length=2_000)
    expected: str = Field(min_length=1, max_length=1_000)
    guard: str = Field(default="", max_length=1_000)
    edits: list[Edit] = Field(min_length=1, max_length=8)
    incidents: int = Field(default=0, ge=0)
    sessions: int = Field(default=0, ge=0)
    evidence: list[Evidence] = Field(default_factory=list, max_length=50)

    @property
    def id(self) -> str:
        edits = json.dumps([e.model_dump() for e in self.edits], sort_keys=True)
        return "fix-" + hashlib.sha256(edits.encode()).hexdigest()[:12]


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def problems(fix: Fix) -> list[str]:
    """Reject a change that leaves the cause in place or that no replay could check."""
    found = []
    for edit in fix.edits:
        before, after = _words(edit.old), _words(edit.new)
        if before == after:
            found.append("does not change the instruction")
            continue
        added = " ".join(w for w in after if w not in set(before))
        if fix.cause == "instruction":
            if not edit.old.strip():
                found.append("adds text but leaves the rule that caused the failure unchanged")
            elif edit.old.strip() in edit.new and not _NARROWS.search(edit.new.replace(edit.old, "")):
                found.append("keeps the causal rule whole and never narrows it")
        elif edit.new and (len(after) < 6 or not _TRIGGER.search(edit.new)):
            found.append("names no trigger or concrete action")
        # Vague wording that was already in the rule is not this fix's fault.
        if any(m.group().lower() not in edit.old.lower() for m in _VAGUE.finditer(edit.new)):
            found.append("relies on advice that nobody can check")
        if added and len(edit.new) > 2 * len(edit.old) + 600:
            found.append("adds more text than the problem needs")
    return list(dict.fromkeys(found))


def replace_once(text: str, edit: Edit) -> str:
    if not edit.old:
        if " ".join(edit.new.split()) in " ".join(text.split()):
            raise ValueError(f"{edit.path} already contains the new rule")
        return text.rstrip("\n") + ("\n\n" if text.strip() else "") + edit.new.strip("\n") + "\n"
    if text.count(edit.old) != 1:
        raise ValueError(f"expected the original wording exactly once in {edit.path}")
    changed = text.replace(edit.old, edit.new)
    return changed if edit.new else re.sub(r"\n{3,}", "\n\n", changed)


def apply_fix(
    fix: Fix, files: dict[str, str], home: dict[str, str]
) -> tuple[dict[str, str], dict[str, str]]:
    """Change copies of the instruction files in a task. The longest matching path wins.

    Identical instruction files are usually one file with two names, so they change together.
    """
    trees = {"files": dict(files), "home": dict(home)}
    followed = set()
    for edit in fix.edits:
        path = "/" + edit.path.removeprefix("~/").lstrip("/")
        names = [(name, where) for where, tree in trees.items() for name in tree]
        owners = [pair for pair in names if path.endswith("/" + pair[0])]
        # A path straight under the home folder names the personal file, never a project's.
        personal = path.removeprefix(str(Path.home())).lstrip("/")
        if (edit.path.startswith("~/") or path != f"/{personal}") and (personal, "home") in owners:
            owners = [(personal, "home")]
        if not owners:
            # One file can have several names, such as a CLAUDE.md that links to AGENTS.md.
            real = local(edit.path).resolve()
            owners = [p for p in names if p[1] == "home" and (Path.home() / p[0]).resolve() == real]
        if not owners and edit.old:
            owners = [
                (name, where)
                for name, where in names
                if _RULES.search(name) and trees[where][name].count(edit.old) == 1
            ]
            owners = owners if len(owners) == 1 else []
        if not owners:
            raise ValueError(f"the task does not include {edit.path}")
        name, where = max(owners, key=lambda pair: len(pair[0]))
        before = trees[where][name]
        if (name, where, edit.old, edit.new) in followed:
            continue
        for other, side in names:
            if (other, side) == (name, where) or _RULES.search(other) and trees[side][other] == before:
                trees[side][other] = replace_once(before, edit)
                followed.add((other, side, edit.old, edit.new))
    for tree in trees.values():
        validate_tree(tree)
    return trees["files"], trees["home"]


def local(path: str) -> Path:
    """Expand ~ without failing on a user this machine does not have."""
    return Path(os.path.expanduser(path))


def read_rules(path: Path) -> str:
    """Read an instruction file. One that is missing, locked or oddly encoded must not stop a run."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return ""


def short_path(path: Path | str) -> str:
    home = str(Path.home())
    return "~" + str(path)[len(home) :] if str(path).startswith(home + "/") else str(path)


def render_diff(fix: Fix) -> str:
    """Show the edit against the current file, or by itself when the file is not on this machine."""
    lines = []
    for edit in fix.edits:
        path = local(edit.path)
        try:
            before = read_rules(path)
            after = replace_once(before, edit)
        except ValueError:
            before, after = (text + "\n" if text else "" for text in (edit.old, edit.new))
        name = short_path(path)
        lines += unified_diff(before.splitlines(True), after.splitlines(True), name, name, n=1)
    return "".join(line if line.endswith("\n") else line + "\n" for line in lines)


def status(fix: Fix) -> str:
    """Compare a fix with the files as they are now: open, applied, or changed in another way."""
    states = set()
    for edit in fix.edits:
        path = local(edit.path)
        if not os.path.isfile(path):
            return "file not found"
        old, new, text = (" ".join(part.split()) for part in (edit.old, edit.new, read_rules(path)))
        # The new wording can contain the old one. The old one can also contain the new.
        done = new in text and (not old or old not in text or old in new)
        states.add("applied" if done else "open" if old in text else "changed")
    return states.pop() if len(states) == 1 else "changed"


def load_fix(path: Path) -> Fix:
    """Read a fix file, including one exported with fixes ID --json and edited since."""
    data = json.loads(read_bytes(path))
    if isinstance(data, dict):
        data = {
            k: v
            for k, v in data.items()
            if k not in {"id", "created", "result", "diff", "status", "replaces"}
        }
    fix = Fix.model_validate(data)
    if found := problems(fix):
        raise ValueError(f"{path} {', '.join(found)}")
    return fix
