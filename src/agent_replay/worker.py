"""Standalone program passed to python -I inside one disposable container."""

import contextlib
import json
import os
import sys
import traceback
from pathlib import Path


def candidate_failure(error, workspace):
    """Identify errors originating in the submitted tree, separate from grader defects."""

    def local(filename):
        return bool(
            filename and Path(filename).is_absolute() and Path(filename).is_relative_to(workspace)
        )

    if isinstance(error, AssertionError):
        return True
    if isinstance(error, SyntaxError) and local(error.filename):
        return True
    if isinstance(error, ImportError) and local(error.path):
        return True  # e.g. missing function in a workspace module
    return any(local(frame.f_code.co_filename) for frame, _ in traceback.walk_tb(error.__traceback__))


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
        workspace = Path.cwd()
        check = compile(request["code"], "<check>", "exec")
        with contextlib.redirect_stdout(sys.stderr):
            try:
                exec(
                    check,
                    {"__name__": "__main__", "output": request["output"]},
                )
            except Exception as error:
                if not candidate_failure(error, workspace):
                    raise
                result = "fail"
            else:
                result = "pass"
        print(json.dumps(result))


if __name__ == "__main__":
    main()
