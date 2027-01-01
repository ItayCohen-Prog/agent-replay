from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_replay.fixes import Edit, Fix, apply_fix, load_fix, problems, render_diff, status

RULE = "- Ask the user before every deploy."


def fix(old=RULE, new="", cause="instruction", path="~/work/shop/AGENTS.md"):
    return Fix(
        title="t", cause=cause, root_cause="r", expected="e", edits=[Edit(path=path, old=old, new=new)]
    )


@pytest.mark.parametrize(
    "good",
    [
        fix(new="- Ask the user before a production deploy. A request to ship covers staging."),
        fix(new=""),
        fix(new=RULE + " A task that names the deploy counts as that approval."),
        fix(old="", new="- When a test fails twice, print its log before editing.", cause="missing"),
    ],
)
def test_edits_to_the_cause_are_accepted(good):
    assert problems(good) == []


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (fix(new=RULE.replace("the user", "the  user")), "does not change"),
        (fix(old="", new="- Do not ask when the user said to ship."), "leaves the rule"),
        (fix(new=RULE + " This rule matters a lot to everyone here."), "keeps the causal rule"),
        (fix(new="- Be careful with deploys."), "nobody can check"),
        (fix(new="- Remember to ask before a production deploy."), "nobody can check"),
        (fix(new="- Deploy to staging. Use good judgment."), "nobody can check"),
        (fix(old="", new="- Be nice.", cause="missing"), "no trigger"),
        (
            fix(new="- Ask before a production deploy. " + "More detail about it here. " * 40),
            "more text",
        ),
    ],
)
def test_surface_level_fixes_are_rejected(bad, reason):
    assert reason in "; ".join(problems(bad))


def test_vague_words_already_in_the_rule_do_not_block_its_fix():
    old = "- Make sure to ask the user before every deploy."
    assert (
        problems(fix(old=old, new="- Make sure to ask the user before a production deploy only.")) == []
    )


def test_apply_changes_only_the_matching_copy():
    files = {"AGENTS.md": f"# Shop\n\n{RULE}\n", "docs/AGENTS.md": "other"}
    home = {".agents/AGENTS.md": f"# Me\n\n{RULE}\n"}
    project, personal = apply_fix(fix(new="- Ask before production."), files, home)
    assert "production" in project["AGENTS.md"] and personal == home and RULE in files["AGENTS.md"]
    project, personal = apply_fix(fix(path="~/.agents/AGENTS.md"), files, home)
    assert personal == {".agents/AGENTS.md": "# Me\n\n"} and project == files
    _, personal = apply_fix(
        fix(old="", new="- When asked twice, stop.", cause="missing", path="~/.agents/AGENTS.md"),
        files,
        home,
    )
    assert personal[".agents/AGENTS.md"].endswith(f"{RULE}\n\n- When asked twice, stop.\n")


def test_a_linked_file_is_changed_under_the_name_the_task_uses(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared/rules.md").write_text(RULE)
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/CLAUDE.md").symlink_to(tmp_path / "shared/rules.md")
    added = fix(old="", new="- When asked twice, stop.", cause="missing", path="~/shared/rules.md")
    _, home = apply_fix(added, {}, {".claude/CLAUDE.md": RULE})
    assert home[".claude/CLAUDE.md"].endswith("- When asked twice, stop.\n")
    # Inside a repository only the text can show that AGENTS.md links to CLAUDE.md.
    files, _ = apply_fix(fix(), {"CLAUDE.md": RULE, "README.md": RULE}, {})
    assert RULE not in files["CLAUDE.md"] and files["README.md"] == RULE


def test_apply_refuses_missing_or_ambiguous_text():
    with pytest.raises(ValueError, match="does not include"):
        apply_fix(fix(), {"README.md": RULE}, {})
    with pytest.raises(ValueError, match="exactly once"):
        apply_fix(fix(), {"AGENTS.md": RULE + "\n" + RULE}, {})


def test_diff_and_files_round_trip(tmp_path):
    path = tmp_path / "AGENTS.md"
    path.write_text(f"# Shop\n\n{RULE}\n- Keep cents.\n")
    good = fix(new="- Ask before a production deploy.", path=str(path))
    diff = render_diff(good)
    assert f"-{RULE}\n+- Ask before a production deploy.\n" in diff and " - Keep cents." in diff
    assert path.read_text().count(RULE) == 1
    saved = tmp_path / "fix.json"
    saved.write_text(good.model_dump_json())
    assert load_fix(saved) == good and load_fix(saved).id == good.id
    saved.write_text(fix(new="- Be careful.").model_dump_json())
    with pytest.raises(ValueError, match="nobody can check"):
        load_fix(saved)
    with pytest.raises(ValidationError):
        Fix.model_validate({**good.model_dump(), "command": "rm"})


def test_two_names_for_one_file_change_together():
    """Otherwise the client reads the old wording next to the new one."""
    text = "# Rules\n\n- Ask before every merge.\n"
    fix = Fix(
        title="Narrow it",
        cause="instruction",
        root_cause="The rule covers merges the user asked for.",
        expected="It merges when told to.",
        edits=[
            Edit(path=path, old="before every merge", new="before a merge nobody asked for")
            for path in ("~/.codex/AGENTS.md", "~/.claude/CLAUDE.md")
        ],
    )
    home = {".codex/AGENTS.md": text, ".claude/CLAUDE.md": text, "notes.md": text}
    _, after = apply_fix(fix, {}, home)
    assert "nobody asked for" in after[".codex/AGENTS.md"]
    assert after[".codex/AGENTS.md"] == after[".claude/CLAUDE.md"]
    assert after["notes.md"] == text


def test_a_personal_file_is_not_confused_with_the_project_one():
    files, home = {".claude/CLAUDE.md": "# Shop\n"}, {".claude/CLAUDE.md": "# Me\n"}
    added = dict(old="", new="- When asked twice, stop.", cause="missing")
    project, personal = apply_fix(fix(path="~/.claude/CLAUDE.md", **added), files, home)
    assert project == files and "asked twice" in personal[".claude/CLAUDE.md"]
    path = str(Path.home() / ".claude/CLAUDE.md")
    assert apply_fix(fix(path=path, **added), files, home)[0] == files
    project, personal = apply_fix(fix(path="~/shop/.claude/CLAUDE.md", **added), files, home)
    assert "asked twice" in project[".claude/CLAUDE.md"] and personal == home


TWO = "Ask the user before every test run. Ask the user before every merge."


@pytest.mark.parametrize(
    ("old", "new", "before", "after"),
    [
        (TWO, "Ask the user before every merge.", TWO, "Ask the user before every merge."),
        (
            "Keep it.",
            "Keep it, unless the user says so.",
            "Keep it.",
            "Keep it, unless the user says so.",
        ),
        (TWO, "", f"{TWO}\n\nOther.", "Other."),
        ("", "When asked, stop.", "Other.", "Other.\n\nWhen asked, stop."),
        ("Old words.", "New words.", "Old words.", "New words."),
    ],
)
def test_status_follows_the_file(tmp_path, old, new, before, after):
    path = tmp_path / "AGENTS.md"
    cause = "instruction" if old else "missing"
    change = fix(old=old, new=new, cause=cause, path=str(path))
    assert status(change) == "file not found"
    path.write_text(before)
    assert status(change) == "open"
    path.write_text(after)
    assert status(change) == "applied"
    path.write_text("Something else.")
    assert status(change) == ("applied" if old and not new else "changed" if old else "open")
