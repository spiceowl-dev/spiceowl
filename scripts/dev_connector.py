#!/usr/bin/env python3
"""Auto-reloading development launcher for the local SpiceOwl Connector.

Runs `spiceowl serve --headless --enable-direct-exec` in the foreground, watches
src/spiceowl/ for edits, and cleanly restarts the process on change. Also allows
ChipDock's local dev server origin (http://127.0.0.1:4173) by default.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src" / "spiceowl"
WATCH_SUFFIXES = (".py", ".js", ".css", ".html", ".md")


def _snapshot_mtimes() -> dict[Path, float]:
    out: dict[Path, float] = {}
    if not SRC_DIR.is_dir():
        return out
    for p in SRC_DIR.rglob("*"):
        if p.is_file() and p.suffix in WATCH_SUFFIXES and "__pycache__" not in p.parts:
            try:
                out[p] = p.stat().st_mtime
            except OSError:
                continue
    return out


def _stop_process(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=float, default=0.8)
    parser.add_argument(
        "--allowed-origin",
        action="append",
        default=[],
        help="Extra web origins allowed to talk to the local Connector.",
    )
    args, extra = parser.parse_known_args(argv)

    origins = list(dict.fromkeys(["http://127.0.0.1:4173", "http://localhost:4173", *args.allowed_origin]))
    cmd = [
        sys.executable,
        "-B",
        "-m",
        "spiceowl.cli.main",
        "serve",
        "--headless",
        "--enable-direct-exec",
        "--port",
        str(args.port),
    ]
    for origin in origins:
        cmd.extend(["--allowed-origin", origin])
    cmd.extend(extra)

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    state = _snapshot_mtimes()
    proc: subprocess.Popen | None = None
    try:
        while True:
            print(f"[spiceowl-dev] starting connector on 127.0.0.1:{args.port}", flush=True)
            proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL)
            while True:
                time.sleep(args.interval)
                if proc.poll() is not None:
                    print(f"[spiceowl-dev] connector exited ({proc.returncode}); waiting for next file edit...", flush=True)
                    while True:
                        time.sleep(args.interval)
                        cur = _snapshot_mtimes()
                        if cur != state:
                            state = cur
                            break
                    break
                cur = _snapshot_mtimes()
                if cur != state:
                    changed = [p.relative_to(ROOT).as_posix() for p in cur if cur.get(p) != state.get(p)]
                    state = cur
                    print(f"[spiceowl-dev] reloading after change: {', '.join(changed[:4])}", flush=True)
                    _stop_process(proc)
                    break
    except KeyboardInterrupt:
        _stop_process(proc)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
