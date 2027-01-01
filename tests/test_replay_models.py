import json

import pytest
from replay_index import write_index

from agent_replay.index import Index
from agent_replay.models import canonical, family, select_models, version

DAY = 86_400


def index(tmp_path, *sessions):
    rows = [
        {
            "id": f"s{i}",
            "source": "codex",
            "model": model,
            "messages": [("user", "Do it.")] * n,
            "updated_at": 1_700_000_000.0 - age * DAY,
            "started_at": 1_700_000_000.0 - age * DAY,
        }
        for i, (model, n, age) in enumerate(sessions)
    ]
    return Index.open(write_index(tmp_path / "index.db", rows))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("claude-opus-5-5-20261014", ("claude-opus-5-5", "claude", (5, 5))),
        ("claude-opus-5-6[1m]", ("claude-opus-5-6", "claude", (5, 6))),
        ("anthropic/claude-4.6-opus-high", ("claude-opus-4-6", "claude", (4, 6))),
        ("claude-opus-5.6", ("claude-opus-5-6", "claude", (5, 6))),
        ("us.anthropic.claude-opus-4-6-v1:0", ("claude-opus-4-6", "claude", (4, 6))),
        ("global.anthropic.claude-opus-5-5-20261001-v1:0", ("claude-opus-5-5", "claude", (5, 5))),
        ("claude-3-5-sonnet-20241022", ("claude-sonnet-3-5", "claude", (3, 5))),
        ("gpt-5-5", ("gpt-5.5", "gpt", (5, 5))),
        ("gpt-4-32k", ("gpt-4-32k", "gpt", (4, 0))),
        ("gpt-4o-mini", ("gpt-4o-mini", "gpt", (4, 0))),
        ("gpt-oss:20b", ("gpt-oss:20b", "gpt-oss", ())),
        ("gpt-oss-120b", ("gpt-oss-120b", "gpt-oss", ())),
        ("qwen3-32b", ("qwen3-32b", "qwen", (3, 0))),
        ("qwen2.5-coder:7b", ("qwen2.5-coder:7b", "qwen", (2, 5))),
        ("llama-v3p1-70b", ("llama-v3p1-70b", "llama", (3, 1))),
        ("mixtral-8x7b", ("mixtral-8x7b", "mixtral", ())),
        ("gpt-6.1-codex-high-fast", ("gpt-6.1-codex", "gpt", (6, 1))),
        ("gpt-5.1-codex-max", ("gpt-5.1-codex-max", "gpt", (5, 1))),
        ("grok-4-fast", ("grok-4-fast", "grok", (4, 0))),
        ("grok-4.7-high-fast", ("grok-4.7", "grok", (4, 7))),
        ("o3", ("o3", "gpt", (3, 0))),
        ("gemini-3-flash-preview", ("gemini-3-flash-preview", "gemini", (3, 0))),
        ("composer-2", ("composer-2", "composer", (2, 0))),
    ],
)
def test_names_are_compared_without_dates_context_or_effort(name, expected):
    assert (canonical(name), family(name), version(name)) == expected


def test_each_family_keeps_its_most_used_and_newest_model(tmp_path):
    idx = index(
        tmp_path,
        ("claude-opus-5-5", 90, 5),
        ("claude-opus-5-5-20261014", 10, 5),
        ("claude-opus-5-6", 8, 1),
        ("claude-sonnet-4-5", 95, 300),
        ("gpt-6.3-astra", 50, 2),
        ("gpt-5.5", 60, 200),
        ("gemini-3-flash-preview", 3, 400),
        ("default", 4, 1),
    )
    chosen = select_models(idx, available=[])
    assert {c.model: c.reasons for c in chosen.choices} == {
        "claude-opus-5-5": ["most used recently"],
        "claude-opus-5-6": ["newest in family"],
        "gpt-6.3-astra": ["most used recently", "newest in family"],
        "gemini-3-flash-preview": ["most used recently", "newest in family"],
    }
    assert set(chosen.other_models) == {"claude-sonnet-4-5", "gpt-5.5", "default"}
    assert chosen.includes("claude-opus-5-5-20261014") and not chosen.includes(None)
    assert next(c for c in chosen.choices if c.model == "claude-opus-5-5").sessions == 2


def test_sizes_and_spellings_do_not_hide_the_newest_release(tmp_path):
    idx = index(
        tmp_path,
        ("gpt-6.1", 50, 3),
        ("gpt-6.3", 5, 1),
        ("gpt-oss:20b", 2, 200),
        ("claude-opus-5-5", 50, 3),
        ("claude-opus-5-6", 9, 2),
        ("claude-5.6-opus-high", 1, 1),
    )
    chosen = {c.model: (c.sessions, c.reasons) for c in select_models(idx, available=[]).choices}
    assert chosen["gpt-6.3"] == (1, ["newest in family"])
    assert chosen["claude-opus-5-6"] == (2, ["newest in family"])
    assert set(chosen) == {"gpt-6.1", "gpt-6.3", "gpt-oss:20b", "claude-opus-5-5", "claude-opus-5-6"}


def test_a_model_the_account_can_use_counts_before_its_first_session(tmp_path, monkeypatch):
    listed = [{"slug": "gpt-6.4", "visibility": "list"}, {"slug": "gpt-9-secret", "visibility": "hide"}]
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": listed}))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    chosen = select_models(index(tmp_path, ("gpt-6.3", 5, 1)))
    assert {c.model: c.sessions for c in chosen.choices} == {"gpt-6.3": 1, "gpt-6.4": 0}


def test_overrides_and_reporting(tmp_path):
    idx = index(tmp_path, ("claude-opus-5-5", 9, 1), ("claude-opus-4-1", 2, 90), (None, 1, 1))
    default = select_models(idx, available=[])
    assert [r["id"] for r in idx.visible_sessions(selection=default)] == ["s0"]
    assert default.sessions_excluded == 2
    text = "\n".join(default.lines())
    assert "most used recently and newest in family" in text
    assert "Skipped 2 sessions" in text and "--all-models" in text
    old = select_models(idx, use=["claude-opus-4-1-20250805"])
    assert [r["id"] for r in idx.visible_sessions(selection=old)] == ["s1"]
    typo = select_models(idx, use=["opus-5-5"])
    assert "did you mean claude-opus-5-5?" in "\n".join(typo.lines())
    every = select_models(idx, all_models=True)
    assert len(idx.visible_sessions(selection=every)) == 3 and every.sessions_excluded == 0


def test_limit_applies_after_the_model_filter(tmp_path):
    idx = index(tmp_path, ("claude-opus-4-1", 1, 0), ("claude-opus-5-5", 9, 1))
    chosen = select_models(idx, available=[])
    assert [r["id"] for r in idx.visible_sessions(limit=1, selection=chosen)] == ["s1"]


def test_an_index_without_model_labels_is_not_filtered(tmp_path):
    idx = index(tmp_path, (None, 1, 0))
    chosen = select_models(idx, available=["gpt-6.3"])
    assert len(idx.visible_sessions(selection=chosen)) == 1
    assert "the index names none" in chosen.lines()[0]


def test_families_without_version_numbers_keep_their_most_used_name(tmp_path):
    chosen = select_models(index(tmp_path, ("local-code", 3, 1), ("local-chat", 9, 1)), available=[])
    assert "local-chat" in chosen.names


def test_a_model_used_only_after_a_switch_can_be_the_newest(tmp_path):
    row = {"source": "claude", "messages": [("user", "Do it.")], "model": "claude-opus-5-5"}
    both = ["claude-opus-5-5", "claude-opus-5-6", "<synthetic>"]
    idx = Index.open(write_index(tmp_path / "index.db", [{**row, "id": "s", "models": both}]))
    chosen = {c.model: c.reasons for c in select_models(idx, available=[]).choices}
    assert chosen == {
        "claude-opus-5-5": ["most used recently"],
        "claude-opus-5-6": ["newest in family"],
    }
