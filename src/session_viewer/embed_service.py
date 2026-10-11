"""On-demand llama.cpp embedding server.

Both the collector and the web server need embeddings, but the GPU should only hold the
model while it is in use. Whichever process needs it first starts this supervisor
(``python -m session_viewer.embed_service``). It takes an exclusive lock, runs
``llama-server`` and stops it (and itself) once no client has touched the ``last-used``
file for ``idle_shutdown_seconds``.
"""

from __future__ import annotations

import fcntl
import glob
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .config import Config, load_config

LOCK_NAME = "embed-service.lock"
UNIT = "session-viewer-embed"
TOUCH_NAME = "embed-service.last-used"


def _paths(cfg: Config) -> tuple[Path, Path]:
    run = cfg.data_dir / "run"
    run.mkdir(parents=True, exist_ok=True)
    return run / LOCK_NAME, run / TOUCH_NAME


def find_llama_server(cfg: Config) -> tuple[Path, str] | None:
    """Return (llama-server path, LD_LIBRARY_PATH) for the newest bundled build."""
    builds = sorted(glob.glob(str(cfg.runtime_dir / "llama.cpp" / "llama-b*" / "llama-server")))
    if not builds:
        return None
    exe = Path(builds[-1])
    libs = [str(exe.parent)] + sorted(glob.glob(str(cfg.runtime_dir / "llama.cpp" / "cudart-*")))
    return exe, ":".join(libs)


def base_url(cfg: Config) -> str:
    return f"http://127.0.0.1:{cfg.embedding.local_port}"


def healthy(cfg: Config, timeout: float = 1.0) -> bool:
    try:
        return httpx.get(base_url(cfg) + "/health", timeout=timeout).status_code == 200
    except httpx.HTTPError:
        return False


def touch(cfg: Config) -> None:
    _, t = _paths(cfg)
    t.touch()


def _spawn(cfg: Config) -> None:
    """Start the supervisor in its own systemd scope when possible.

    The model server holds ~2.4 GB of host memory (CUDA runtime + weights) while it runs.
    Starting it as a transient user unit keeps that out of the collector's and web
    server's cgroups and memory limits; it exits by itself when idle.
    """
    cmd = [sys.executable, "-m", "session_viewer.embed_service"]
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    if shutil.which("systemd-run") and os.environ.get("XDG_RUNTIME_DIR"):
        r = subprocess.run(
            ["systemd-run", "--user", "--quiet", "--collect", f"--unit={UNIT}",
             "--property=Nice=5", "--property=MemoryHigh=4G", "--property=MemoryMax=6G",
             "--setenv=PYTHONUNBUFFERED=1",
             *([f"--setenv=SESSION_VIEWER_CONFIG={os.environ['SESSION_VIEWER_CONFIG']}"]
               if os.environ.get("SESSION_VIEWER_CONFIG") else []),
             *cmd],
            stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=20,
        )
        if r.returncode == 0 or b"already" in r.stderr:
            return
    subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=open(cfg.data_dir / "run" / "embed-service.log", "ab"),
        start_new_session=True, env=env,
    )


def ensure_running(cfg: Config, wait: float = 60.0) -> bool:
    """Start the supervisor if needed and wait until the server answers."""
    touch(cfg)
    if healthy(cfg):
        return True
    lock, _ = _paths(cfg)
    # If nobody holds the lock, start a detached supervisor.
    with open(lock, "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh, fcntl.LOCK_UN)
            _spawn(cfg)
        except BlockingIOError:
            pass  # already starting or running
    deadline = time.time() + wait
    while time.time() < deadline:
        if healthy(cfg):
            touch(cfg)
            return True
        time.sleep(0.5)
    return False


def serve(cfg: Config) -> int:
    lock, touch_file = _paths(cfg)
    fh = open(lock, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0  # another supervisor owns the server
    found = find_llama_server(cfg)
    model = cfg.models_dir / cfg.embedding.local_model_file
    if found is None or not model.exists():
        print(f"llama-server or model missing (run `session-viewer setup`): {found} {model}", file=sys.stderr)
        return 2
    exe, libs = found
    ctx = cfg.embedding.max_input_tokens * 2
    cmd = [
        str(exe), "-m", str(model), "--embedding", "--pooling", "last",
        "-ngl", "99", "-c", str(ctx), "--parallel", "2",
        "-b", str(cfg.embedding.max_input_tokens), "-ub", str(cfg.embedding.max_input_tokens),
        "-fa", "on", "--host", "127.0.0.1", "--port", str(cfg.embedding.local_port),
        "--no-webui", "-lv", "1",
    ]
    env = {**os.environ, "LD_LIBRARY_PATH": libs}
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=sys.stderr, preexec_fn=lambda: os.nice(5))
    stopping = False

    def _stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    touch_file.touch()
    try:
        while not stopping and proc.poll() is None:
            time.sleep(2)
            idle = time.time() - touch_file.stat().st_mtime
            if idle > cfg.embedding.idle_shutdown_seconds:
                break
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(serve(load_config()))
