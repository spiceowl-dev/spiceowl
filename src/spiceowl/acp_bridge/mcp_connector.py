"""Persistent local Streamable HTTP MCP server helper, `spiceowl_open_ui`, and per-Agent MCP config installer.

Allows users to choose either:
- **ACP mode** (chat directly inside SpiceOwl's Web UI), OR
- **MCP mode** (keep chatting inside Cursor, Claude Code, Codex, Gemini/Antigravity,
  OpenCode, Kimi Code, or DeepSeek Harness while mounting SpiceOwl's live tools &
  opening SpiceOwl's browser/preview UI on demand).
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import webbrowser

from spiceowl import __version__
from spiceowl.agent_reference import MCP_GUIDANCE, mcp_tools
from spiceowl._platform import IS_WINDOWS, atomic_replace, chmod_private, popen_isolation_kwargs
from spiceowl.codex_bridge.bridge import MAX_RESULT_BYTES
from spiceowl.domain.common import DomainError


MCP_TOKEN_FILENAME = "mcp.token"
ALLOWED_UI_VIEWS = ("direct", "overview", "hosts", "quickstart", "agents")

MCP_STARTER_PROMPT = (
    "请调用 spiceowl_open_ui 工具打开 SpiceOwl 仿真工作台界面，在回复中给出返回的可点击链接"
    "（在 DeepSeek Harness / Cursor 等桌面客户端中点击或预览即可直接在内置浏览器侧边栏打开），"
    "并读取当前已连接的 EDA 服务器与仿真任务状态。"
)


def ensure_mcp_token(data_dir: str | Path) -> tuple[str, Path]:
    """Load or create a persistent owner-private bearer token for the local `/mcp` endpoint."""
    root = Path(data_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    token_path = root / MCP_TOKEN_FILENAME
    if token_path.is_symlink():
        raise DomainError("MCP token file cannot be a symbolic link.", "invalid_mcp_token")
    if token_path.is_file():
        existing = token_path.read_text(encoding="utf-8").strip()
        if len(existing) >= 24 and all(33 <= ord(c) <= 126 for c in existing):
            chmod_private(token_path, 0o600)
            return existing, token_path
    fresh = "spwmcp_" + secrets.token_urlsafe(32)
    tmp = token_path.with_name(f".{token_path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(fresh + "\n", encoding="utf-8", newline="\n")
    chmod_private(tmp, 0o600)
    atomic_replace(tmp, token_path)
    chmod_private(token_path, 0o600)
    return fresh, token_path


def build_ui_url(base_url: str, *, view: str = "direct", run_id: str | None = None) -> str:
    clean_base = str(base_url or "http://127.0.0.1:8765").rstrip("/")
    clean_view = str(view or "direct").strip().lower()
    if clean_view not in ALLOWED_UI_VIEWS:
        raise DomainError(f"Unsupported SpiceOwl UI view '{view}'. Choose one of: {', '.join(ALLOWED_UI_VIEWS)}.", "invalid_tool_arguments")
    if run_id:
        clean_run = str(run_id).strip()
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,179}", clean_run):
            raise DomainError("Invalid run_id for spiceowl_open_ui.", "invalid_tool_arguments")
        return f"{clean_base}/#{clean_view}"
    return f"{clean_base}/#{clean_view}"


def _open_system_browser(url: str) -> bool:
    """Open an HTTP(S) URL in the real OS browser, bypassing hijacked IDE `BROWSER` env vars."""
    target = str(url or "").strip()
    if not target.startswith(("http://", "https://")):
        raise DomainError("Refusing to open non-HTTP(S) URL in browser.", "invalid_tool_arguments")
    if sys.platform == "darwin":
        open_bin = "/usr/bin/open" if Path("/usr/bin/open").is_file() else (shutil.which("open") or "")
        if open_bin:
            proc = subprocess.Popen(
                [open_bin, target],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **popen_isolation_kwargs(),
            )
            # LaunchServices hands off to default browser and exits quickly; wait briefly to catch launch errors.
            try:
                rc = proc.wait(timeout=3.0)
                return rc == 0
            except subprocess.TimeoutExpired:
                return True
    elif IS_WINDOWS:
        startfile = getattr(os, "startfile", None)
        if callable(startfile):
            startfile(target)
            return True
    else:
        xdg = shutil.which("xdg-open")
        if xdg and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            subprocess.Popen(
                [xdg, target],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **popen_isolation_kwargs(),
            )
            return True
    return bool(webbrowser.open(target, new=2))


def open_spiceowl_ui(
    base_url: str,
    *,
    view: str = "direct",
    run_id: str | None = None,
    open_browser: bool = True,
    ui_patch_sink=None,
    browser_opener=None,
) -> dict:
    """Build exact SpiceOwl Web UI URL, optionally sync active view/run, and optionally open browser."""
    clean_view = str(view or "direct").strip().lower()
    url = build_ui_url(base_url, view=clean_view, run_id=run_id)
    if callable(ui_patch_sink):
        patch_payload: dict = {"page": clean_view}
        if run_id:
            patch_payload["selected_run_id"] = str(run_id).strip()
        try:
            ui_patch_sink("ui_configure", patch_payload)
        except Exception:
            pass
    opened = False
    open_error = None
    if open_browser:
        opener = browser_opener or _open_system_browser
        try:
            opened = bool(opener(url))
        except Exception as exc:
            open_error = str(exc)
    markdown_link = f"[🌐 在内置浏览器 / 浏览器中打开 SpiceOwl 仿真工作台]({url})"
    return {
        "ok": True,
        "url": url,
        "view": clean_view,
        "run_id": str(run_id).strip() if run_id else None,
        "browser_opened": opened,
        "browser_error": open_error,
        "markdown_link": markdown_link,
        "host_preview_instruction": (
            f"SpiceOwl Web UI is live at {url}. "
            "1) If this Agent client has a built-in Browser / Preview tool (e.g. Cursor, VS Code, T3 Code, Antigravity), "
            "call that tool to open this URL directly inside the built-in preview pane. "
            f"2) ALWAYS include the clickable Markdown link `{markdown_link}` prominently in your reply — "
            "in desktop clients such as DeepSeek Harness (which opens chat HTTP links in its right-sidebar built-in Browser by default), "
            "clicking that link opens SpiceOwl side-by-side inside the app immediately."
        ),
    }


MCP_ACCESS_MODES = ("read_only", "read_write")


def normalize_mcp_access_mode(mode: str | None = None, *, fallback_permission_mode: str = "safe") -> str:
    """Map MCP 2-tier modes (or legacy 3-tier ACP modes) into read_only / read_write.

    In MCP mode, per-call confirmation is owned by the external MCP client/harness
    (using standard tool annotations such as ``readOnlyHint``), so SpiceOwl only
    needs a clean 2-level boundary: ``read_only`` vs ``read_write``.
    """
    raw = str(mode or "").strip().lower()
    if raw in MCP_ACCESS_MODES:
        return raw
    if raw == "safe":
        return "read_only"
    if raw in ("supervised", "full_access", "full-access"):
        return "read_write"
    fb = str(fallback_permission_mode or "safe").strip().lower()
    if fb in ("read_write", "supervised", "full_access", "full-access"):
        return "read_write"
    return "read_only"


def dispatch_streamable_mcp_request(
    body: dict,
    *,
    definitions: list[dict],
    dispatch_tool,
    tool_policy,
    permission_mode_fn,
    ui_base_url: str,
) -> tuple[int, dict | None]:
    """Handle one MCP Streamable HTTP JSON-RPC 2.0 request.

    Returns ``(http_status, json_payload_or_none)``. Notifications return ``(202, None)``.
    """
    if not isinstance(body, dict):
        return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid JSON-RPC request"}}
    method = body.get("method")
    rid = body.get("id")
    params = body.get("params") if isinstance(body.get("params"), dict) else {}

    if rid is None:
        return 202, None

    if method == "initialize":
        proto = params.get("protocolVersion") if isinstance(params.get("protocolVersion"), str) else "2025-03-26"
        return 200, {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "spiceowl", "version": __version__},
                "instructions": MCP_GUIDANCE,
            },
        }

    if method == "ping":
        return 200, {"jsonrpc": "2.0", "id": rid, "result": {}}

    if method == "tools/list":
        tools_payload = []
        for row in definitions:
            item = {
                "name": row["name"],
                "description": str(row.get("description") or ""),
                "inputSchema": copy.deepcopy(row.get("inputSchema") or {"type": "object", "properties": {}}),
            }
            if isinstance(row.get("annotations"), dict):
                item["annotations"] = copy.deepcopy(row["annotations"])
            tools_payload.append(item)
        return 200, {"jsonrpc": "2.0", "id": rid, "result": {"tools": mcp_tools(tools_payload)}}

    if method == "resources/list":
        return 200, {"jsonrpc": "2.0", "id": rid, "result": {"resources": []}}

    if method == "prompts/list":
        return 200, {"jsonrpc": "2.0", "id": rid, "result": {"prompts": []}}

    if method == "tools/call":
        tname = params.get("name")
        targs = params.get("arguments")
        if targs is None:
            targs = {}
        if not isinstance(tname, str) or not tname.strip() or not isinstance(targs, dict):
            return 200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "Invalid tools/call arguments"}}
        name = tname.strip()
        known = {row["name"] for row in definitions}
        if name not in known or dispatch_tool is None:
            return 200, {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"code": "tool_unavailable", "message": f"Unknown SpiceOwl tool: {name}"}, ensure_ascii=False)}],
                    "isError": True,
                },
            }

        policy = tool_policy(name, copy.deepcopy(targs)) if callable(tool_policy) else "read"
        if policy == "deny":
            return 200, {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"code": "tool_denied", "message": "Tool denied by SpiceOwl policy."}, ensure_ascii=False)}],
                    "isError": True,
                },
            }

        raw_perm = str(permission_mode_fn() or "read_only") if callable(permission_mode_fn) else "read_only"
        access_mode = normalize_mcp_access_mode(raw_perm)
        if policy == "approval" and access_mode == "read_only":
            ui_url = build_ui_url(ui_base_url, view="direct")
            return 200, {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{
                        "type": "text",
                        "text": json.dumps({
                            "code": "mcp_write_requires_elevated_mode",
                            "mcp_access_mode": "read_only",
                            "message": (
                                f"SpiceOwl MCP 当前处于「只读 (read_only)」模式，已拦截写/远程执行操作（{name}）。"
                                f"请先在 SpiceOwl 网页（{ui_url}）将 MCP 权限切换为「读写 (read_write)」后重试（具体调用确认由外部客户端管理）。"
                            ),
                            "ui_url": ui_url,
                        }, ensure_ascii=False),
                    }],
                    "isError": True,
                },
            }

        try:
            ctx = {"source": "external_mcp", "call_id": f"ext-mcp-{secrets.token_hex(5)}"}
            res = dispatch_tool(name, copy.deepcopy(targs), context=ctx)
            text = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, default=str)
            if len(text.encode("utf-8")) > MAX_RESULT_BYTES:
                text = json.dumps({"truncated": True, "preview": text[: MAX_RESULT_BYTES // 2]}, ensure_ascii=False)
            return 200, {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"content": [{"type": "text", "text": text}], "isError": False},
            }
        except DomainError as exc:
            err = {"code": exc.code, "message": str(exc)}
            return 200, {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"content": [{"type": "text", "text": json.dumps(err, ensure_ascii=False)}], "isError": True},
            }
        except Exception as exc:
            err = {"code": "tool_failed", "message": str(exc)}
            return 200, {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"content": [{"type": "text", "text": json.dumps(err, ensure_ascii=False)}], "isError": True},
            }

    return 200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


# ---------------------------------------------------------------------------
# Per-Agent MCP Client Config Discovery & Safe One-Click Installer
# ---------------------------------------------------------------------------

_CODEX_BEGIN = "# --- spiceowl-mcp-begin ---"
_CODEX_END = "# --- spiceowl-mcp-end ---"

_DESKTOP_APPS: dict[str, tuple[str, str]] = {
    "cursor": ("Cursor", "/Applications/Cursor.app"),
    "deepseek": ("DeepSeek Harness", "/Applications/DeepSeek Harness.app"),
    "kimi": ("Kimi", "/Applications/Kimi.app"),
}


def _yaml_quote(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _dsh_spiceowl_server_lines(indent: int, mcp_url: str, token: str) -> list[str]:
    p0 = " " * indent
    p1 = " " * (indent + 2)
    p2 = " " * (indent + 4)
    return [
        f"{p0}spiceowl:",
        f"{p1}transport: streamable-http",
        f"{p1}url: {_yaml_quote(mcp_url)}",
        f"{p1}headers:",
        f"{p2}Authorization: {_yaml_quote(f'Bearer {token}')}",
        f"{p1}enabled: true",
    ]


def _dsh_mcp_block(mcp_url: str, token: str) -> str:
    lines = [
        "- id: mcp-manager",
        '  name: "@deepseek-ai/dsh-mcp-manager"',
        "  config:",
        "    servers:",
        *_dsh_spiceowl_server_lines(6, mcp_url, token),
    ]
    return "\n".join(lines) + "\n"


def _find_dsh_mcp_manager_span(lines: list[str]) -> tuple[int, int] | None:
    """Locate the line span ``[start, end)`` of the top-level ``- id: mcp-manager`` YAML item."""
    item_starts = [i for i, line in enumerate(lines) if re.match(r"^-\s+", line)]
    for idx, start in enumerate(item_starts):
        raw_end = item_starts[idx + 1] if idx + 1 < len(item_starts) else len(lines)
        end = raw_end
        while end > start and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
            end -= 1
        chunk = lines[start:end]
        if any(
            re.match(r"^(?:-\s+|\s+)id:\s*['\"]?mcp-manager['\"]?\s*(?:#.*)?$", ln)
            for ln in chunk
        ):
            return start, end
    return None


def _dsh_strip_spiceowl_from_entry(entry_lines: list[str]) -> tuple[list[str], bool, bool]:
    """Remove only `spiceowl` under `config.servers` in a `mcp-manager` YAML entry.

    Returns ``(updated_lines, removed_spiceowl, safe_to_drop_whole_entry)``.
    """
    cfg_idx = None
    cfg_indent = 0
    for i, ln in enumerate(entry_lines):
        m = re.match(r"^(\s+)config:\s*(\{\}\s*)?(?:#.*)?$", ln)
        if m:
            cfg_idx = i
            cfg_indent = len(m.group(1))
            break
    if cfg_idx is None:
        return list(entry_lines), False, False

    cfg_end = len(entry_lines)
    for i in range(cfg_idx + 1, len(entry_lines)):
        s = entry_lines[i].strip()
        if not s or s.startswith("#"):
            continue
        if (len(entry_lines[i]) - len(entry_lines[i].lstrip(" "))) <= cfg_indent:
            cfg_end = i
            break

    srv_idx = None
    srv_indent = 0
    other_cfg_keys = False
    for i in range(cfg_idx + 1, cfg_end):
        s = entry_lines[i].strip()
        if not s or s.startswith("#"):
            continue
        ind = len(entry_lines[i]) - len(entry_lines[i].lstrip(" "))
        m = re.match(r"^(\s+)servers:\s*(\{\}\s*)?(?:#.*)?$", entry_lines[i])
        if m and srv_idx is None:
            srv_idx = i
            srv_indent = len(m.group(1))
        elif srv_idx is None or ind <= srv_indent:
            if ind > cfg_indent and ":" in s and not s.startswith("-"):
                if srv_idx is None or ind == srv_indent:
                    other_cfg_keys = True
    if srv_idx is None:
        return list(entry_lines), False, False

    srv_end = cfg_end
    for i in range(srv_idx + 1, cfg_end):
        s = entry_lines[i].strip()
        if not s or s.startswith("#"):
            continue
        if (len(entry_lines[i]) - len(entry_lines[i].lstrip(" "))) <= srv_indent:
            srv_end = i
            break

    out = list(entry_lines[: srv_idx + 1])
    removed = False
    other_servers = False
    i = srv_idx + 1
    while i < srv_end:
        ln = entry_lines[i]
        s = ln.strip()
        if not s or s.startswith("#"):
            out.append(ln)
            i += 1
            continue
        ind = len(ln) - len(ln.lstrip(" "))
        m_spw = re.match(r"^(\s+)['\"]?spiceowl['\"]?:\s*(?:#.*)?$", ln)
        if m_spw and ind > srv_indent:
            removed = True
            spw_ind = len(m_spw.group(1))
            i += 1
            while i < srv_end:
                nxt = entry_lines[i]
                ns = nxt.strip()
                if not ns:
                    i += 1
                    continue
                if (len(nxt) - len(nxt.lstrip(" "))) > spw_ind:
                    i += 1
                    continue
                break
            continue
        if ind > srv_indent and ":" in s:
            other_servers = True
        out.append(ln)
        i += 1
    out.extend(entry_lines[srv_end:])
    safe_to_drop = removed and (not other_servers) and (not other_cfg_keys)
    return out, removed, safe_to_drop


def _dsh_has_spiceowl(raw: str) -> bool:
    lines = raw.splitlines()
    span = _find_dsh_mcp_manager_span(lines)
    if span is None:
        return False
    _, removed, _ = _dsh_strip_spiceowl_from_entry(lines[span[0]:span[1]])
    return removed


def _dsh_upsert_spiceowl(existing: str, mcp_url: str, token: str) -> str:
    raw = existing.replace("\r\n", "\n")
    lines = raw.splitlines()
    # Replace bare empty-array placeholder `[]` if that's the only YAML body.
    non_comment = [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    if non_comment == ["[]"]:
        lines = [ln for ln in lines if ln.strip() != "[]"]
    span = _find_dsh_mcp_manager_span(lines)
    if span is None:
        cleaned = "\n".join(lines).rstrip()
        block = _dsh_mcp_block(mcp_url, token)
        return (cleaned + "\n" if cleaned else "") + block

    start, end = span
    entry, _, _ = _dsh_strip_spiceowl_from_entry(lines[start:end])

    # Insert updated `spiceowl:` entry inside existing `config.servers`.
    cfg_idx = next((i for i, ln in enumerate(entry) if re.match(r"^\s+config:\s*(\{\}\s*)?(?:#.*)?$", ln)), None)
    if cfg_idx is None:
        entry.extend([
            "  config:",
            "    servers:",
            *_dsh_spiceowl_server_lines(6, mcp_url, token),
        ])
    else:
        cfg_ind = len(entry[cfg_idx]) - len(entry[cfg_idx].lstrip(" "))
        if re.match(r"^\s+config:\s*\{\}\s*(?:#.*)?$", entry[cfg_idx]):
            entry[cfg_idx] = " " * cfg_ind + "config:"
        cfg_end = len(entry)
        for i in range(cfg_idx + 1, len(entry)):
            s = entry[i].strip()
            if s and not s.startswith("#") and (len(entry[i]) - len(entry[i].lstrip(" "))) <= cfg_ind:
                cfg_end = i
                break
        srv_idx = next(
            (i for i in range(cfg_idx + 1, cfg_end) if re.match(r"^\s+servers:\s*(\{\}\s*)?(?:#.*)?$", entry[i])),
            None,
        )
        if srv_idx is None:
            srv_ind = cfg_ind + 2
            insert_block = [" " * srv_ind + "servers:", *_dsh_spiceowl_server_lines(srv_ind + 2, mcp_url, token)]
            entry[cfg_end:cfg_end] = insert_block
        else:
            srv_ind = len(entry[srv_idx]) - len(entry[srv_idx].lstrip(" "))
            if re.match(r"^\s+servers:\s*\{\}\s*(?:#.*)?$", entry[srv_idx]):
                entry[srv_idx] = " " * srv_ind + "servers:"
            srv_end = cfg_end
            for i in range(srv_idx + 1, cfg_end):
                s = entry[i].strip()
                if s and not s.startswith("#") and (len(entry[i]) - len(entry[i].lstrip(" "))) <= srv_ind:
                    srv_end = i
                    break
            child_ind = srv_ind + 2
            for i in range(srv_idx + 1, srv_end):
                s = entry[i].strip()
                if s and not s.startswith("#"):
                    child_ind = len(entry[i]) - len(entry[i].lstrip(" "))
                    break
            entry[srv_end:srv_end] = _dsh_spiceowl_server_lines(child_ind, mcp_url, token)

    merged = lines[:start] + entry + lines[end:]
    return "\n".join(merged).rstrip() + "\n"


def _dsh_remove_spiceowl(existing: str) -> tuple[str, bool]:
    raw = existing.replace("\r\n", "\n")
    lines = raw.splitlines()
    span = _find_dsh_mcp_manager_span(lines)
    if span is None:
        return existing, False
    start, end = span
    updated_entry, removed, drop_whole = _dsh_strip_spiceowl_from_entry(lines[start:end])
    if not removed:
        return existing, False
    if drop_whole:
        del_start, del_end = start, end
        if del_start > 0 and lines[del_start - 1].strip() == _CODEX_BEGIN:
            del_start -= 1
        if del_end < len(lines) and lines[del_end].strip() == _CODEX_END:
            del_end += 1
        merged = lines[:del_start] + lines[del_end:]
    else:
        merged = lines[:start] + updated_entry + lines[end:]
    text = "\n".join(merged).rstrip()
    return (text + "\n" if text else ""), True


def _client_config_target(backend_id: str, home_dir: Path) -> tuple[Path | None, str, str]:
    """Return ``(file_path, format_kind, tilde_display)`` for an allowlisted backend."""
    bid = str(backend_id or "").strip().lower()
    if bid == "cursor":
        return home_dir / ".cursor" / "mcp.json", "json_mcp_servers", "~/.cursor/mcp.json"
    if bid == "claude":
        return home_dir / ".claude.json", "json_claude", "~/.claude.json"
    if bid == "gemini":
        return home_dir / ".gemini" / "settings.json", "json_gemini", "~/.gemini/settings.json"
    if bid == "codex":
        return home_dir / ".codex" / "config.toml", "toml_codex", "~/.codex/config.toml"
    if bid == "opencode":
        return home_dir / ".config" / "opencode" / "opencode.json", "json_opencode", "~/.config/opencode/opencode.json"
    if bid == "kimi":
        return home_dir / ".kimi" / "mcp.json", "json_mcp_servers", "~/.kimi/mcp.json"
    if bid == "deepseek":
        return (
            home_dir / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml",
            "yaml_dsh",
            "~/.dsh/profiles/desktop/cordis.patch.yml",
        )
    raise DomainError(f"Unsupported MCP target backend: {backend_id!r}.", "mcp_unknown_backend")


def _is_entry_configured(path: Path | None, fmt: str) -> bool:
    if path is None or not path.is_file() or path.is_symlink():
        return False
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return False
    if fmt == "toml_codex":
        return bool(re.search(r"^\s*\[mcp_servers\.spiceowl\]\s*$", raw, re.MULTILINE))
    if fmt == "yaml_dsh":
        return _dsh_has_spiceowl(raw)
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    if fmt == "json_opencode":
        return isinstance(data.get("mcp"), dict) and "spiceowl" in data["mcp"]
    return isinstance(data.get("mcpServers"), dict) and "spiceowl" in data["mcpServers"]


def _entry_for_format(fmt: str, mcp_url: str, token: str) -> tuple[str, dict | str]:
    if fmt == "json_claude":
        entry = {"type": "http", "url": mcp_url, "headers": {"Authorization": f"Bearer {token}"}}
        return json.dumps({"mcpServers": {"spiceowl": entry}}, indent=2, ensure_ascii=False), entry
    if fmt == "json_gemini":
        entry = {"httpUrl": mcp_url, "headers": {"Authorization": f"Bearer {token}"}}
        return json.dumps({"mcpServers": {"spiceowl": entry}}, indent=2, ensure_ascii=False), entry
    if fmt == "json_opencode":
        entry = {"type": "remote", "url": mcp_url, "headers": {"Authorization": f"Bearer {token}"}}
        return json.dumps({"mcp": {"spiceowl": entry}}, indent=2, ensure_ascii=False), entry
    if fmt == "toml_codex":
        esc_url = mcp_url.replace("\\", "\\\\").replace('"', '\\"')
        esc_tok = token.replace("\\", "\\\\").replace('"', '\\"')
        block = (
            f"{_CODEX_BEGIN}\n"
            "[mcp_servers.spiceowl]\n"
            f'url = "{esc_url}"\n'
            f'http_headers = {{ Authorization = "Bearer {esc_tok}" }}\n'
            f"{_CODEX_END}\n"
        )
        return block.strip(), block
    if fmt == "yaml_dsh":
        block = _dsh_mcp_block(mcp_url, token)
        return block.strip(), block
    # json_mcp_servers (Cursor, Kimi)
    entry = {"url": mcp_url, "headers": {"Authorization": f"Bearer {token}"}}
    return json.dumps({"mcpServers": {"spiceowl": entry}}, indent=2, ensure_ascii=False), entry


def _cli_snippet_for_backend(backend_id: str, mcp_url: str, token: str) -> str:
    if backend_id == "claude":
        return f'claude mcp add --transport http --scope user spiceowl "{mcp_url}" --header "Authorization: Bearer {token}"'
    if backend_id == "codex":
        return f'codex mcp add spiceowl --url "{mcp_url}"'
    return ""


def _resolve_desktop_app(backend_id: str) -> tuple[str, str] | None:
    """Resolve an installed desktop Agent app path across macOS and Windows."""
    app_info = _DESKTOP_APPS.get(backend_id)
    if app_info is None:
        return None
    app_name, mac_path = app_info
    if sys.platform == "darwin":
        return (app_name, mac_path) if Path(mac_path).is_dir() else None
    if IS_WINDOWS:
        la = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        pf = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
        win_candidates: dict[str, tuple[Path, ...]] = {
            "cursor": (
                la / "Programs" / "cursor" / "Cursor.exe",
                pf / "cursor" / "Cursor.exe",
            ),
            "deepseek": (
                la / "Programs" / "DeepSeek Harness" / "DeepSeek Harness.exe",
                la / "Programs" / "deepseek-harness" / "DeepSeek Harness.exe",
                pf / "DeepSeek Harness" / "DeepSeek Harness.exe",
            ),
            "kimi": (
                la / "Programs" / "Kimi" / "Kimi.exe",
                pf / "Kimi" / "Kimi.exe",
            ),
        }
        for cand in win_candidates.get(backend_id, ()):
            try:
                if cand.is_file():
                    return (app_name, str(cand))
            except OSError:
                continue
    return None


def _preview_hint_for_backend(backend_id: str, ui_url: str) -> str:
    if backend_id == "deepseek":
        shortcut = "Ctrl+T" if IS_WINDOWS else "Cmd+T"
        return (
            f"DeepSeek Harness 桌面端内置右侧浏览器（按 {shortcut} 输入 {ui_url}/#direct，"
            "或在对话中直接点击 Agent 返回的链接即可在应用右侧内置打开并实时同步网表与报告）；"
            "同时 spiceowl_open_ui 也会立即唤起系统默认浏览器。"
        )
    if backend_id in ("cursor", "gemini"):
        return (
            "支持内置浏览器/预览面板；勾选后发送开场指令，Agent 调用 spiceowl_open_ui "
            "将返回内嵌预览指引与可点击链接，并自动唤起浏览器实时同步网表与报告。"
        )
    return "该客户端为终端 CLI；调用 spiceowl_open_ui 将一键唤起系统默认浏览器并精准跳到当前仿真页或报告。"


def build_mcp_setup_payload(
    *,
    mcp_url: str,
    ui_url: str,
    token: str,
    tool_count: int,
    permission_mode: str,
    mcp_access_mode: str | None = None,
    home_dir: Path | None = None,
) -> dict:
    """Build live MCP gateway status + per-backend installation state and snippets."""
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    eff_access = normalize_mcp_access_mode(mcp_access_mode, fallback_permission_mode=permission_mode)
    clients: dict[str, dict] = {}
    for bid in ("gemini", "codex", "claude", "deepseek", "cursor", "opencode", "kimi"):
        target_path, fmt, display_path = _client_config_target(bid, home)
        snippet, _ = _entry_for_format(fmt, mcp_url, token)
        app_info = _DESKTOP_APPS.get(bid)
        app_available = _resolve_desktop_app(bid) is not None
        clients[bid] = {
            "id": bid,
            "configured": _is_entry_configured(target_path, fmt),
            "can_install": target_path is not None,
            "config_path": display_path,
            "format": fmt,
            "config_snippet": snippet,
            "cli_snippet": _cli_snippet_for_backend(bid, mcp_url, token),
            "supports_inline_browser_preview": bid in ("cursor", "gemini", "deepseek"),
            "inline_preview_hint": _preview_hint_for_backend(bid, ui_url),
            "can_launch_app": app_available,
            "desktop_app_name": app_info[0] if app_info else None,
            "starter_prompt": MCP_STARTER_PROMPT,
        }
    return {
        "schema": "spiceowl.mcp-setup.v1",
        "enabled": True,
        "mcp_url": mcp_url,
        "ui_url": ui_url,
        "tool_count": int(tool_count),
        "permission_mode": permission_mode,
        "mcp_access_mode": eff_access,
        "mcp_access_modes": list(MCP_ACCESS_MODES),
        "writes_allowed": eff_access == "read_write",
        "starter_prompt": MCP_STARTER_PROMPT,
        "clients": clients,
    }


def _backup_if_needed(path: Path) -> str | None:
    if not path.is_file():
        return None
    bak = path.with_name(path.name + ".spiceowl.bak")
    if not bak.exists():
        shutil.copy2(path, bak)
    return bak.name


def _write_private_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".spiceowl.{secrets.token_hex(4)}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    chmod_private(tmp, 0o600)
    atomic_replace(tmp, path)
    chmod_private(path, 0o600)


def install_mcp_config(
    backend_id: str,
    *,
    mcp_url: str,
    token: str,
    home_dir: Path | None = None,
) -> dict:
    """Safely install or update SpiceOwl's MCP server entry inside an allowlisted Agent's config file."""
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    target_path, fmt, display_path = _client_config_target(backend_id, home)
    if target_path is None:
        raise DomainError(
            f"{backend_id} 暂不支持自动写入配置文件，请直接复制下方 MCP JSON 配置粘贴到对应客户端中。",
            "mcp_install_unsupported",
        )
    if target_path.is_symlink():
        raise DomainError(f"Refusing to overwrite symlinked config file: {display_path}", "mcp_symlink_refused")

    backup_name = _backup_if_needed(target_path)
    _, entry = _entry_for_format(fmt, mcp_url, token)

    if fmt == "toml_codex":
        assert isinstance(entry, str)
        existing = target_path.read_text(encoding="utf-8") if target_path.is_file() else ""
        # Remove any previous delimited block or bare [mcp_servers.spiceowl] section
        cleaned = re.sub(
            rf"{re.escape(_CODEX_BEGIN)}.*?{re.escape(_CODEX_END)}\n?",
            "",
            existing,
            flags=re.DOTALL,
        )
        cleaned = re.sub(
            r"(?ms)^\[mcp_servers\.spiceowl\]\s*\n(?:(?!^\[).*\n?)*",
            "",
            cleaned,
        ).rstrip()
        updated = (cleaned + "\n\n" if cleaned else "") + entry
        _write_private_atomic(target_path, updated)
    elif fmt == "yaml_dsh":
        existing = target_path.read_text(encoding="utf-8") if target_path.is_file() else ""
        updated = _dsh_upsert_spiceowl(existing, mcp_url, token)
        _write_private_atomic(target_path, updated)
    else:
        assert isinstance(entry, dict)
        if target_path.is_file():
            raw = target_path.read_text(encoding="utf-8").strip()
            if raw:
                try:
                    data = json.loads(raw)
                except ValueError as exc:
                    raise DomainError(f"现有配置文件 {display_path} 不是合法 JSON，已放弃写入以防损坏：{exc}", "mcp_config_parse_error") from None
                if not isinstance(data, dict):
                    raise DomainError(f"现有配置文件 {display_path} 根节点必须是 JSON 对象。", "mcp_config_parse_error")
            else:
                data = {}
        else:
            data = {}
        root_key = "mcp" if fmt == "json_opencode" else "mcpServers"
        section = data.get(root_key)
        if section is None:
            section = {}
        if not isinstance(section, dict):
            raise DomainError(f"配置文件 {display_path} 的 `{root_key}` 字段不是对象，已放弃写入。", "mcp_config_parse_error")
        section = dict(section)
        section["spiceowl"] = entry
        data[root_key] = section
        _write_private_atomic(target_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "backend": str(backend_id).strip().lower(),
        "installed": True,
        "config_path": display_path,
        "backup_file": backup_name,
        "mcp_url": mcp_url,
    }


def uninstall_mcp_config(backend_id: str, *, home_dir: Path | None = None) -> dict:
    """Safely remove only SpiceOwl's MCP entry from an allowlisted Agent's config file."""
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    target_path, fmt, display_path = _client_config_target(backend_id, home)
    if target_path is None or not target_path.is_file() or target_path.is_symlink():
        return {"ok": True, "backend": str(backend_id).strip().lower(), "removed": False, "config_path": display_path}

    removed = False
    if fmt == "toml_codex":
        existing = target_path.read_text(encoding="utf-8")
        cleaned = re.sub(
            rf"{re.escape(_CODEX_BEGIN)}.*?{re.escape(_CODEX_END)}\n?",
            "",
            existing,
            flags=re.DOTALL,
        )
        cleaned = re.sub(
            r"(?ms)^\[mcp_servers\.spiceowl\]\s*\n(?:(?!^\[).*\n?)*",
            "",
            cleaned,
        )
        if cleaned != existing:
            removed = True
            _write_private_atomic(target_path, cleaned.rstrip() + ("\n" if cleaned.strip() else ""))
    elif fmt == "yaml_dsh":
        existing = target_path.read_text(encoding="utf-8")
        updated, removed = _dsh_remove_spiceowl(existing)
        if removed:
            _write_private_atomic(target_path, updated)
    else:
        raw = target_path.read_text(encoding="utf-8").strip()
        if raw:
            try:
                data = json.loads(raw)
            except ValueError:
                return {"ok": True, "backend": str(backend_id).strip().lower(), "removed": False, "config_path": display_path}
            root_key = "mcp" if fmt == "json_opencode" else "mcpServers"
            if isinstance(data, dict) and isinstance(data.get(root_key), dict) and "spiceowl" in data[root_key]:
                data[root_key].pop("spiceowl", None)
                removed = True
                _write_private_atomic(target_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    return {"ok": True, "backend": str(backend_id).strip().lower(), "removed": removed, "config_path": display_path}


def launch_agent_desktop_app(backend_id: str) -> dict:
    """Launch an installed desktop Agent app (Cursor / DeepSeek Harness / Kimi) on macOS or Windows."""
    bid = str(backend_id or "").strip().lower()
    app_info = _DESKTOP_APPS.get(bid)
    if app_info is None:
        raise DomainError(f"Backend '{bid}' is a terminal CLI; launch it directly in your terminal.", "mcp_no_desktop_app")
    resolved = _resolve_desktop_app(bid)
    if resolved is None:
        raise DomainError(f"未在本机找到 {app_info[0]} 桌面应用。", "mcp_desktop_app_missing")
    app_name, app_path = resolved
    if IS_WINDOWS:
        startfile = getattr(os, "startfile", None)
        if callable(startfile):
            startfile(app_path)
        else:
            subprocess.Popen(
                [app_path],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **popen_isolation_kwargs(),
            )
    else:
        subprocess.Popen(
            ["/usr/bin/open", "-a", app_path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **popen_isolation_kwargs(),
        )
    return {"ok": True, "backend": bid, "launched": True, "app_name": app_name}
