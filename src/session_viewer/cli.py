"""Command line entry point: ``session-viewer <command>``."""

from __future__ import annotations

import argparse
import logging
import sys
import time

from .config import load_config


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("httpx", "httpcore", "numba", "umap", "watchfiles"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def cmd_sync(args) -> int:
    from .collector import Collector

    cfg = load_config()
    col = Collector(cfg)
    t0 = time.time()
    changed = col.sync_archive(full=args.full)
    t1 = time.time()
    n = col.index()
    t2 = time.time()
    print(f"archive: {len(changed)} files changed in {t1 - t0:.1f}s; indexed {n} files in {t2 - t1:.1f}s")
    if args.embed:
        col.segment()
        col.embed(force_now=True)
    if args.map:
        col.build_map(force=True)
    return 0


def cmd_daemon(args) -> int:
    from .collector import Collector

    cfg = load_config()
    Collector(cfg).run_forever()
    return 0


def cmd_serve(args) -> int:
    import uvicorn

    from .server import create_app

    cfg = load_config()
    uvicorn.run(create_app(cfg), host=args.host or cfg.host, port=args.port or cfg.port,
                log_level="warning", access_log=False)
    return 0


def cmd_status(args) -> int:
    import orjson

    from .config import STATE_DIR

    path = STATE_DIR / "status.json"
    if path.exists():
        print(orjson.dumps(orjson.loads(path.read_bytes()), option=orjson.OPT_INDENT_2).decode())
    else:
        print("collector has not written a status file yet")
    return 0


def cmd_map(args) -> int:
    from .collector import Collector

    cfg = load_config()
    col = Collector(cfg)
    col.segment()
    if not args.no_embed:
        col.embed(force_now=True)
    col.build_map(force=True)
    return 0


def cmd_import_host(args) -> int:
    from pathlib import Path

    from .importer import import_host

    cfg = load_config()
    only = set(args.only.split(",")) if args.only else None
    totals = import_host(cfg, args.host, [Path(p) for p in args.profiles], only=only, full=args.full)
    for name, n in sorted(totals.items()):
        print(f"{name}: {n} files changed")
    print("The collector indexes the new files; if it is not running, run `session-viewer sync`.")
    return 0


def cmd_setup(args) -> int:
    from .setup import setup

    return setup(load_config(), force=args.force)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="session-viewer", description=__doc__)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("sync", help="copy new transcripts into the archive and index them once")
    p.add_argument("--full", action="store_true", help="re-export database sources from scratch")
    p.add_argument("--embed", action="store_true", help="also embed new text")
    p.add_argument("--map", action="store_true", help="also rebuild the semantic map")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("daemon", help="run the background collector")
    p.set_defaults(func=cmd_daemon)

    p = sub.add_parser("serve", help="run the web UI")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("status", help="print collector status")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("setup", help="download llama.cpp and the embedding model")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("import-host", help="copy another machine's transcripts into the archive")
    p.add_argument("host", help="name for the machine, e.g. windows")
    p.add_argument("profiles", nargs="+", help="user profile directories (or a WSL ext4.vhdx)")
    p.add_argument("--only", help="comma-separated source names")
    p.add_argument("--full", action="store_true", help="re-export databases even if unchanged")
    p.set_defaults(func=cmd_import_host)

    p = sub.add_parser("map", help="embed pending text and rebuild the semantic map now")
    p.add_argument("--no-embed", action="store_true")
    p.set_defaults(func=cmd_map)

    args = ap.parse_args(argv)
    _setup_logging(args.verbose)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
