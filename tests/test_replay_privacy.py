"""Guardrails: fixtures stay synthetic, and replay never writes the index."""

import pytest
from replay_index import FIXTURE_SESSIONS, write_index

from agent_replay.index import Index, mask
from agent_replay.mining import mine_index


def test_fixture_ids_are_marked_synthetic():
    for sess in FIXTURE_SESSIONS:
        assert "fixture" in sess["id"]
        blob = " ".join(m[1] if isinstance(m, tuple) else m["text"] for m in sess["messages"])
        assert "BEGIN " not in blob  # no private-key material
        assert "@" not in blob or "fixture" in sess["id"]


def test_index_open_is_read_only(tmp_path):
    db = write_index(tmp_path / "index.db", FIXTURE_SESSIONS)
    idx = Index.open(db)
    mine_index(idx)
    # A write through the replay handle must fail; the collector owns writes.
    try:
        idx.conn.execute("INSERT INTO meta(key, value) VALUES ('x', 'y')")
    except Exception:
        return
    raise AssertionError("replay index connection allowed a write")


def test_passwords_in_addresses_are_masked():
    text = mask("postgres://bob:canary@db/x, redis://:canary@host:6379 and https://host:8080/a@b")
    assert "canary" not in text and "postgres://bob:[redacted]@db/x" in text
    assert "https://host:8080/a@b" in text


def test_mask_before_clipping_and_search_returns_only_metadata(tmp_path):
    import pytest

    from agent_replay.mining import mine_session
    from agent_replay.report import render_report

    db = write_index(
        tmp_path / "index.db",
        [
            *FIXTURE_SESSIONS,
            {
                "id": "fixture-private",
                "source": "cursor",
                "title": "token=hiddenValue",
                "messages": [
                    ("user", "pineapple secret text"),
                    ("tool_result", 'Error: {"api_key":"hiddenValue"} Bearer hiddenValue'),
                ],
            },
        ],
    )
    idx = Index.open(db)
    with pytest.raises(KeyError):
        mine_session(idx, "claude:fixture-hidden")
    assert "hiddenValue" not in render_report(mine_index(idx))
    items = idx.search_sessions("pineapple")
    assert len(items) == 1 and "pineapple" not in str(items) and "hiddenValue" not in str(items)
    assert idx.search_sessions("Hidden mirror") == []


@pytest.mark.parametrize(
    "text",
    [
        "SECRET_KEY=canary99",
        "STRIPE_SECRET_KEY=sk_live_canary99abcdefgh",
        "DB_PASS=canary99",
        "OPENAI_KEY=canary99",
        "pass: canary99",
        "accessToken: canary99",
        "api key: canary99",
        "deploy --token canary99 now",
        "deploy --api-key=canary99",
        "curl -u bob:canary99 https://x",
        'sent {\\"password\\": \\"canary99\\"}',
        '{"password": "two canary99 words"}',
        "password: `canary99`",
        "Cookie: session=canary99",
        "token => 'canary99'",
        "the api key is canary99x",
        "The password for prod is canary99",
        "the token for the staging server was canary99",
        "AccountKey=canary99",
        "pw: canary99",
        "redis-cli -h db -a canary99 ping",
        "mysql -u root -pcanary99 shop",
        "https://files.example/a.zip?expires=1&sig=canary99",
        "https://hooks.slack.com/services/T0/B0/canary99",
        "log in as bob@shop.example canary99",
        "bob@shop.example\ncanary99\nthen open settings",
        "bob@shop.example / `canary99`",
        "bob@shop.example:canary99",
        "bob+test@mail.shop.example, canary99.",
        'login("bob@shop.example", "canary99!")',
        "sign in with bob@shop.example and canary99",
        "bob@shop.example    canary99",
        "[bob@shop.example canary99]",
        "**bob@shop.example** **canary99**",
        "bob@shop.example=canary99",
        "bob@shop.example canary99-",
        "bob@shop.example $Canary99",
        'bob@shop.example "canary99 canary99"',
        'bob@shop.example "Winter2024 canary99"',
        "bob@shop.example canary99.2024",
        "bob@shop.example correct.canary99.9",
        "password: bob@shop.example canary99",
        "password for bob@shop.example is canary99",
        "bob@shop.example,canary99,admin",
        "bob@shop.example canary99;admin",
        'bob@shop.example "open canary99"',
        'bob@shop.example "canary99 horse 9"',
        "bob@shop.example “canary99”",
        "bob@shop.example $canary99",
        "credentials: bob@shop.example canary99",
        "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8@shop.example canary99",
        r"{\"stdout\":\"login bob@shop.example canary99\"}",
        r'{"text":"bob@shop.example\ncanary99\nthen open settings"}',
        r"[\"bob@shop.example\", \"canary99\"]",
    ],
)
def test_common_secret_names_are_masked(text):
    assert "canary99" not in mask(text).lower()


@pytest.mark.parametrize(
    "text",
    [
        "max_tokens=4096",
        "API key: never print it in a reply",
        "Password: ask the user for it",
        "tokens: 5000",
        "3 passed, 1 failed",
        "access key rotation happens in 2027",
        "bypass: true",
        "primary_key=id",
        "https://x/y?page=2&monkey=1",
        "mysql -P 3306 -p shop",
        "docker run -u 1000:1000 app",
        "The password field is required",
        "0b7c1a52-1f0c-4c11-9a51-aaaaaaaaaaaa",
        "test_the_client_reads_rules_after_switching_models",
        "mail bob@shop.example tomorrow about the release",
        "bob@shop.example 2027-01-02 fixed the header",
        "bob@shop.example 1a2b3c4d Fix the header",
        "a1@shop.example, b2@shop.example",
        "git@github.com:shop/repo2.git",
        "https://x/bob@shop.example/page12.html",
        "bob@shop.example report2.pdf",
        "bob@shop.example v1.2.3 is out",
        'send("bob@shop.example", settings.retry2)',
        '{"to":"bob@shop.example","note":"Fixed 3 bugs in the header"}',
        '{"email":"bob@shop.example","displayName":"Bob 2"}',
    ],
)
def test_ordinary_text_survives_masking(text):
    assert mask(text) == text
