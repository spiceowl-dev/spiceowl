"""Isolated loopback and Git fixtures shared by offline tests."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
from functools import lru_cache
from pathlib import Path


def start_server(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
    thread.start()
    return thread


def git(args, **kwargs):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    return subprocess.run(args, env=env, **kwargs)


@lru_cache(maxsize=1)
def _seed():
    tmp = tempfile.TemporaryDirectory()
    repo = Path(tmp.name) / "seed"
    head = _init(repo)
    return tmp, repo, head


def seed_library_repo(root):
    _, repo, head = _seed()
    shutil.copytree(repo, root)
    return head


def _init(root: Path) -> str:
    git(["git", "init", "--initial-branch=main", str(root)], check=True, capture_output=True)
    lib_dir = root / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    (lib_dir / "catalog.json").write_bytes(
        (json.dumps({"schema": "circuitgit.libraries.v1", "libraries": []}, indent=2) + "\n").encode("utf-8")
    )
    git(["git", "-C", str(root), "add", "--", "lib/catalog.json"], check=True, capture_output=True)
    git(
        [
            "git", "-C", str(root),
            "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-m", "Seed empty library catalog",
        ],
        check=True,
        capture_output=True,
    )
    return git(["git", "-C", str(root), "rev-parse", "HEAD"], text=True, check=True, capture_output=True).stdout.strip()
