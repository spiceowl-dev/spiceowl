#!/usr/bin/env python3
"""Build a lightweight, zero-dependency Linux server bundle (`spiceowl-server-lite.tar.gz`).

Packages only `src/spiceowl/` (excluding public showcase media and __pycache__),
`pyproject.toml`, `LICENSE`, and a POSIX-compatible `start-server.sh` launcher
that supports foreground, `start`/`stop`/`status`/`logs`/`token`, csh/bash,
and GBK/UTF-8 terminals cleanly.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SKIP_STATIC_PREFIXES = ("demo-poster-", "showcase-")
SKIP_STATIC_EXACT = frozenset({"demo.js", "guide-data.js", "guide.css", "guide.js", "pool-demo.json"})

START_SCRIPT = """#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"

pick_python() {
  if [ -n "${PYTHON:-}" ] && "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    printf '%s' "$PYTHON"
    return 0
  fi
  for cand in python3.14 python3.13 python3.12 python3.11 python3 \
              "$HOME/miniconda3/bin/python3" "$HOME/anaconda3/bin/python3" \
              "$HOME/.local/bin/python3" "/usr/local/bin/python3"; do
    if command -v "$cand" >/dev/null 2>&1 || [ -x "$cand" ]; then
      if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
        command -v "$cand" 2>/dev/null || printf '%s' "$cand"
        return 0
      fi
    fi
  done
  return 1
}

if ! PY_BIN="$(pick_python)"; then
  CUR="$(python3 --version 2>/dev/null || echo 'python3 not found')"
  echo "ERROR: Python 3.11+ is required (current: $CUR)" >&2
  echo "  Pass PYTHON=/path/to/python3.12 ./start-server.sh [start|stop|status|logs|token|<port>]" >&2
  exit 1
fi

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
export PYTHONPATH="$DIR/src${PYTHONPATH:+:$PYTHONPATH}"

case "${1:-}" in
  start|stop|status|logs|token|code|run)
    exec "$PY_BIN" -m spiceowl.server_cli "$@"
    ;;
  ""|--*)
    exec "$PY_BIN" -m spiceowl.server_cli "$@"
    ;;
  *)
    PORT="$1"
    shift
    exec "$PY_BIN" -m spiceowl.server_cli --port "$PORT" "$@"
    ;;
esac
"""

README_SERVER = """SpiceOwl Server 轻便运行包（零安装 · 零第三方依赖）
==================================================

1. 上传到 Linux 服务器后解压：
   tar -xzf spiceowl-server-lite.tar.gz
   cd spiceowl-server-lite

2. 一键后台常驻启动（自动避让已占用端口，自动纳管本机 EDA 算力，退出 SSH 不中断）：
   ./start-server.sh start
   # 若课题组统一走跳板机，可一次性预设进连接码：
   ./start-server.sh start --jump-host 101.6.x.x

   常用运维命令：
   ./start-server.sh status        # 查看运行状态、端口与访问地址
   ./start-server.sh code          # 打印一键连接码（spwlink1_...）
   ./start-server.sh token         # 查看持久化网页登录口令
   ./start-server.sh token --reset # 轮换新口令
   ./start-server.sh logs          # 查看最近日志
   ./start-server.sh stop          # 停止后台服务
   ./start-server.sh 18765         # 前台指定端口运行

3. 个人电脑极简连接（网页端 & CLI 均支持全自动配置）：
   - 网页端：打开 https://spiceowl-dev.github.io/spiceowl/ -> 点「连接服务器」-> 粘贴一行连接码（或只输端口+口令）即可。
   - 终端 CLI：直接一条命令自动建隧道、自动兼容 ssh-rsa 并免密打开浏览器：
       spiceowl open <spwlink1_连接码>
       # 以后每天打开只需：
       spiceowl open
"""


def build_bundle(output: Path) -> dict:
    out_path = Path(output).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    src_pkg = ROOT / "src" / "spiceowl"
    if not (src_pkg / "__init__.py").is_file():
        raise ValueError("Cannot locate src/spiceowl package.")

    with tempfile.TemporaryDirectory(prefix="spiceowl-bundle-") as tmp:
        stage = Path(tmp) / "spiceowl-server-lite"

        def ignore_fn(directory: str, names: list[str]) -> list[str]:
            ignored: list[str] = []
            rel = Path(directory).relative_to(src_pkg).as_posix()
            for name in names:
                if name in ("__pycache__", ".DS_Store") or name.endswith((".pyc", ".pyo", ".egg-info")):
                    ignored.append(name)
                elif rel == "web/static" and (
                    name in SKIP_STATIC_EXACT or any(name.startswith(pre) for pre in SKIP_STATIC_PREFIXES)
                ):
                    ignored.append(name)
            return ignored

        shutil.copytree(src_pkg, stage / "src" / "spiceowl", ignore=ignore_fn)
        shutil.copy2(ROOT / "pyproject.toml", stage / "pyproject.toml")
        shutil.copy2(ROOT / "LICENSE", stage / "LICENSE")
        start_sh = stage / "start-server.sh"
        with start_sh.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(START_SCRIPT)
        os.chmod(start_sh, 0o755)
        with (stage / "README-SERVER.txt").open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(README_SERVER)

        files = [p for p in stage.rglob("*") if p.is_file()]
        unpacked_bytes = sum(p.stat().st_size for p in files)
        if out_path.exists():
            out_path.unlink()
        with tarfile.open(out_path, "w:gz", compresslevel=9) as tf:
            tf.add(stage, arcname="spiceowl-server-lite")

    return {
        "output": str(out_path),
        "compressed_bytes": out_path.stat().st_size,
        "unpacked_bytes": unpacked_bytes,
        "file_count": len(files),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "dist" / "spiceowl-server-lite.tar.gz",
        help="Destination .tar.gz path.",
    )
    args = parser.parse_args(argv)
    result = build_bundle(args.output)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
