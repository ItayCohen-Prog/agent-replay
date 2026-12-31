"""Standalone program passed to python -I inside one disposable container."""

import contextlib
import json
import os
import sys
from pathlib import Path


def main():
    request = json.load(sys.stdin)
    os.environ.clear()
    os.environ.update(HOME="/tmp", PATH="/usr/local/bin:/usr/bin:/bin", LANG="C.UTF-8")
    for name, value in request["files"].items():
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
    # Import stdlib first. Never execute a sitecustomize from the snapshot.
    sys.path.append(os.getcwd())
    if request["role"] == "solver":
        # The adapter has the problem and initial workspace, never the tests.
        exec(
            compile(request["code"], "<agent>", "exec"),
            {"__name__": "__main__", "prompt": request["prompt"], "files": request["files"]},
        )
    else:
        with contextlib.redirect_stdout(sys.stderr):
            try:
                exec(
                    compile(request["code"], "<check>", "exec"),
                    {"__name__": "__main__", "output": request["output"]},
                )
            except AssertionError:
                result = "fail"
            else:
                result = "pass"
        print(json.dumps(result))


if __name__ == "__main__":
    main()
