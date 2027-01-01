"""Standalone program passed to python -I inside one disposable container."""

import json
import os
import sys
import traceback
from importlib.machinery import FrozenImporter, PathFinder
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


def import_names(files):
    """Identify the modules or reject ambiguous imports without changing the runtime."""
    names = set()
    paths = set(files)
    for name in paths:
        path = Path(name)
        if path.suffix != ".py":
            continue
        root = path.parts[0] if len(path.parts) > 1 else path.stem
        if root in sys.builtin_module_names or root == "__main__" or FrozenImporter.find_spec(root):
            return None
        if len(path.parts) > 1 and f"{root}/__init__.py" not in paths:
            # A regular package wins over namespace portions even when its
            # directory comes later on sys.path. Probe without importing it.
            if root in sys.modules or PathFinder.find_spec(root) is not None:
                return None
        if any(f"{parent}.py" in paths for parent in path.parents if parent != Path(".")):
            return None  # A module and package cannot both represent the same name.
        names.add(root)
    return names


def prepare_imports(files, workspace):
    names = import_names(files)
    if names is None:
        return False
    for key in tuple(sys.modules):
        if key.partition(".")[0] in names:
            del sys.modules[key]
    sys.path.insert(0, str(workspace))
    return True


def main():
    request = json.load(sys.stdin)
    os.environ.clear()
    os.environ.update(HOME="/tmp", PATH="/usr/local/bin:/usr/bin:/bin", LANG="C.UTF-8")
    for name, value in request["files"].items():
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
    if request["role"] == "solver":
        # The solver adapter uses the runtime's libraries for its own protocol.
        sys.path.append(os.getcwd())
        # The adapter has the problem and initial workspace, never the tests.
        exec(
            compile(request["code"], "<agent>", "exec"),
            {"__name__": "__main__", "prompt": request["prompt"], "files": request["files"]},
        )
    else:
        workspace = Path.cwd()
        check = compile(request["code"], "<check>", "exec")
        original = request.get("starting_paths", request["files"])
        if import_names(original) is None:
            print(json.dumps("import_conflict"))
            return
        if not prepare_imports(request["files"], workspace):
            print(json.dumps("candidate_conflict"))
            return
        # Reserve a non-inheritable copy of the protocol pipe. Redirect fd 1
        # itself so native writes and child processes also use the bounded log.
        with os.fdopen(os.dup(1), "w", encoding="utf-8") as protocol:
            os.dup2(2, 1)
            try:
                exec(
                    check,
                    {"__name__": "__main__", "output": request["output"]},
                )
            # argparse and sys.exit raise SystemExit, outside Exception.
            # Attribute explicit exits to their originating workspace frames.
            except BaseException as error:
                if not candidate_failure(error, workspace):
                    raise
                result = "fail"
            else:
                result = "pass"
            print(json.dumps(result), file=protocol)


if __name__ == "__main__":
    main()
