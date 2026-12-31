"""These tests require a pre-pulled Python image. CI explicitly enables them."""

import os
import subprocess

import pytest

from agent_replay.sandbox import ExecutionError, Sandbox

pytestmark = pytest.mark.skipif(
    not os.getenv("REPLAY_TEST_ENGINE"), reason="set REPLAY_TEST_ENGINE to run OCI tests"
)


def test_boundary_and_clean_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("REPLAY_FIXTURE_SECRET", "do not forward")
    sandbox = Sandbox(os.environ["REPLAY_TEST_ENGINE"])
    code = """
import os,socket
assert os.getuid()!=0 and 'REPLAY_FIXTURE_SECRET' not in os.environ
assert [name for _,name in socket.if_nameindex()] == ['lo']
assert os.listdir('.')==['hello']
assert open('hello').read()=='world'
open('private','w').write('one trial only')
print('ok')
"""
    for _ in range(2):
        assert sandbox.run(role="solver", code=code, files={"hello": "world"}, prompt="go") == b"ok\n"


def test_limits_and_teardown():
    engine = os.environ["REPLAY_TEST_ENGINE"]
    sandbox = Sandbox(engine, timeout=3)

    def containers():
        return set(
            subprocess.check_output(
                [engine, "ps", "--filter", "name=agent-replay-", "--format", "{{.Names}}"]
            ).splitlines()
        )

    before = containers()
    for code, error in (
        ("while True: pass", TimeoutError),
        ("print('X'*3000000)", ExecutionError),
        ("raise RuntimeError('private')", ExecutionError),
    ):
        with pytest.raises(error) as outcome:
            sandbox.run(role="solver", code=code, files={}, prompt="go")
        assert "private" not in str(outcome.value)
        assert not containers() - before
