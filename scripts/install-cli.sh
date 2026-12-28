#!/usr/bin/env sh
# SpiceOwl Lightweight CLI-Only Installer (macOS & Linux)
# Installs `spiceowl`, `spiceowl-server`, and `spiceowl-adctools` into an
# isolated user-level virtualenv and links them into ~/.local/bin.
# Does NOT register spiceowl://, does NOT enable autostart, and does NOT open a browser.

set -eu

DEFAULT_SOURCE="https://github.com/spiceowl-dev/spiceowl/archive/refs/heads/main.zip"
SOURCE="${SPICEOWL_CLI_SOURCE:-$DEFAULT_SOURCE}"
FROM_PYPI=0
VERSION=""
EXTRAS=""
BIN_DIR="${SPICEOWL_CLI_BIN:-$HOME/.local/bin}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
VENV_DIR="${SPICEOWL_CLI_VENV:-$DATA_HOME/spiceowl-cli/venv}"
UNINSTALL=0

usage() {
  cat <<'EOF'
SpiceOwl Lightweight CLI-Only Installer (macOS / Linux)

Usage:
  sh install-cli.sh [options]
  curl -fsSL https://raw.githubusercontent.com/spiceowl-dev/spiceowl/main/scripts/install-cli.sh | sh

Options:
  --source <spec>     Install from a URL or local repo path (default: GitHub main.zip)
  --from-pypi         Install published package `spiceowl` from PyPI
  --version <ver>     Pin PyPI version (implies --from-pypi, e.g. 0.3.0a1)
  --extras <names>    Optional extras to install (e.g. adctools)
  --bin-dir <dir>     Directory for CLI symlinks (default: ~/.local/bin)
  --venv-dir <dir>    Isolated venv directory (default: ~/.local/share/spiceowl-cli/venv)
  --uninstall         Remove the SpiceOwl CLI venv and symlinks cleanly
  -h, --help          Show this help message
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --source)
      [ $# -ge 2 ] || { echo "Error: --source requires a value" >&2; exit 2; }
      SOURCE="$2"
      shift 2
      ;;
    --from-pypi)
      FROM_PYPI=1
      shift
      ;;
    --version)
      [ $# -ge 2 ] || { echo "Error: --version requires a value" >&2; exit 2; }
      FROM_PYPI=1
      VERSION="$2"
      shift 2
      ;;
    --extras)
      [ $# -ge 2 ] || { echo "Error: --extras requires a value" >&2; exit 2; }
      EXTRAS="$2"
      shift 2
      ;;
    --bin-dir)
      [ $# -ge 2 ] || { echo "Error: --bin-dir requires a value" >&2; exit 2; }
      BIN_DIR="$2"
      shift 2
      ;;
    --venv-dir)
      [ $# -ge 2 ] || { echo "Error: --venv-dir requires a value" >&2; exit 2; }
      VENV_DIR="$2"
      shift 2
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [ "$UNINSTALL" -eq 1 ]; then
  echo "Uninstalling SpiceOwl CLI (no web connector or user data touched)..."
  for cmd in spiceowl spiceowl-server spiceowl-adctools; do
    link_path="$BIN_DIR/$cmd"
    if [ -L "$link_path" ]; then
      target="$(readlink "$link_path" 2>/dev/null || true)"
      case "$target" in
        "$VENV_DIR"/*)
          rm -f "$link_path"
          echo "  removed $link_path"
          ;;
      esac
    fi
  done
  if [ -d "$VENV_DIR" ]; then
    rm -rf "$VENV_DIR"
    echo "  removed $VENV_DIR"
  fi
  echo "SpiceOwl CLI uninstalled."
  exit 0
fi

echo "============================================================"
echo "  SpiceOwl CLI Installer (Lightweight · No Web UI / Daemon)"
echo "============================================================"

check_python() {
  py="$1"
  [ -n "$py" ] || return 1
  if [ -x "$py" ] || command -v "$py" >/dev/null 2>&1; then
    "$py" -X utf8 -c "import ensurepip, ssl, sqlite3, sys, venv; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1
    return $?
  fi
  return 1
}

PY_BIN=""
for candidate in \
  "${SPICEOWL_PYTHON:-}" \
  python3 \
  python3.14 \
  python3.13 \
  python3.12 \
  python3.11 \
  /opt/homebrew/bin/python3 \
  /usr/local/bin/python3 \
  /usr/bin/python3
do
  if check_python "$candidate"; then
    PY_BIN="$candidate"
    break
  fi
done

USE_UV=""
if [ -z "$PY_BIN" ]; then
  echo "[1/3] Python 3.11+ not found; preparing standalone uv runtime (no admin needed)..."
  UV_DIR="$(dirname "$VENV_DIR")/bin"
  mkdir -p "$UV_DIR"
  if [ -x "$UV_DIR/uv" ]; then
    USE_UV="$UV_DIR/uv"
  elif command -v uv >/dev/null 2>&1; then
    USE_UV="$(command -v uv)"
  else
    if ! command -v curl >/dev/null 2>&1; then
      echo "Error: Python 3.11+ not found and curl is unavailable to bootstrap uv." >&2
      echo "Please install Python 3.11+ and re-run this installer." >&2
      exit 1
    fi
    curl -LsSf https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$UV_DIR" sh
    if [ -x "$UV_DIR/uv" ]; then
      USE_UV="$UV_DIR/uv"
    else
      echo "Error: failed to install uv. Please install Python 3.11+ manually and retry." >&2
      exit 1
    fi
  fi
  "$USE_UV" python install 3.12
  echo "[2/3] Creating isolated CLI virtualenv at $VENV_DIR..."
  "$USE_UV" venv --python 3.12 --seed --clear "$VENV_DIR" >/dev/null 2>&1 || "$USE_UV" venv --python 3.12 --clear "$VENV_DIR"
else
  echo "[1/3] Using Python runtime: $PY_BIN"
  echo "[2/3] Creating isolated CLI virtualenv at $VENV_DIR..."
  mkdir -p "$(dirname "$VENV_DIR")"
  if ! "$VENV_DIR/bin/python" -X utf8 -c "import pip, ssl, sqlite3, sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
    "$PY_BIN" -m venv --clear "$VENV_DIR"
  fi
fi
VENV_DIR="$(cd "$VENV_DIR" && pwd)"

INSTALL_SPEC="$SOURCE"
if [ "$FROM_PYPI" -eq 1 ]; then
  if [ -n "$EXTRAS" ]; then
    INSTALL_SPEC="spiceowl[$EXTRAS]"
  else
    INSTALL_SPEC="spiceowl"
  fi
  if [ -n "$VERSION" ]; then
    INSTALL_SPEC="${INSTALL_SPEC}==${VERSION}"
  fi
elif [ -n "$EXTRAS" ]; then
  if [ -d "$SOURCE" ]; then
    INSTALL_SPEC="${SOURCE}[${EXTRAS}]"
  else
    INSTALL_SPEC="spiceowl[${EXTRAS}] @ ${SOURCE}"
  fi
fi

echo "[3/3] Installing SpiceOwl CLI ($INSTALL_SPEC)..."
VENV_PY="$VENV_DIR/bin/python"
if [ -n "$USE_UV" ]; then
  if [ -z "$EXTRAS" ] && [ -d "$SOURCE" ]; then
    "$USE_UV" pip install --python "$VENV_PY" --force-reinstall --no-deps --no-build-isolation "$INSTALL_SPEC" >/dev/null 2>&1 \
      || "$USE_UV" pip install --python "$VENV_PY" --force-reinstall --no-deps "$INSTALL_SPEC"
  elif [ -z "$EXTRAS" ]; then
    "$USE_UV" pip install --python "$VENV_PY" --upgrade --no-deps "$INSTALL_SPEC"
  else
    "$USE_UV" pip install --python "$VENV_PY" --upgrade "$INSTALL_SPEC"
  fi
else
  if [ -z "$EXTRAS" ] && [ -d "$SOURCE" ]; then
    "$VENV_PY" -m pip install --force-reinstall --no-deps --no-build-isolation --quiet "$INSTALL_SPEC" >/dev/null 2>&1 \
      || "$VENV_PY" -m pip install --force-reinstall --no-deps --quiet "$INSTALL_SPEC"
  elif [ -z "$EXTRAS" ]; then
    "$VENV_PY" -m pip install --upgrade --no-deps --quiet "$INSTALL_SPEC"
  else
    "$VENV_PY" -m pip install --upgrade --quiet "$INSTALL_SPEC"
  fi
fi

mkdir -p "$BIN_DIR"
for cmd in spiceowl spiceowl-server spiceowl-adctools; do
  if [ -x "$VENV_DIR/bin/$cmd" ]; then
    ln -sf "$VENV_DIR/bin/$cmd" "$BIN_DIR/$cmd"
  fi
done

VER="$("$BIN_DIR/spiceowl" --version)"
echo ""
echo "============================================================"
echo "  Installed: $VER"
echo "  Binaries : $BIN_DIR/spiceowl (no daemon, no browser)"
echo "============================================================"

case ":${PATH:-}:" in
  *":$BIN_DIR:"*)
    ;;
  *)
    echo ""
    echo "NOTE: $BIN_DIR is not in your current PATH."
    echo "Add this line to ~/.zshrc or ~/.bashrc:"
    echo "  export PATH=\"$BIN_DIR:\$PATH\""
    ;;
esac

echo ""
echo "Quick CLI commands:"
echo "  spiceowl init                           # Interactive environment & SSH host setup"
echo "  spiceowl hosts list --table             # List registered EDA hosts"
echo "  spiceowl direct run --netlist ./tb.scs  # Prepare, stage, launch, watch & report"
echo "  spiceowl remote api GET /api/direct/runs # Call a remote spiceowl-server API"
echo ""
echo "Uninstall anytime: curl -fsSL https://raw.githubusercontent.com/spiceowl-dev/spiceowl/main/scripts/install-cli.sh | sh -s -- --uninstall"
