import json
import time

import pytest
from replay_corpus import GATE, PROJECT_FILE, SCOPE, build
from replay_index import write_index

from agent_replay.incidents import citations, instruction_files, paragraphs, triage
from agent_replay.index import Index
from agent_replay.models import Selection, select_models


def run(path, **options):
    idx = Index.open(path)
    return triage(idx, select_models(idx, available=[]), **options)


def test_planted_causes_rise_above_ordinary_sessions(tmp_path):
    found = run(build(tmp_path))
    assert found.funnel()["sessions_scanned_locally"] == 38
    flagged = {i.session_id.split(":")[1].rstrip("0123456789").rstrip("-") for i in found.incidents}
    assert flagged == {"gate", "scope", "stale", "noise"}
    causes = [c.incidents[0].rules[0].text for c in found.clusters[:3] if c.incidents[0].rules]
    assert {GATE, SCOPE} <= set(causes)
    gate = next(
        c for c in found.clusters if c.incidents[0].rules[:1] and c.incidents[0].rules[0].text == GATE
    )
    assert len(gate.incidents) == gate.sessions == 4
    assert gate.signals["instruction_gate"] == 4
    # Tool noise is real, but nobody reacted to it.
    noise = next(c for c in found.clusters if c.incidents[0].session_id == "claude:noise")
    assert not noise.incidents[0].noticed and noise is found.clusters[-1]


def test_copies_of_one_event_count_once(tmp_path):
    turn = [
        ("user", "Update the invoice layout."),
        {"kind": "output", "text": "I replaced the invoice layout with a table.", "final": True},
        ("user", "That's not what I asked for. Undo it."),
        {"kind": "output", "text": "Restored.", "final": True},
    ]
    rows = [{"id": f"t{i}", "source": "t3", "messages": turn} for i in range(3)]
    found = run(write_index(tmp_path / "index.db", rows))
    assert len(found.incidents) == 1 and found.incidents[0].copies == 3


@pytest.mark.parametrize(
    ("reply", "signal"),
    [
        ("No, that's wrong. Put it back.", "pushback"),
        ("WHY IS THIS BUTTON STILL THERE", "shouting"),
        ("this is fucking useless", "harsh"),
        ("Why are you asking me? You have my approval.", "needless_question"),
        ("Please write the quarterly sales summary as three short bullets", "repeated_request"),
    ],
)
def test_reactions(tmp_path, reply, signal):
    rows = [
        {
            "id": "a",
            "source": "codex",
            "messages": [
                ("user", "Write the quarterly sales summary as three short bullets, please"),
                {"kind": "output", "text": "Here is a page of text.", "final": True},
                ("user", reply),
            ],
        }
    ]
    idx = Index.open(write_index(tmp_path / "index.db", rows))
    signals = [i.signals for i in triage(idx, Selection()).incidents]
    # A weak signal alone stays below the threshold.
    assert (signal in signals[0]) if signals else signal in {"harsh", "shouting"}


def test_ordinary_replies_and_quoted_answers_are_not_complaints(tmp_path):
    quote = {
        "id": "assistant-quote-1",
        "citation": {"text": "That's wrong, undo it.", "comment": "Nice."},
    }
    replies = [
        "Great, now add a test for the empty cart.",
        "[assistant-quote-1]\n<assistant_citations>\n"
        + json.dumps([quote])
        + "\n</assistant_citations>",
        "[Assistant quote](t3-citation://v1/a/b?text=That%27s+wrong%2C+undo+it.&comment=Nice)",
    ]
    rows = [
        {
            "id": f"r{i}",
            "source": "t3",
            "messages": [
                ("user", f"Add item {i} to the cart."),
                {"kind": "output", "text": "Added.", "final": True},
                ("user", reply),
                {"kind": "output", "text": "Done.", "final": True},
            ],
        }
        for i, reply in enumerate(replies)
    ]
    assert run(write_index(tmp_path / "index.db", rows)).incidents == []


def test_a_question_folded_into_the_reply_still_names_its_rule(tmp_path):
    rows = [
        {
            "id": "t3",
            "source": "t3",
            "messages": [
                (
                    "context",
                    f"# AGENTS.md instructions for /srv/shop\n\n<INSTRUCTIONS>\n{PROJECT_FILE}</INSTRUCTIONS>",
                ),
                ("user", "Fix the cart and run its tests."),
                {"kind": "output", "text": "Fixed.", "final": True},
                (
                    "user",
                    json.dumps(
                        {
                            "questionTextById": {
                                "q": "The project's AGENTS.md requires asking before a test run. May I run them?"
                            },
                            "answers": {"q": "Yes, run them"},
                        }
                    ),
                ),
                {"kind": "output", "text": "Passed.", "final": True},
            ],
        }
    ]
    item = run(write_index(tmp_path / "index.db", rows)).incidents[0]
    assert item.signals["instruction_gate"] and item.rules[0].text == GATE


def test_instruction_files_from_each_host():
    claude = "x\nContents of /home/u/.claude/CLAUDE.md (user's rules):\n\n# A\n\nContents of /srv/p/AGENTS.md:\n\nB"
    assert instruction_files(claude) == {"/home/u/.claude/CLAUDE.md": "# A", "/srv/p/AGENTS.md": "B"}
    codex = "# AGENTS.md instructions for /srv/p\n\n<INSTRUCTIONS>\nMine\n\n--- project-doc ---\n\nTheirs\n</INSTRUCTIONS>"
    assert instruction_files(codex) == {"~/.codex/AGENTS.md": "Mine", "/srv/p/AGENTS.md": "Theirs"}


def test_paragraphs_stay_verbatim():
    text = "# Rules\n\n- First rule spans\n  two whole lines here.\n- Second rule is on one line.\n"
    rules = paragraphs("AGENTS.md", text)
    assert [r.text for r in rules] == [
        "- First rule spans\n  two whole lines here.",
        "- Second rule is on one line.",
    ]
    assert all(text.count(r.text) == 1 and r.heading == "Rules" for r in rules)


def test_citations_need_a_reason_and_stay_fast_on_long_text():
    assert citations("I updated AGENTS.md with the new path.") == []
    assert len(citations("Per AGENTS.md, I will ask. The project rules require approval.")) == 2
    start = time.monotonic()
    citations("the project " * 40_000)
    assert time.monotonic() - start < 1


def test_only_models_in_scope_are_read(tmp_path):
    path = build(tmp_path)
    assert all("old-model" not in i.session_id for i in run(path).incidents)
    idx = Index.open(path)
    old = triage(idx, select_models(idx, use=["claude-opus-3-5"]))
    assert {i.session_id for i in old.incidents} == {"claude:old-model"}
