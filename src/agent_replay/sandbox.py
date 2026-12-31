"""OCI execution with a local image, a bounded pipe and no host workspace mount."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
import tempfile
import time
import uuid

from .evals import MAX_BYTES

DEFAULT_IMAGE = "docker.io/library/python:3.13-slim-bookworm"


class ExecutionError(RuntimeError):
    pass


class Sandbox:
    def __init__(self, engine: str | None = None, image: str = DEFAULT_IMAGE, timeout: int = 30):
        self.engine = engine or ("podman" if shutil.which("podman") else "docker")
        if self.engine not in ("podman", "docker") or not shutil.which(self.engine):
            raise ValueError("install Podman or Docker for executable tasks")
        if not 1 <= timeout <= 600 or image.startswith("-"):
            raise ValueError("invalid timeout or image")
        self.timeout = timeout
        inspected = subprocess.run(
            [self.engine, "image", "inspect", "--format", "{{.Id}}", image],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.image = inspected.stdout.strip().removeprefix("sha256:")
        if inspected.returncode or not re.fullmatch("[a-f0-9]{64}", self.image):
            raise ValueError(
                f"cannot resolve local image. Check the runtime and run '{self.engine} pull {image}'"
            )

    def run(self, **request) -> bytes:
        name = "agent-replay-" + uuid.uuid4().hex
        command = [
            self.engine,
            "run",
            "--name",
            name,
            "--rm",
            "-i",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--user=65534:65534",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=48",
            "--cpus=1",
            "--memory=256m",
            "--memory-swap=256m",
            "--workdir=/work",
            "--tmpfs=/work:rw,nosuid,nodev,size=32m,mode=1777",
            "--tmpfs=/tmp:rw,nosuid,nodev,size=16m,mode=1777",
            "--log-driver=none",
            *(["--http-proxy=false"] if self.engine == "podman" else []),
            "--entrypoint=python3",
            self.image,
            "-I",
            "-B",
            "-c",
            Path(__file__).with_name("worker.py").read_text(),
        ]
        # A private input file avoids a deadlock if the runtime stalls before reading stdin.
        with tempfile.TemporaryFile() as stdin:
            stdin.write(json.dumps(request, ensure_ascii=False).encode())
            stdin.seek(0)
            with subprocess.Popen(
                command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            ) as proc:
                try:
                    return self._collect(proc)
                except BaseException:
                    # Killing the CLI alone can leave a container running in the daemon.
                    proc.kill()
                    subprocess.run([self.engine, "kill", name], capture_output=True, timeout=10)
                    raise

    def _collect(self, proc) -> bytes:
        deadline = time.monotonic() + self.timeout
        output = bytearray()
        received = 0
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            selector.register(proc.stderr, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("container exceeded wall time")
                for key, _ in selector.select(remaining):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fd)
                        continue
                    received += len(chunk)
                    if received > MAX_BYTES:
                        raise ExecutionError("container output exceeded 2 MiB")
                    if key.fileobj is proc.stdout:
                        output.extend(chunk)
        try:
            status = proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise TimeoutError("container exceeded wall time") from None
        if status:
            raise ExecutionError(f"container exited {status}. Check the runtime, image and Python code")
        return bytes(output)
