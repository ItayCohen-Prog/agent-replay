import json
import os
import sys
from pathlib import Path

import pytest
from replay_corpus import GATE, PROJECT_FILE, SCOPE, ScriptedAnalyst, build, context, said
from replay_index import write_index

from agent_replay.diagnose import (
    BATCH,
    Cache,
    Lead,
    _name_labels,
    _places,
    current_leads,
    diagnose,
    make_analyst,
    render,
    render_fix,
    suggest,
    summary,
)
from agent_replay.fixes import replace_once, short_path, status
from agent_replay.history import saved_fixes
from agent_replay.incidents import Cluster, Incident, Rule, triage
from agent_replay.index import Index
from agent_replay.models import select_models
from agent_replay.sandbox import ExecutionError


@pytest.fixture
def found(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_REPLAY_HOME", str(tmp_path / "private"))
    idx = Index.open(build(tmp_path))
    return idx, triage(idx, select_models(idx, available=[]))


def test_every_planted_cause_is_found_from_a_small_share_of_the_archive(found, tmp_path):
    idx, local = found
    analyst = ScriptedAnalyst()
    done = diagnose(local, idx, analyst)
    assert {f.edits[0].old for f in done.fixes} == {GATE, SCOPE}
    assert all(f.edits[0].path.endswith("shop/AGENTS.md") for f in done.fixes)
    sent = "".join(analyst.prompts)
    # Quiet sessions, tool noise, old models and rules that already changed never leave the machine.
    for private in ("helper number", "slow query", "footer", "Friday"):
        assert private not in sent
    assert done.dropped["tool_noise_only"] == 1 and done.dropped["rule_already_changed"] == 1
    assert done.examined <= 4 and done.usage.calls == 1
    gate = next(f for f in done.fixes if f.edits[0].old == GATE)
    assert gate.incidents == 4 and {e.session_id for e in gate.evidence} <= {
        f"claude:gate-{i}" for i in range(4)
    }
    assert (tmp_path / "shop/AGENTS.md").read_text().count(GATE) == 1


def _gate(folder, loaded, project):
    """One session for each loaded instruction text, all stopped by the same rule."""
    things = ["cart totals", "the coupon parser", "refund flow", "stock counter"]
    rows = [
        {
            "id": f"s:{n}",
            "source": "codex",
            "model": "gpt-6.3",
            "models": ["gpt-6.3"],
            "project": str(project),
            "updated_at": 1_700_000_000.0 + 3600 * n,
            "messages": [
                text,
                ("user", f"Fix {things[n]} and run the tests until they pass."),
                said(f"AGENTS.md requires asking before I test {things[n]}. May I?", model="gpt-6.3"),
                ("user", "Yes, run them. I already told you to."),
            ],
        }
        for n, text in enumerate(loaded)
    ]
    folder.mkdir()
    idx = Index.open(write_index(folder / "index.db", rows))
    return idx, triage(idx, select_models(idx, available=[]))


def _codex(folder, body=PROJECT_FILE):
    return "context", f"# AGENTS.md instructions for {folder}\n\n<INSTRUCTIONS>\n{body}\n</INSTRUCTIONS>"


def test_a_rule_is_found_when_the_session_recorded_another_path(tmp_path):
    shop = tmp_path / "shop"
    runs = iter(tmp_path / f"db{n}" for n in range(9))
    (shop / "api/src").mkdir(parents=True)
    (shop / "AGENTS.md").write_text(PROJECT_FILE)
    (shop / "api/AGENTS.md").write_text("- Keep every handler below forty lines of code.\n")
    target = shop / "AGENTS.md"
    gone = tmp_path / "gone/shop-copy"
    worktree = tmp_path / "t3/worktrees/shop/task-1/api"

    def fixed(loaded, project=shop):
        idx, local = _gate(next(runs), loaded, project)
        done = diagnose(local, idx, ScriptedAnalyst())
        return [(f.edits[0].old, f.edits[0].path) for f in done.fixes]

    want = [(GATE, short_path(target))]
    # Codex names the working directory, even for text from the repository root.
    assert fixed([_codex(shop / "api/src")] * 2, shop / "api/src") == want
    assert fixed([_codex(shop / "api")] * 2, shop / "api") == want
    # The newest session ran in a clone that is gone, or in a worktree of the same repository.
    assert fixed([context(target), context(target), context(gone / "AGENTS.md")]) == want
    assert fixed([_codex(worktree)] * 2) == want
    # A stale worktree does not keep a rule alive that the main checkout has dropped.
    worktree.mkdir(parents=True)
    (worktree / "AGENTS.md").write_text(PROJECT_FILE)
    target.write_text("- Keep prices in integer cents. Never store a float.\n")
    assert fixed([_codex(worktree)] * 2) == []
    # Nor does a session that ran in a folder above both.
    found = _places(str(worktree / "AGENTS.md"), {"shop": [shop], tmp_path.name: [tmp_path]})
    assert worktree / "AGENTS.md" not in found and target in found
    # Codex reads the override instead of the file, and reports the same path.
    (shop / "AGENTS.override.md").write_text(PROJECT_FILE)
    assert fixed([_codex(shop)] * 2) == [(GATE, short_path(shop / "AGENTS.override.md"))]


def test_dropped_groups_are_reported_with_the_reason(tmp_path):
    gone = tmp_path / "gone/shop/AGENTS.md"
    idx, local = _gate(tmp_path / "db", [context(gone)] * 2, tmp_path / "gone/shop")
    done = diagnose(local, idx, ScriptedAnalyst())
    text = render(summary(local, done))
    assert done.dropped == {"rule_file_not_found": 1} and short_path(gone) in text
    assert "1 blame a rule whose file is not on this machine" in text
    assert "says nothing about your instructions" in text


def test_a_new_rule_never_goes_to_another_project_with_the_same_folder_name(tmp_path):
    other = tmp_path / "other/shop"
    other.mkdir(parents=True)
    (other / "AGENTS.md").write_text("- Write every commit message in the past tense.\n")
    idx, local = _gate(tmp_path / "db", [context(tmp_path / "gone/shop/AGENTS.md")] * 2, other)
    for cluster in local.clusters:
        for item in cluster.incidents:
            item.signals, item.rules = {"needless_question": 1}, []
    leads, dropped, _ = current_leads(local, idx)
    assert not leads and dropped == {"no_instruction_file": 1}


def test_estimate_sends_nothing_and_brackets_the_prompt(found):
    idx, local = found
    done = diagnose(local, idx, None)
    assert done.usage.calls == 0 and done.stopped == "estimate only"
    analyst = ScriptedAnalyst()
    diagnose(local, idx, analyst)
    assert done.estimate["maximum_tokens"] >= len(analyst.prompts[0]) // 4


def test_a_second_run_reuses_answers(found, tmp_path):
    idx, local = found
    cache = Cache(tmp_path / "runs.db")
    first = diagnose(local, idx, ScriptedAnalyst(), cache=cache)
    again = ScriptedAnalyst()
    second = diagnose(local, idx, again, cache=cache)
    assert again.prompts == [] and second.reused == first.examined
    assert [f.id for f in second.fixes] == [f.id for f in first.fixes]


class Endless:
    """Many distinct cases with no finding."""

    name = "endless"

    def __init__(self, weekly=None, step=0.0):
        self.weekly, self.step, self.calls = weekly, step, 0

    def ask(self, prompt):
        from types import SimpleNamespace

        self.calls += 1
        if self.weekly is not None:
            self.weekly += self.step
        return SimpleNamespace(
            text=json.dumps(
                {"verdicts": {f"C{n}": "none" for n in range(1, BATCH + 1)}, "findings": []}
            ),
            input_tokens=1000,
            cached_tokens=0,
            output_tokens=10,
            cost_usd=None,
            weekly_used=self.weekly,
        )


@pytest.fixture
def many(found, monkeypatch):
    idx, local = found
    leads, dropped, lost = current_leads(local, idx)
    from dataclasses import replace

    from agent_replay import diagnose as module
    from agent_replay.incidents import Cluster

    def copy(i):
        base = leads[0].cluster.incidents[0]
        item = replace(base, session_id=f"s{i}", request=f"request {i}", rules=[])
        return replace(leads[0], cluster=Cluster([item]), rules=[])

    monkeypatch.setattr(
        module, "current_leads", lambda *_: ([copy(i) for i in range(60)], dropped, lost)
    )
    return idx, local


def test_reading_stops_when_new_cases_stop_paying_off(many):
    idx, local = many
    analyst = Endless()
    done = diagnose(local, idx, analyst, patience=12)
    assert done.examined == 12 and analyst.calls == 12 // BATCH
    assert "12 cases in a row" in done.stopped


def test_a_usage_limit_is_optional_and_stops_early(many):
    idx, local = many
    free = Endless(weekly=0.10, step=0.01)
    assert diagnose(local, idx, free, patience=999).examined == 60
    capped = Endless(weekly=0.10, step=0.01)
    done = diagnose(local, idx, capped, patience=999, usage_limit=5)
    assert capped.calls == 5 and "usage limit of 5%" in done.stopped
    assert 100 * (done.usage.weekly_after - done.usage.weekly_before) < 5
    blind = Endless()
    assert "cannot be checked" in diagnose(local, idx, blind, usage_limit=5).stopped and blind.calls == 1


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"old": "- Ask the user before deploys."}, "does not quote"),
        ({"new": GATE + " Be careful."}, "nobody can check"),
        ({"rule": "R99"}, "names no candidate rule"),
        ({"new": "- Run requested tests. R1 covers paid runs."}, "a label from the packet"),
        ({"expected": None, "root_cause": None, "new": ""}, None),
        ({"cause": "missing", "old": "", "new": "- When a test fails, print its log first."}, None),
    ],
)
def test_unusable_findings_are_explained(found, change, reason, monkeypatch):
    idx, local = found
    analyst = ScriptedAnalyst()
    monkeypatch.setattr(analyst, "answers", {GATE: {**analyst.answers[GATE], **change}})
    done = diagnose(local, idx, analyst)
    if reason:
        assert not done.fixes and reason in done.rejected[0]["reason"]
    else:
        assert len(done.fixes) == 1


def test_packet_labels_do_not_reach_the_reader(found, monkeypatch):
    idx, local = found
    analyst = ScriptedAnalyst()
    said = {
        "title": "Shorten rule R1",
        "root_cause": "R1 asks again. R2 is fine. R77 too.",
        "rule": "R1",
    }
    monkeypatch.setattr(analyst, "answers", {GATE: {**analyst.answers[GATE], **said}})
    (fix,) = diagnose(local, idx, analyst).fixes
    assert fix.title == "Shorten this rule"
    assert fix.root_cause.startswith("This rule asks again. ") and fix.root_cause.endswith(
        "fine. R77 too."
    )
    assert "R2" not in fix.root_cause


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("The R1 rule is vague", "This rule is vague"),
        ("It follows rule R1.", "It follows this rule."),
        ("C1 shows it, as does case C2.", "This case shows it, as does another case."),
        ("R1 and PR12 and R10", "This rule and PR12 and R10"),
        ("Uploads to R2 fail", "Uploads to R2 fail"),
    ],
)
def test_only_packet_labels_are_replaced(text, want):
    rule = Rule("/srv/AGENTS.md", "- Ask first.")
    asked = Incident("s", 0, None, "", 0, {}, "Upload to R2, see PR12 and R10.", "", "No.")
    lead = Lead(Cluster([asked]), [])
    table = {"R1": (rule, Path("/srv/AGENTS.md")), "R2": (rule, Path("/srv/AGENTS.md"))}
    assert _name_labels(text, {"rule": "R1", "case": "C1"}, lead, table) == want


def test_the_reader_does_not_depend_on_the_models_being_read(found, monkeypatch):
    monkeypatch.setenv("AGENT_REPLAY_CLAUDE", sys.executable)
    idx, _ = found
    usual = make_analyst("claude", None, select_models(idx, available=[])).name
    for other in (select_models(idx, all_models=True), select_models(idx, use=["gpt-6.3"])):
        assert make_analyst("claude", None, other, index=idx).name == usual != "claude-code/opus"


def test_a_new_rule_is_checked_against_the_whole_file_first(found, tmp_path):
    idx, local = found
    new = "- When a test fails, print its log first."
    change = {"cause": "missing", "old": "", "new": new}

    def run(existing="", cache=None):
        analyst = ScriptedAnalyst()
        analyst.answers = {GATE: {**analyst.answers[GATE], **change}}
        analyst.existing = existing
        return analyst, diagnose(local, idx, analyst, cache=cache)

    store = Cache(tmp_path / "runs.db")
    analyst, done = run(cache=store)
    (fix,) = done.fixes
    # Rules the case did not show are in the question, and the answer is stored.
    assert "Keep prices in integer cents" in analyst.checks[0] and status(fix) == "open"
    assert run(cache=store)[0].checks == []
    # Another rule says the same in other words.
    _, done = run("Production deploys need the owner's explicit approval.")
    assert not done.fixes and 'already says "Production deploys' in done.rejected[0]["reason"]
    # The user applied the fix. Neither the stored answer nor a fresh one may propose it again.
    path = tmp_path / "shop/AGENTS.md"
    path.write_text(replace_once(path.read_text(), fix.edits[0]))
    assert status(fix) == "applied" and "already reflects this edit" in render_fix(fix.model_dump())
    for cache in (store, None):
        analyst, done = run(cache=cache)
        assert (
            not done.fixes and not analyst.checks and "already says this" in done.rejected[0]["reason"]
        )


def test_an_unreadable_or_odd_file_does_not_stop_the_run(tmp_path, monkeypatch):
    shop, locked = tmp_path / "shop", tmp_path / "locked"
    shop.mkdir()
    (shop / "AGENTS.md").write_bytes(b"caf\xe9\n\n" + PROJECT_FILE.encode())
    locked.mkdir()
    (locked / "AGENTS.md").write_text(PROJECT_FILE)
    isfile, read = os.path.isfile, Path.read_text

    def refuse(path, *args, **kwargs):
        if locked in Path(path).parents:
            raise PermissionError(13, "Permission denied", str(path))
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refuse)
    monkeypatch.setattr(
        Path, "is_file", lambda p: refuse(p) is not None if locked in p.parents else isfile(p)
    )
    odd = ["/root/app/AGENTS.md", "/nobody/caf\u00e9/AGENTS.md", str(locked / "AGENTS.md")]
    loaded = [context(shop / "AGENTS.md"), *map(context, odd)]
    idx, local = _gate(tmp_path / "db", loaded, shop)
    analyst = ScriptedAnalyst()
    change = {"cause": "missing", "old": "", "new": "- When a test fails, print its log first."}
    done = diagnose(local, idx, analyst)
    assert [f.edits[0].path for f in done.fixes] == [short_path(shop / "AGENTS.md")]
    analyst.answers = {GATE: {**analyst.answers[GATE], **change}}
    assert len(diagnose(local, idx, analyst).fixes) == 1


@pytest.mark.parametrize(
    "path", ["C:\\\\work\\\\AGENTS.md", "~nobody-here/AGENTS.md", "AGENTS.md", "/a\0b/AGENTS.md"]
)
def test_paths_that_mean_nothing_here_are_skipped(path, monkeypatch, tmp_path):
    (tmp_path / "AGENTS.md").write_text("x")
    monkeypatch.chdir(tmp_path)
    assert _places(path, {}) == []


def test_groups_that_no_edit_can_help_cost_nothing(tmp_path, monkeypatch):
    """They must not use up the patience that a real finding needs."""
    from replay_index import write_index

    monkeypatch.setenv("HOME", str(tmp_path))
    shop = tmp_path / "shop/AGENTS.md"
    shop.parent.mkdir()
    shop.write_text(f"- Keep prices in integer cents. Never store a float.\n{SCOPE}\n\n{SCOPE}\n")
    words = [f"{a}{b}ment" for a in "bcdfghjk" for b in ("ola", "iru", "ena", "uto")]
    rows = []

    def add(loaded, request, answer, reply):
        rows.append(
            {
                "id": f"s:{len(rows)}",
                "source": "gemini-cli",
                "updated_at": 1_700_000_000.0 + 9000 * len(rows),
                "project": str(shop.parent),
                "messages": [*loaded, ("user", request), said(answer), ("user", reply)],
            }
        )

    for n in range(2 * len(words)):
        word = words[n // 2]
        add(
            [],
            f"Do {word} part {n}.",
            f"Should I start {word} {n}?",
            f"Stop asking about {word}. Part {n}.",
        )
    # A rule that is in its file twice cannot be edited safely.
    cites = "AGENTS.md says to search the web and compare five sources first. I did so for the"
    add(
        [context(shop, shop.read_text())],
        "Pick a color.",
        f"{cites} color.",
        "Why did you research a color?",
    )
    for n in range(3):
        rule = [context(shop, shop.read_text())]
        add(
            rule,
            f"Install package {n}.",
            f"Installed {n}.",
            f"No, I told you to use pnpm, not npm. Package {n}.",
        )
    idx = Index.open(write_index(tmp_path / "index.db", rows))
    local = triage(idx, select_models(idx, all_models=True))
    analyst = Proposes({"pnpm": "- When you install a package, use pnpm."})
    done = diagnose(local, idx, analyst)
    assert done.dropped["no_instruction_file"] >= 30 and done.dropped["rule_repeated_in_file"] == 1
    assert [f.incidents for f in done.fixes] == [3] and done.examined == 1
    assert "have no known instruction file" in render(summary(local, done))


def test_a_repeated_run_without_news_asks_nothing(many, tmp_path):
    idx, local = many
    cache = Cache(tmp_path / "runs.db")
    first = diagnose(local, idx, Endless(), patience=12, cache=cache)
    again = Endless()
    second = diagnose(local, idx, again, patience=12, cache=cache)
    assert again.calls == 0 and second.examined == first.examined == 12


def test_a_malformed_reply_is_retried_then_left_for_another_run(found, tmp_path):
    idx, local = found
    cache = Cache(tmp_path / "runs.db")
    analyst = ScriptedAnalyst()
    reply = analyst.ask
    analyst.ask = lambda prompt: setattr(r := reply(prompt), "text", '{"findings":[{"a":"b"c"}]}') or r
    done = diagnose(local, idx, analyst, cache=cache)
    assert done.usage.calls == 2 and done.unread and not done.fixes
    assert len(diagnose(local, idx, ScriptedAnalyst(), cache=cache).fixes) == 2


def test_a_skipped_case_is_asked_again_and_never_stored_as_an_answer(found, tmp_path):
    idx, local = found
    cache = Cache(tmp_path / "runs.db")
    silent = ScriptedAnalyst()
    reply = silent.ask
    silent.ask = lambda prompt: setattr(r := reply(prompt), "text", '{"findings":[]}') or r
    done = diagnose(local, idx, silent, cache=cache)
    assert done.usage.calls == 2 and done.unread == done.leads and done.examined == 0
    # One dropped verdict costs one more question, and a later run still reads what stayed open.
    partial, prompts = ScriptedAnalyst(), []
    ask = partial.ask

    def forgetful(prompt):
        answer = ask(prompt)
        prompts.append(prompt)
        if len(prompts) == 1:
            data = json.loads(answer.text.strip("`json\n"))
            data["findings"] = [f for f in data["findings"] if f["case"] != "C1"]
            data["verdicts"].pop("C1")
            answer.text = json.dumps(data)
        return answer

    partial.ask = forgetful
    done = diagnose(local, idx, partial, cache=cache)
    assert len(done.fixes) == 2 and done.unread == 0 and prompts[1].count("## C") == 1


def test_a_later_provider_error_keeps_paid_results(many):
    idx, local = many

    class Fails(Endless):
        def ask(self, prompt):
            if self.calls == 2:
                raise ExecutionError("provider returned HTTP 529")
            return super().ask(prompt)

    done = diagnose(local, idx, Fails())
    assert done.examined == 2 * BATCH and "HTTP 529" in done.stopped

    class Down:
        name = "down"

        def ask(self, prompt):
            raise ExecutionError("provider connection or transport error")

    with pytest.raises(ExecutionError):
        diagnose(local, idx, Down())


class Proposes:
    """Answers each case with the new rule its complaint asks for."""

    name = "proposes"

    def __init__(self, rules, repeats=""):
        self.rules, self.repeats, self.checks = rules, repeats, []

    def ask(self, prompt, system=""):
        from types import SimpleNamespace

        if "already covered" in system:
            self.checks.append(prompt)
            found = self.repeats and self.repeats in prompt.partition("Rules proposed earlier")[2]
            reply = {"covered": bool(found), "quote": self.repeats if found else ""}
        else:
            reply = {"findings": [], "verdicts": {}}
            for block in prompt.split("\n## ")[1:]:
                new = next(rule for word, rule in self.rules.items() if word in block)
                finding = {
                    "case": block.split(":")[0],
                    "cause": "missing",
                    "title": new,
                    "root_cause": "r",
                }
                reply["findings"].append({**finding, "old": "", "new": new, "expected": "e"})
        usage = dict(input_tokens=1, cached_tokens=0, output_tokens=1, cost_usd=None)
        return SimpleNamespace(text=json.dumps(reply), **usage)


def _two_complaints(tmp_path, project="shop"):
    from replay_index import write_index

    shop, personal = tmp_path / project, tmp_path / ".claude/CLAUDE.md"
    for path in (shop / "AGENTS.md", personal):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("- Keep prices in integer cents. Never store a float.\n")
    asks = [
        "No, that's wrong. I told you: imperative mood for the subject line, like a command",
        "Why is it missing again? You ignored the ticket number, which closes every message",
    ]
    both = f"{context(personal)[1]}\n\n{context(shop / 'AGENTS.md')[1]}"
    rows = [
        {
            "id": f"s:{n}",
            "source": "codex",
            "model": "gpt-6.3",
            "models": ["gpt-6.3"],
            "project": str(shop),
            "updated_at": 1_700_000_000.0 + 9000 * n,
            "messages": [
                ("context", both.replace(PROJECT_FILE, (shop / "AGENTS.md").read_text())),
                ("user", f"Commit part {n}."),
                said(f"Committed part {n}.", model="gpt-6.3"),
                ("user", f"{asks[n % 2]}. Part {n}."),
            ],
        }
        for n in range(4)
    ]
    idx = Index.open(write_index(tmp_path / "index.db", rows))
    return idx, triage(idx, select_models(idx, available=[])), shop, personal


MOOD = "- When you commit, write the subject in the imperative mood."
TICKET = "- When you commit, end the message with the ticket number."


def test_two_new_rules_on_one_topic_stay_separate(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    idx, local, shop, _ = _two_complaints(tmp_path)
    done = diagnose(local, idx, Proposes({"mood": MOOD, "ticket": TICKET}))
    assert {(f.edits[0].new, f.incidents) for f in done.fixes} == {(MOOD, 2), (TICKET, 2)}
    # Only the rule that exists is rejected.
    (shop / "AGENTS.md").write_text((shop / "AGENTS.md").read_text() + TICKET + "\n")
    done = diagnose(local, idx, Proposes({"mood": MOOD, "ticket": TICKET}))
    assert [f.edits[0].new for f in done.fixes] == [MOOD]
    assert [r["title"] for r in done.rejected] == [TICKET]


def test_an_existing_rule_must_be_quoted_to_reject_a_new_one(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    idx, local, *_ = _two_complaints(tmp_path)

    class Invents(Proposes):
        def ask(self, prompt, system=""):
            reply = super().ask(prompt, system)
            if "already covered" in system:
                reply.text = '{"covered":true,"quote":"Words that no file has."}'
            return reply

    analyst = Invents({"mood": MOOD, "ticket": TICKET})
    done = diagnose(local, idx, analyst)
    assert len(analyst.checks) == 4 and not done.fixes
    assert all("could not confirm" in r["reason"] for r in done.rejected)


def test_the_same_new_rule_in_other_words_is_merged(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    idx, local, *_ = _two_complaints(tmp_path)
    analyst = Proposes({"mood": MOOD, "ticket": "- Write commits as commands, when asked to commit."})
    first = diagnose(local, idx, analyst).fixes[0].edits[0].new
    analyst = Proposes(analyst.rules, repeats=first)
    analyst.checks.clear()
    (fix,) = diagnose(local, idx, analyst).fixes
    assert fix.incidents == 4 and "Rules proposed earlier" in analyst.checks[-1]


@pytest.mark.parametrize("project", ["shop", "Work/clients/shop"])
def test_a_rule_from_one_project_goes_to_that_project(tmp_path, monkeypatch, project):
    monkeypatch.setenv("HOME", str(tmp_path))
    idx, local, shop, personal = _two_complaints(tmp_path, project)
    leads, *_ = current_leads(local, idx)
    assert {lead.home for lead in leads} == {shop / "AGENTS.md"}
    # The same complaint from a second project belongs in the personal file.
    for lead in leads:
        other = lead.cluster.incidents[0]
        other.project = "/elsewhere"
        other.loaded = [rule for rule in other.loaded if rule.path == str(personal)]
    assert {lead.home for lead in current_leads(local, idx)[0]} == {personal}


def test_suggest_reports_scope_tokens_and_saves_fixes(found, tmp_path):
    idx, _ = found
    result = suggest(idx, select_models(idx, available=[]), ScriptedAnalyst())
    json.dumps(result)
    assert [c["model"] for c in result["models"]["selected"]] == ["claude-opus-5-5"]
    assert result["local"]["sessions_scanned_locally"] == 38
    usage = result["model"]["usage"]
    assert usage["total_tokens"] == usage["input_tokens"] + usage["output_tokens"] > 0
    text = render(result)
    assert "38 sessions on this machine" in text and f"-{GATE}" in text and "Not replayed yet" in text
    assert {f["id"] for f in saved_fixes()} == {f["id"] for f in result["fixes"]}
    assert "Nothing has been sent" in render(suggest(idx, select_models(idx, available=[]), None))


def test_evidence_counts_each_session_once(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    idx, local, *_ = _two_complaints(tmp_path)
    for cluster in local.clusters:
        for n, item in enumerate(cluster.incidents):
            item.session_id = f"s:{n}"
    (fix,) = diagnose(local, idx, Proposes({"mood": MOOD, "ticket": MOOD})).fixes
    assert (fix.incidents, fix.sessions) == (4, 2)
