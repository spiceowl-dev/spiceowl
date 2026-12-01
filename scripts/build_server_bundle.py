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
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$DIR/src${PYTHONPATH:+:$PYTHONPATH}"
if [ -f "$DIR/lab-config.json" ] && [ -z "${SPICEOWL_LAB_CONFIG:-}" ]; then
  export SPICEOWL_LAB_CONFIG="$DIR/lab-config.json"
fi

case "${1:-}" in
  start|stop|status|logs|token|code|info|passwd|run)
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

INSTALL_SHARED_SCRIPT = """#!/usr/bin/env bash
set -euo pipefail

# One-time shared lab installer for SpiceOwl Server.
# Supports BOTH:
#   1. Root / IT install (default /opt/spiceowl + /usr/local/bin/spiceowl-server + /etc/profile.d/)
#   2. Non-root shared directory install (--prefix /path/to/shared/spiceowl)
# After installing once, every labmate runs ONE command without unpacking any tarball.

DIR="$(cd "$(dirname "$0")" && pwd)"
PREFIX=""
BIN_DIR=""
JUMP_HOST=""
PIN_PYTHON="${PYTHON:-}"
LAB_NAME=""
LOCAL_ONLY=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --prefix)
      PREFIX="${2:-}"
      shift 2
      ;;
    --bin-dir)
      BIN_DIR="${2:-}"
      shift 2
      ;;
    --jump-host)
      JUMP_HOST="${2:-}"
      shift 2
      ;;
    --python)
      PIN_PYTHON="${2:-}"
      shift 2
      ;;
    --lab-name)
      LAB_NAME="${2:-}"
      shift 2
      ;;
    --local-only)
      LOCAL_ONLY=1
      shift
      ;;
    -h|--help)
      cat <<'EOF'
Usage:
  # 方式 1：管理员 / sudo 全机公共安装（所有同学直接运行 spiceowl-server start）
  sudo ./install-shared.sh --jump-host 101.6.x.x

  # 方式 2：普通用户安装到课题组共享目录（同学无需解压，直接运行共享路径命令）
  ./install-shared.sh --prefix /path/to/shared/spiceowl --jump-host 101.6.x.x

Options:
  --prefix <dir>       公共安装目录（root 默认 /opt/spiceowl；普通用户默认 $HOME/spiceowl-shared）
  --bin-dir <dir>      全局命令软链目录（root 默认 /usr/local/bin）
  --jump-host <host>   实验室统一跳板机地址（写入 lab-config.json，所有同学连接码自动带入）
  --local-only         默认仅监听 127.0.0.1（仅允许通过 SSH 隧道连接，不暴露局域网端口）
  --python <path>      指定所有同学可读的 Python 3.11+ 可执行路径
  --lab-name <name>    可选实验室名称备注
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $1 (use --help)" >&2
      exit 1
      ;;
  esac
done

IS_ROOT=0
if [ "$(id -u)" -eq 0 ]; then
  IS_ROOT=1
fi

if [ -z "$PREFIX" ]; then
  if [ "$IS_ROOT" -eq 1 ]; then
    PREFIX="/opt/spiceowl"
  else
    PREFIX="$HOME/spiceowl-shared"
  fi
fi

if [ -z "$BIN_DIR" ] && [ "$IS_ROOT" -eq 1 ]; then
  BIN_DIR="/usr/local/bin"
fi

pick_python() {
  if [ -n "$PIN_PYTHON" ] && "$PIN_PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    command -v "$PIN_PYTHON" 2>/dev/null || printf '%s' "$PIN_PYTHON"
    return 0
  fi
  for cand in python3.14 python3.13 python3.12 python3.11 python3 \
              /opt/conda/bin/python3 /opt/miniconda3/bin/python3 /usr/local/bin/python3 \
              "$HOME/miniconda3/bin/python3" "$HOME/anaconda3/bin/python3"; do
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
  echo "ERROR: 需要 Python 3.11+。请用 --python /path/to/python3.12 指定共享 Python 路径。" >&2
  exit 1
fi

# Resolve absolute path to pinned python
PY_BIN="$("$PY_BIN" -c 'import os, sys; print(os.path.realpath(sys.executable))')"

mkdir -p "$PREFIX"
rm -rf "$PREFIX/src"
cp -R "$DIR/src" "$PREFIX/src"
cp "$DIR/pyproject.toml" "$PREFIX/pyproject.toml"
cp "$DIR/LICENSE" "$PREFIX/LICENSE"
cp "$DIR/start-server.sh" "$PREFIX/start-server.sh"
cp "$DIR/README-SERVER.txt" "$PREFIX/README-SERVER.txt"
chmod 0755 "$PREFIX/start-server.sh"

# Write shared lab-config.json (preserving existing jump_host on upgrade if not overridden)
"$PY_BIN" - "$PREFIX/lab-config.json" "$JUMP_HOST" "$LAB_NAME" "$LOCAL_ONLY" <<'PYEOF'
import json, pathlib, sys, time
cfg_path = pathlib.Path(sys.argv[1])
jump = sys.argv[2].strip()
lab = sys.argv[3].strip()
local_only = sys.argv[4].strip() == "1"
data = {}
if cfg_path.is_file():
    try:
        old = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(old, dict):
            data.update(old)
    except Exception:
        pass
if jump:
    if jump.lower() in ("none", "off", "clear"):
        data.pop("jump_host", None)
    else:
        data["jump_host"] = jump
if lab:
    data["lab_name"] = lab
if local_only:
    data["local_only"] = True
data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
cfg_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\\n", encoding="utf-8")
PYEOF
chmod 0644 "$PREFIX/lab-config.json"

# Generate shared spiceowl-server launcher (pinned Python preferred, graceful fallback, read-only safe)
{
  printf '#!/usr/bin/env bash\\n'
  printf 'set -euo pipefail\\n'
  printf 'INSTALL_DIR=%q\\n' "$PREFIX"
  printf 'PINNED_PY=%q\\n' "$PY_BIN"
  cat <<'WRAPPER_EOF'

pick_python() {
  if [ -n "${PYTHON:-}" ] && "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    printf '%s' "$PYTHON"
    return 0
  fi
  if [ -x "$PINNED_PY" ] && "$PINNED_PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    printf '%s' "$PINNED_PY"
    return 0
  fi
  for cand in python3.14 python3.13 python3.12 python3.11 python3 \
              /opt/conda/bin/python3 /opt/miniconda3/bin/python3 /usr/local/bin/python3 \
              "$HOME/miniconda3/bin/python3" "$HOME/anaconda3/bin/python3" "$HOME/.local/bin/python3"; do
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
  echo "ERROR: 未找到可用的 Python 3.11+（请加载 conda 或设置 PYTHON=/path/to/python3.12）。" >&2
  exit 1
fi

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
export PYTHONDONTWRITEBYTECODE=1
export SPICEOWL_LAB_CONFIG="$INSTALL_DIR/lab-config.json"
export PYTHONPATH="$INSTALL_DIR/src${PYTHONPATH:+:$PYTHONPATH}"

case "${1:-}" in
  start|stop|status|logs|token|code|info|passwd|run)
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
WRAPPER_EOF
} > "$PREFIX/spiceowl-server"
chmod 0755 "$PREFIX/spiceowl-server"
chmod -R a+rX "$PREFIX"

GLOBAL_CMD="$PREFIX/spiceowl-server"
if [ -n "$BIN_DIR" ] && [ -d "$BIN_DIR" ] && [ -w "$BIN_DIR" ]; then
  ln -sf "$PREFIX/spiceowl-server" "$BIN_DIR/spiceowl-server"
  GLOBAL_CMD="spiceowl-server"
fi

if [ "$IS_ROOT" -eq 1 ] && [ -n "$JUMP_HOST" ] && [ -d /etc/profile.d ] && [ -w /etc/profile.d ]; then
  cat > /etc/profile.d/spiceowl.sh <<EOF
export SPICEOWL_JUMP_HOST="$JUMP_HOST"
EOF
  cat > /etc/profile.d/spiceowl.csh <<EOF
setenv SPICEOWL_JUMP_HOST "$JUMP_HOST"
EOF
  chmod 0644 /etc/profile.d/spiceowl.sh /etc/profile.d/spiceowl.csh
fi

echo "============================================================"
echo "  SpiceOwl Server 实验室公共安装已完成！"
echo "============================================================"
echo "  - 公共安装目录：${PREFIX}"
echo "  - 共享配置文件：${PREFIX}/lab-config.json"
echo "  - 默认 Python： ${PY_BIN}"
if [ -n "${JUMP_HOST}" ]; then
  echo "  - 统一跳板机：  ${JUMP_HOST}（已写入 lab-config.json，所有同学自动带入）"
fi
if [ "${IS_ROOT}" -eq 0 ]; then
  echo "  - 提示（非 root 安装）：请确保所有同学对 ${PREFIX} 及其上层目录有遍历权限（chmod a+rx），"
  echo "    以及对 ${PY_BIN} 有可执行权限（或同学各自环境已有 Python 3.11+）。"
fi
echo ""
echo "  【可直接转发给实验室同学的 2 步使用说明】"
echo "  1) 在服务器终端执行一次（无需下载/解压任何包，后台常驻且多人端口自动隔开）："
echo "       ${GLOBAL_CMD} start"
echo "  2) 复制终端打印的 spwlink1_... 一键连接码："
echo "     - 网页端：打开 https://spiceowl-dev.github.io/spiceowl/ -> 点「连接服务器」-> 粘贴连接码即可"
echo "     - 命令行：个人电脑运行 spiceowl open <spwlink1_...>"
echo "============================================================"
"""

README_SERVER = """SpiceOwl Server 轻便运行包（零安装 · 零第三方依赖 · 支持多用户共享）
===================================================================

【推荐】实验室一次公共配置，全组同学无需再解压：
  # 有 sudo / IT 权限（所有同学直接敲 spiceowl-server start）：
  sudo ./install-shared.sh --jump-host 101.6.x.x

  # 无 sudo 权限，安装到课题组共享目录：
  ./install-shared.sh --prefix /path/to/shared/spiceowl --jump-host 101.6.x.x

  之后全组每位同学只需在自己账号下执行一次（自动分配独立端口、独立口令、互不干扰）：
  spiceowl-server start     # （非 root 安装则为 /path/to/shared/spiceowl/spiceowl-server start）

-------------------------------------------------------------------

个人单机快速启动：
1. 上传到 Linux 服务器后解压：
   tar -xzf spiceowl-server-lite.tar.gz
   cd spiceowl-server-lite

2. 一键后台常驻启动（多人共用自动隔开端口，自动纳管本机 EDA 算力，退出 SSH 不中断）：
   ./start-server.sh start
   # 若机房统一走跳板机，可一次性预设进连接码：
   ./start-server.sh start --jump-host 101.6.x.x

   常用运维命令：
   ./start-server.sh status        # 查看运行状态、专属端口与认证模式
   ./start-server.sh passwd        # 设置/修改自定义登录密码（加盐哈希存储，热生效）
   ./start-server.sh passwd --clear # 清除自定义密码，切回 8 位短配对码
   ./start-server.sh start --local-only # 仅监听 127.0.0.1（仅允许 SSH 隧道访问）
   ./start-server.sh info          # 查看完整连接摘要与 8 位短配对码
   ./start-server.sh code          # 打印一键连接码（spwlink1_...）
   ./start-server.sh token         # 查看持久化 API Token
   ./start-server.sh token --reset # 轮换新 Token 与短配对码
   ./start-server.sh logs          # 查看最近日志
   ./start-server.sh stop          # 停止后台服务

3. 个人电脑极简连接（免填端口号 · 自动穿透跳板机）：
   - 网页端：打开 https://spiceowl-dev.github.io/spiceowl/ -> 点「连接服务器」-> 输入自定义密码或 8 位短配对码（如 K7M9-P4QX）即可，端口号按用户名自动匹配。
   - 终端 CLI：
       spiceowl open --target user@server --password <自定义密码或8位配对码>
       # 或直接粘贴一键连接码：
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
        install_sh = stage / "install-shared.sh"
        with install_sh.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(INSTALL_SHARED_SCRIPT)
        os.chmod(install_sh, 0o755)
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
