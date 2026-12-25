"""Built-in Agent backend presets and pure filesystem executable discovery for ACP / Codex.

Never spawns subprocesses during discovery so read-only status/health endpoints
remain instant, side-effect-free, and safe under strict test guards.
"""

from __future__ import annotations

import os
from pathlib import Path
import shlex
import shutil
import sys

from spiceowl._platform import IS_WINDOWS, console_python_executable, resolve_codex_executable
from spiceowl.domain.common import DomainError


_WINDOWS_EXEC_SUFFIXES: tuple[str, ...] = (".exe", ".cmd", ".bat", ".com")

_COMMON_POSIX_BIN_DIRS: tuple[Path, ...] = (
    Path.home() / ".local" / "bin",
    Path.home() / ".opencode" / "bin",
    Path.home() / ".kimi-code" / "bin",
    Path("/opt/homebrew/bin"),
    Path("/usr/local/bin"),
    Path.home() / ".npm-global" / "bin",
    Path.home() / ".bun" / "bin",
    Path.home() / ".volta" / "bin",
    Path.home() / ".cargo" / "bin",
    Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin"),
)

_COMMON_WINDOWS_BIN_DIRS: tuple[Path, ...] = (
    Path.home() / ".local" / "bin",
    Path.home() / ".opencode" / "bin",
    Path.home() / ".kimi-code" / "bin",
    Path.home() / "AppData" / "Roaming" / "npm",
    Path.home() / ".bun" / "bin",
    Path.home() / ".cargo" / "bin",
    Path.home() / "scoop" / "shims",
)


def extra_bin_dirs() -> tuple[Path, ...]:
    if not IS_WINDOWS:
        return _COMMON_POSIX_BIN_DIRS
    dirs: list[Path] = list(_COMMON_WINDOWS_BIN_DIRS)
    appdata = os.environ.get("APPDATA")
    local_appdata = os.environ.get("LOCALAPPDATA")
    if appdata:
        dirs.insert(0, Path(appdata) / "npm")
    if local_appdata:
        la = Path(local_appdata)
        dirs.extend([
            la / "Microsoft" / "WinGet" / "Links",
            la / "Volta" / "bin",
            la / "pnpm",
            la / "Programs" / "claude",
            la / "Programs" / "cursor" / "resources" / "app" / "bin",
        ])
    deduped: list[Path] = []
    seen: set[str] = set()
    for d in dirs:
        key = str(d).lower()
        if key not in seen:
            seen.add(key)
            deduped.append(d)
    return tuple(deduped)


def augmented_path_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return an env dict whose PATH includes standard user CLI bin directories."""
    env = dict(os.environ if base_env is None else base_env)
    cur = env.get("PATH") or ""
    parts = [p for p in cur.split(os.pathsep) if p]
    seen = set(parts)
    for d in extra_bin_dirs():
        s = str(d)
        if s not in seen and d.is_dir():
            parts.append(s)
            seen.add(s)
    env["PATH"] = os.pathsep.join(parts)
    return env


def find_cli_executable(name: str) -> str | None:
    """Resolve an executable name across PATH and common user CLI install directories."""
    if not name or not isinstance(name, str):
        return None
    candidate = name.strip()
    if not candidate:
        return None
    if os.path.sep in candidate or (os.path.altsep and os.path.altsep in candidate):
        p = Path(candidate).expanduser()
        if IS_WINDOWS:
            if p.suffix.lower() in _WINDOWS_EXEC_SUFFIXES and p.is_file():
                return str(p)
            for ext in _WINDOWS_EXEC_SUFFIXES:
                cand_p = Path(f"{p}{ext}")
                if cand_p.is_file():
                    return str(cand_p)
            return None
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
        return None
    found = shutil.which(candidate)
    if found:
        if not IS_WINDOWS or Path(found).suffix.lower() in _WINDOWS_EXEC_SUFFIXES:
            return found
    suffixes = _WINDOWS_EXEC_SUFFIXES if IS_WINDOWS else ("",)
    for folder in extra_bin_dirs():
        for ext in suffixes:
            p = folder / f"{candidate}{ext}"
            try:
                if p.is_file() and (IS_WINDOWS or os.access(p, os.X_OK)):
                    return str(p)
            except OSError:
                continue
    return None


# Ordered list of built-in Agent backends surfaced in the SpiceOwl Web UI.
# Each ACP preset specifies ordered candidate command templates: the first whose
# binary exists on this machine is chosen automatically.
ACP_PRESETS: tuple[dict, ...] = (
    {
        "id": "gemini",
        "label": "Gemini (ACP)",
        "protocol": "acp",
        "description": "Google Gemini / Antigravity CLI（复用本机 Google 订阅或 Gemini 登录，支持 MCP 仿真工具与流式思考）。",
        "install_hint": "安装 Antigravity CLI（brew install --cask antigravity-cli）或 Gemini CLI，并在终端登录一次即可复用订阅。",
        "candidates": (
            ("gemini", "--acp"),
            ("agy", "acp"),
        ),
        "default_auth_method": "oauth-personal",
    },
    {
        "id": "codex",
        "label": "Codex（原生）",
        "protocol": "codex",
        "description": "OpenAI Codex App-Server 原生桥接（复用本机 ChatGPT Plus/Pro/Team 订阅与动态仿真工具）。",
        "install_hint": "安装 Codex CLI 并运行 codex login 即可复用本机订阅。",
        "candidates": (("codex", "app-server", "--listen", "stdio://"),),
        "default_auth_method": None,
    },
    {
        "id": "claude",
        "label": "Claude Code (ACP)",
        "protocol": "acp",
        "description": "Claude Code ACP 适配（优先使用官方 ACP 适配器，若本机已装原生 claude CLI 则零依赖启用内置 ACP 桥接，直接复用本机订阅）。",
        "install_hint": "安装 Claude Code CLI（claude）并在终端完成一次 claude auth login 即可直接接入，无需额外安装 Node/npm。",
        "candidates": (
            ("claude-agent-acp",),
            ("claude-code-acp",),
        ),
        "builtin_claude_cli_fallback": True,
        "default_auth_method": None,
    },
    {
        "id": "deepseek",
        "label": "DeepSeek Harness (ACP)",
        "protocol": "acp",
        "description": "DeepSeek 官方 Harness 原生 ACP 模式（复用本机 DeepSeek 账号登录态，支持 DeepSeek-V4.1-Flash / V4-Pro 与 HTTP MCP 仿真工具）。",
        "install_hint": "安装并打开 DeepSeek Harness 桌面端（或安装 dsh CLI）并登录 DeepSeek 账号即可一键接入。",
        "candidates": (("dsh", "--profile", "acp"),),
        "default_auth_method": None,
    },
    {
        "id": "cursor",
        "label": "Cursor (ACP)",
        "protocol": "acp",
        "description": "Cursor 官方 CLI 原生 ACP 模式（复用本机 Cursor Pro / Ultra / Teams 订阅与多模型能力）。",
        "install_hint": "安装 Cursor CLI（curl https://cursor.com/install -fsS | bash）并执行 agent login 即可通过 agent acp 接入。",
        "candidates": (
            ("cursor-agent", "acp"),
            ("agent", "acp"),
        ),
        "default_auth_method": None,
    },
    {
        "id": "opencode",
        "label": "OpenCode (ACP · DeepSeek / GLM / 通用)",
        "protocol": "acp",
        "description": "OpenCode 原生 ACP 模式（可挂接 DeepSeek、智谱 GLM Coding Plan、MiniMax、本地模型及内置免费模型）。",
        "install_hint": "安装 opencode 并配置模型 Provider 后即可通过 opencode acp 接入。",
        "candidates": (("opencode", "acp"),),
        "default_auth_method": None,
    },
    {
        "id": "kimi",
        "label": "Kimi CLI (ACP)",
        "protocol": "acp",
        "description": "月之暗面官方 Kimi Code CLI 原生 ACP 模式（复用 Kimi Code 订阅或 API Key）。",
        "install_hint": "安装 Kimi Code CLI（curl -LsSf https://code.kimi.com/install.sh | bash）并运行 kimi login 即可接入。",
        "candidates": (("kimi", "acp"),),
        "default_auth_method": None,
    },
    {
        "id": "zcode",
        "label": "ZCode (ACP)",
        "protocol": "acp",
        "description": "智谱 ZCode 桌面版自带的 Agent 运行时（通过 SpiceOwl 内置 ACP 桥接，复用本机 ZCode 里配置的模型 Provider 与插件，无需额外安装 Node/npm）。",
        "install_hint": "安装 ZCode 桌面版，并在 ZCode 设置中添加一个 API Key 模型 Provider 后即可接入。",
        "candidates": (),
        "builtin_zcode_runtime_fallback": True,
        "default_auth_method": None,
    },
)

PRESET_MAP: dict[str, dict] = {row["id"]: row for row in ACP_PRESETS}
KNOWN_BACKEND_IDS: frozenset[str] = frozenset(PRESET_MAP) | frozenset({"acp_custom"})


def _zcode_runtime():
    """Locate the bundled ZCode runtime (imported lazily: it looks up PATH through this module)."""
    from .zcode_runtime import find_zcode_runtime
    return find_zcode_runtime()


def _parse_operator_custom_command(custom_command: str | list[str] | tuple[str, ...] | None) -> list[str] | None:
    if custom_command is None:
        env_raw = (os.environ.get("SPICEOWL_ACP_COMMAND") or "").strip()
        if not env_raw:
            return None
        custom_command = env_raw
    if isinstance(custom_command, str):
        parts = shlex.split(custom_command.strip(), posix=not IS_WINDOWS)
        if IS_WINDOWS:
            parts = [
                w[1:-1] if len(w) >= 2 and w[0] == w[-1] and w[0] in ('"', "'") else w
                for w in parts
            ]
    elif isinstance(custom_command, (list, tuple)) and all(isinstance(p, str) for p in custom_command):
        parts = [p for p in custom_command if p]
    else:
        raise DomainError("ACP custom command must be a non-empty command string or argv list.", "acp_invalid_command")
    if not parts:
        return None
    exe = find_cli_executable(parts[0])
    if not exe:
        return None
    return [exe, *parts[1:]]


def resolve_acp_command(
    backend_id: str,
    *,
    custom_command: str | list[str] | tuple[str, ...] | None = None,
) -> tuple[list[str] | None, dict]:
    """Resolve the exact stdio argv for an ACP backend preset (or operator custom ACP command)."""
    bid = str(backend_id or "").strip().lower()
    if bid == "acp_custom":
        argv = _parse_operator_custom_command(custom_command)
        meta = {
            "id": "acp_custom",
            "label": "自定义 ACP Agent",
            "protocol": "acp",
            "description": "通过服务端 --acp-command 或 SPICEOWL_ACP_COMMAND 配置的任意标准 ACP Agent。",
            "install_hint": "启动时传入 --acp-command \"<your-agent> acp\" 或设置环境变量 SPICEOWL_ACP_COMMAND。",
            "default_auth_method": None,
        }
        return argv, meta
    preset = PRESET_MAP.get(bid)
    if preset is None or preset["protocol"] != "acp":
        raise DomainError(f"Unsupported ACP backend '{backend_id}'.", "acp_unknown_backend")
    for template in preset["candidates"]:
        exe = find_cli_executable(template[0])
        if exe:
            return [exe, *template[1:]], preset
    if preset.get("builtin_claude_cli_fallback"):
        claude_exe = find_cli_executable("claude")
        if claude_exe:
            return [console_python_executable(), "-X", "utf8", "-m", "spiceowl.acp_bridge.claude_acp"], preset
    if preset.get("builtin_zcode_runtime_fallback") and _zcode_runtime() is not None:
        return [console_python_executable(), "-X", "utf8", "-m", "spiceowl.acp_bridge.zcode_acp"], preset
    return None, preset


def discover_agent_backends(
    *,
    codex_executable: str | Path | None = None,
    acp_custom_command: str | list[str] | tuple[str, ...] | None = None,
) -> list[dict]:
    """Return all built-in Agent backends with local availability, without launching agent sessions."""
    out: list[dict] = []
    for preset in ACP_PRESETS:
        bid = preset["id"]
        if bid == "codex":
            exe = str(codex_executable) if codex_executable is not None else resolve_codex_executable(allow_package_query=False)
            installed = bool(exe)
            cmd_preview = f"{Path(exe).name} app-server" if exe else "codex app-server"
            out.append({
                "id": bid,
                "label": preset["label"],
                "protocol": "codex",
                "installed": installed,
                "command_preview": cmd_preview,
                "description": preset["description"],
                "install_hint": preset["install_hint"],
            })
        else:
            argv, _ = resolve_acp_command(bid)
            installed = bool(argv)
            if argv:
                if "-m" in argv and any(str(tok).endswith("claude_acp") for tok in argv):
                    cmd_preview = "claude (内置 ACP)"
                elif any(str(tok).endswith("zcode_acp") for tok in argv):
                    runtime = _zcode_runtime()
                    cmd_preview = f"{runtime.command_preview} (内置 ACP)" if runtime else "zcode app-server (内置 ACP)"
                else:
                    cmd_preview = " ".join([Path(argv[0]).name, *argv[1:]])
            else:
                cmd_preview = " ".join(preset["candidates"][0]) if preset.get("candidates") else "zcode app-server"
            out.append({
                "id": bid,
                "label": preset["label"],
                "protocol": "acp",
                "installed": installed,
                "command_preview": cmd_preview,
                "description": preset["description"],
                "install_hint": preset["install_hint"],
            })

    custom_argv, custom_meta = resolve_acp_command("acp_custom", custom_command=acp_custom_command)
    if custom_argv:
        out.append({
            "id": "acp_custom",
            "label": custom_meta["label"],
            "protocol": "acp",
            "installed": True,
            "command_preview": " ".join([Path(custom_argv[0]).name, *custom_argv[1:]]),
            "description": custom_meta["description"],
            "install_hint": custom_meta["install_hint"],
        })
    return out
