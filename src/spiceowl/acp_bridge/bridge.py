"""Universal Agent Client Protocol (ACP v1) bridge for SpiceOwl.

Connects any ACP-compliant Agent CLI (Gemini / Antigravity, Claude Code ACP,
OpenCode, Kimi CLI, Qwen Code, Goose, or custom ACP command) to SpiceOwl's
existing Web UI event stream, human approval cards, model selector, and live
simulation/waveform tools (via the zero-dependency stdio MCP gateway).
"""

from __future__ import annotations

import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time
from uuid import uuid4

from spiceowl import __version__
from spiceowl._platform import IS_WINDOWS, console_python_executable
from spiceowl.codex_bridge.bridge import (
    ACTIVE,
    INSTRUCTIONS as _CODEX_INSTRUCTIONS_SAFE,
    INSTRUCTIONS_FULL_ACCESS as _CODEX_INSTRUCTIONS_FULL_ACCESS,
    INSTRUCTIONS_SUPERVISED as _CODEX_INSTRUCTIONS_SUPERVISED,
    MAX_EVENT_BYTES,
    MAX_EVENT_HISTORY,
    MAX_EVENTS,
    MAX_RESULT_BYTES,
    MAX_TOOL_ARGUMENT_BYTES,
    PERMISSION_MODES,
    _check,
    _digest,
    _id,
    _safe,
)
from spiceowl.codex_bridge.transcript import TranscriptArchive
from spiceowl.codex_bridge.transport import BridgeError
from spiceowl.domain.common import DomainError, utcnow

from .presets import augmented_path_env, resolve_acp_command
from .transport import AcpStdioTransport


AcpError = BridgeError

ACP_PROTOCOL_VERSION = 1
_PROMPT_TIMEOUT_SECONDS = 900.0
_APPROVAL_WAIT_SECONDS = 300.0
_MAX_FS_READ_BYTES = 2 * 1024 * 1024

_ACP_FAST_PATH_ADDENDUM = (
    "\nACP MCP & Speed Rules:\n"
    "- Tool Names: all SpiceOwl & ChipDock tools listed above (`chipdock_workbench`, `spiceowl_library_browse`, "
    "`spiceowl_library_open`, `spiceowl_ui_configure`, `spiceowl_direct_read`, `spiceowl_direct_control`, "
    "`spiceowl_list_hosts`, `spiceowl_recommend_hosts`, `spiceowl_adctools`, etc.) are attached via the `spiceowl` MCP server. "
    "This guidance, the SpiceOwl skills and the `[AInalog 工作台上下文]` block quote them by short name, yet many agents namespace "
    "MCP tools (for example `mcp__spiceowl__chipdock_workbench` on ZCode): always call the exact name shown in your own tool list. "
    "If a call fails with `Tool not found`, retry with the `mcp__spiceowl__` prefix. A failed tool call never means the ChipDock "
    "integration is missing, so NEVER tell the user to switch to another session.\n"
    "- 1-Shot AInalog/ChipDock Workbench Fast Path (`chipdock-workbench-ops` / `chipdock-window-orchestration`): To create a clean brand-new circuit project (`new_project`), switch projects (`switch_project`), push/edit an RNL/Spectre schematic (`load_rnl`, checking returned `render_receipt` diagnostics for 0 errors), edit design variables (`VDD`/`W1`/etc.), load waveforms, toggle DC back-annotation, dynamically open/close/preset-switch Dockview windows across workflow stages (`manage_panels`), log structured circuit-iteration major milestones (`log_milestone` with `version`, `title`, `status`, `reason_unmet`, `circuit_changes`, `metrics`, `run_id`, `steps`), or focus panels, call `chipdock_workbench` ONCE (zero approval). NEVER run shell `commandExecution` to search or modify browser state!\n"
    "- Live Debug Waveforms & Agent-Curated Final Views (`chipdock-live-waveform-story`): During debugging, ALWAYS push the exact waveform currently being diagnosed via 1-call `chipdock_workbench(operation=\"open_waveforms\", arguments={\"mode\": \"debug\", \"title\": \"...\", \"focus_reason\": \"...\", ...})` (low PM -> STB Bode with PM/UGBW markers; noise -> log-log Noise PSD; settling -> zoomed TRAN; PVT -> multi-corner `runs=[...]` overlay). At signoff, YOU freely decide which final waveforms matter (never hardcoded; typically 3–5 for small circuits, strict max <=10) via `open_waveforms(mode=\"gallery\", views=[...], specs=[...])` AND matching `render_fast_report(plots=[...])`.\n"
    "- Circuit VCS, Testbench-as-CI, Milestone PRs & Instant Rollback (`spiceowl-circuit-vcs-ci`): Persist every testbench + spec sheet as executable Testbench CI via 1-call `chipdock_workbench(operation=\"save_tb_ci\", ...)`; submit a diffable Pull Request reusing major milestone descriptions/labels on every circuit revision (`submit_pr` or `log_milestone(..., submit_pr=true)`); evaluate CI gates via `run_tb_ci`; and inspect `list_versions` or execute non-destructive `rollback_version` whenever a revision regresses specs or the user asks to restore a previous version.\n"
    "- Web-Clickable High-Craft HTML Reports & <=45s Delivery (`spiceowl-analog-design-loop` + `spiceowl-pdk-profile-cache` + `spiceowl-analog-measure-templates` + `spiceowl-pvt-mc-signoff` + `spiceowl-sim-report-fast`): Reuse local `~/.local/state/spiceowl/pdk_profiles/` cards (never in git), pack `dcOp`+`dcOpInfo`+`stb`/`ac`+`noise`+`tran` in one netlist (prefer `psfbin`; PSF ASCII also natively supports `stb`/`noise`), run multi-corner PVT in parallel via `batch_prepare`+`batch_dispatch`, and once verified deliver in 3 steps (<=45s): final curated `open_waveforms(mode=\"gallery\")` & DC annotation -> 1-call `render_fast_report`/`render_fast_scope_report` (populating `spec_table`, `iterations`, `tables`, honest `dimensions`, and Agent-curated `plots` <=10) -> final `log_milestone` + returned `markdown_link`. NEVER grep SpiceOwl source, hand-draw static schematic SVGs, run redundant binary-vs-ASCII cross-checks, or do unasked `scp`/zip/`README.md` rituals.\n"
    "- 1-Shot Library Open Fast Path: When `spiceowl_library_browse(operation=\"find\", query=...)` returns a clear "
    "top `schematic` or `netlist` match (`matches[0]` with `path` and `cds_lib`), IMMEDIATELY call "
    "`spiceowl_library_open` on that match (it automatically syncs the schematic to ChipDock's canvas too)—NEVER run a second `find` or full directory scan just to double-check "
    "abbreviated or fuzzy cell names (e.g., `tb_opamp` -> `tb_opamp_ac`).\n"
    "- Keep chain-of-thought concise for routine operations (ChipDock project/var/waveform ops, library lookup/open, UI tweaks, watch toggle, status checks): "
    "execute the minimal 1-2 tool calls right away and reply briefly with concrete facts.\n"
)


def _acp_system_guidance(permission_mode: str) -> str:
    if permission_mode == "full_access":
        base = _CODEX_INSTRUCTIONS_FULL_ACCESS
    elif permission_mode == "supervised":
        base = _CODEX_INSTRUCTIONS_SUPERVISED
    else:
        base = _CODEX_INSTRUCTIONS_SAFE
    return f"[SpiceOwl System Guidance]\n{base.strip()}{_ACP_FAST_PATH_ADDENDUM}[/SpiceOwl System Guidance]"


_EFFORT_SUFFIX_ORDER = {
    "-minimal": 0,
    "-low": 1,
    "-medium": 2,
    "-high": 3,
    "-xhigh": 4,
    "-max": 5,
}


def _sort_acp_models(models: list[dict]) -> list[dict]:
    """Within effort-tiered model families (e.g. *-low/*-medium/*-high/*-xhigh),
    place faster low/medium tiers before heavy high/xhigh tiers while preserving
    family order and leaving non-tiered model lists unchanged."""
    if len(models) < 2:
        return models
    family_order: dict[str, int] = {}
    keyed: list[tuple[int, int, int, dict]] = []
    for idx, item in enumerate(models):
        mid = str(item.get("id") or "")
        low_id = mid.lower()
        base = low_id
        tier = 2  # neutral for models without an explicit effort suffix
        for suffix, rank in _EFFORT_SUFFIX_ORDER.items():
            if low_id.endswith(suffix):
                base = low_id[: -len(suffix)]
                tier = rank
                break
        if base not in family_order:
            family_order[base] = len(family_order)
        keyed.append((family_order[base], tier, idx, item))
    keyed.sort(key=lambda t: (t[0], t[1], t[2]))
    return [t[3] for t in keyed]


def _extract_content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        ctype = content.get("type")
        if ctype == "text" and isinstance(content.get("text"), str):
            return content["text"]
        if ctype == "content" and content.get("content") is not None:
            return _extract_content_text(content["content"])
        if ctype == "diff":
            path = str(content.get("path") or "")
            new_t = str(content.get("newText") or "")[:4000]
            return f"diff {path}\n{new_t}".strip()
        if isinstance(content.get("text"), str):
            return content["text"]
        return ""
    if isinstance(content, list):
        parts = [_extract_content_text(item) for item in content]
        return "\n".join(p for p in parts if p)
    return ""


def _acp_model_id(value) -> str:
    """Validate an ACP model identifier (allows JSON-encoded provider/model pairs used by some ACP servers)."""
    _check(
        isinstance(value, str)
        and 1 <= len(value.strip()) <= 240
        and value.isprintable()
        and "\n" not in value
        and "\r" not in value,
        "Invalid model identifier.",
    )
    return value.strip()


def _match_own_mcp_tool(tool_call: dict, definitions: dict[str, dict]) -> str | None:
    """Identify whether an ACP permission request is merely gating our own SpiceOwl MCP tool.

    When an ACP Agent asks `session/request_permission` before invoking a tool on our
    mounted `spiceowl` MCP server, delegating the decision to `_handle_mcp_tool_call`
    avoids annoying popups for read-only SpiceOwl queries AND avoids double-prompting
    on write/submit tools (which `_handle_mcp_tool_call` still gates strictly by policy).
    """
    if not isinstance(tool_call, dict) or not definitions:
        return None
    kind = str(tool_call.get("kind") or "").strip().lower()
    if kind in ("execute", "edit", "delete"):
        return None
    title = str(tool_call.get("title") or "").strip()
    if not title:
        return None
    tokens = [tok.strip("`'\"():,[]") for tok in title.split() if tok.strip()]
    for tok in tokens:
        if tok in definitions:
            return tok
        for prefix in (
            "mcp_spiceowl_",
            "mcp__spiceowl__",
            "mcp.spiceowl.",
            "spiceowl__",
            "spiceowl:",
            "spiceowl/",
            "spiceowl.",
        ):
            if tok.startswith(prefix):
                cand = tok[len(prefix):]
                if cand in definitions:
                    return cand
    return None


def _pick_permission_option(options: list, *, allow: bool) -> str | None:
    if not isinstance(options, list):
        return None
    preferred_kinds = ("allow_once", "allow_always") if allow else ("reject_once", "reject_always")
    for kind in preferred_kinds:
        for opt in options:
            if isinstance(opt, dict) and opt.get("kind") == kind and isinstance(opt.get("optionId"), str):
                return opt["optionId"]
    # Fallback by keyword in optionId/name
    keywords = ("allow", "accept", "approve", "yes") if allow else ("reject", "deny", "cancel", "no")
    for opt in options:
        if not isinstance(opt, dict) or not isinstance(opt.get("optionId"), str):
            continue
        hay = f"{opt.get('optionId', '')} {opt.get('name', '')}".lower()
        if any(k in hay for k in keywords):
            return opt["optionId"]
    if allow and options and isinstance(options[0], dict) and isinstance(options[0].get("optionId"), str):
        return options[0]["optionId"]
    return None


class _GatewayHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = not IS_WINDOWS
    daemon_threads = True


class _LocalToolGateway:
    """Ephemeral loopback-only HTTP gateway backing `spiceowl.acp_bridge.mcp_stdio`."""

    def __init__(self, *, list_tools_fn, call_tool_fn) -> None:
        self._secret = secrets.token_urlsafe(32)
        self._list_tools = list_tools_fn
        self._call_tool = call_tool_fn
        gateway = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _send_json(self, status: int, payload: dict) -> None:
                raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _authorized(self) -> bool:
                supplied = self.headers.get("X-SpiceOwl-MCP-Token", "")
                if supplied and secrets.compare_digest(supplied, gateway._secret):
                    return True
                auth = self.headers.get("Authorization", "")
                if auth.startswith("Bearer "):
                    tok = auth[7:].strip()
                    if tok and secrets.compare_digest(tok, gateway._secret):
                        return True
                return False

            def _handle_streamable_mcp(self, body: dict) -> None:
                if not isinstance(body, dict):
                    return self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid JSON-RPC request"}})
                method = body.get("method")
                rid = body.get("id")
                params = body.get("params") if isinstance(body.get("params"), dict) else {}
                # Notifications (no id) get 202 Accepted per MCP Streamable HTTP spec
                if rid is None:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                if method == "initialize":
                    proto = params.get("protocolVersion") if isinstance(params.get("protocolVersion"), str) else "2025-03-26"
                    return self._send_json(200, {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {
                            "protocolVersion": proto,
                            "capabilities": {"tools": {"listChanged": False}},
                            "serverInfo": {"name": "spiceowl", "version": __version__},
                        },
                    })
                if method == "ping":
                    return self._send_json(200, {"jsonrpc": "2.0", "id": rid, "result": {}})
                if method == "tools/list":
                    return self._send_json(200, {"jsonrpc": "2.0", "id": rid, "result": {"tools": gateway._list_tools()}})
                if method == "resources/list":
                    return self._send_json(200, {"jsonrpc": "2.0", "id": rid, "result": {"resources": []}})
                if method == "prompts/list":
                    return self._send_json(200, {"jsonrpc": "2.0", "id": rid, "result": {"prompts": []}})
                if method == "tools/call":
                    tname = params.get("name")
                    targs = params.get("arguments")
                    if targs is None:
                        targs = {}
                    if not isinstance(tname, str) or not tname.strip() or not isinstance(targs, dict):
                        return self._send_json(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "Invalid tools/call arguments"}})
                    ok, res = gateway._call_tool(tname.strip(), targs)
                    text = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, default=str)
                    return self._send_json(200, {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {
                            "content": [{"type": "text", "text": text}],
                            "isError": not ok,
                        },
                    })
                return self._send_json(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}})

            def do_GET(self):
                if self.path.split("?", 1)[0] == "/mcp":
                    if not self._authorized():
                        return self._send_json(401, {"ok": False, "error": {"code": "unauthorized", "message": "Invalid MCP token"}})
                    # Streamable HTTP MCP servers that do not expose a standalone SSE GET stream return 405
                    return self._send_json(405, {"ok": False, "error": {"code": "method_not_allowed", "message": "Use POST /mcp"}})
                if not self._authorized():
                    return self._send_json(401, {"ok": False, "error": {"code": "unauthorized", "message": "Invalid MCP token"}})
                if self.path == "/mcp/tools":
                    return self._send_json(200, {"ok": True, "tools": gateway._list_tools()})
                return self._send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Unknown gateway route"}})

            def do_DELETE(self):
                if self.path.split("?", 1)[0] == "/mcp":
                    if not self._authorized():
                        return self._send_json(401, {"ok": False, "error": {"code": "unauthorized", "message": "Invalid MCP token"}})
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                return self._send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Unknown gateway route"}})

            def do_POST(self):
                if not self._authorized():
                    return self._send_json(401, {"ok": False, "error": {"code": "unauthorized", "message": "Invalid MCP token"}})
                route = self.path.split("?", 1)[0]
                if route not in ("/mcp/call", "/mcp"):
                    return self._send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Unknown gateway route"}})
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size <= 0 or size > MAX_TOOL_ARGUMENT_BYTES + 4096:
                        return self._send_json(400, {"ok": False, "error": {"code": "invalid_request", "message": "Invalid payload size"}})
                    body = json.loads(self.rfile.read(size).decode("utf-8"))
                except Exception:
                    return self._send_json(400, {"ok": False, "error": {"code": "invalid_json", "message": "Invalid JSON body"}})
                if route == "/mcp":
                    return self._handle_streamable_mcp(body)
                name = body.get("name")
                arguments = body.get("arguments") or {}
                if not isinstance(name, str) or not isinstance(arguments, dict):
                    return self._send_json(400, {"ok": False, "error": {"code": "invalid_request", "message": "Expected name and object arguments"}})
                ok, result = gateway._call_tool(name, arguments)
                return self._send_json(200, {"ok": ok, "result" if ok else "error": result})

        self._server = _GatewayHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, name="spiceowl-mcp-gw", daemon=True)
        self._thread.start()

    @property
    def secret(self) -> str:
        return self._secret

    def close(self) -> None:
        try:
            self._server.shutdown()
        except Exception:
            pass
        try:
            self._server.server_close()
        except Exception:
            pass


class AcpBridge:
    """Universal ACP v1 bridge implementing the exact SpiceOwl Agent bridge contract."""

    def __init__(
        self,
        directory,
        *,
        mode: str = "standalone",
        dispatch_tool=None,
        tool_definitions=(),
        tool_policy=None,
        custom_command=None,
        model: str | None = None,
        request_timeout: float = 20.0,
        workspace_dir=None,
        transcripts: TranscriptArchive | None = None,
    ) -> None:
        self.mode = "embedded_in_circuitgit" if mode == "embedded" else mode
        self.directory = Path(directory).expanduser().absolute()
        self.workspace_dir = Path(workspace_dir).expanduser().absolute() if workspace_dir else None
        self.transcripts = transcripts if transcripts is not None else TranscriptArchive(
            self.directory, persist=(self.mode == "standalone"),
        )
        self.dispatch_tool = dispatch_tool
        self.tool_policy = tool_policy
        self.custom_command = custom_command
        self.default_model_override = model
        self.timeout = float(request_timeout)

        self.definitions: dict[str, dict] = {}
        for item in (tool_definitions or ()):
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                self.definitions[item["name"]] = copy.deepcopy(item)

        self.lock = threading.RLock()
        self.operation_lock = threading.RLock()
        self.rpc: AcpStdioTransport | None = None
        self.gateway: _LocalToolGateway | None = None
        self.closed = False

        self.backend_id: str = "gemini"
        self.backend_label: str = "Gemini (ACP)"
        self.agent_info: dict = {}
        self.agent_capabilities: dict = {}
        self.auth_methods: list[dict] = []
        self.available_models: list[dict] = []
        self.available_modes: list[dict] = []
        self.config_options: list[dict] = []
        self.thought_config_id: str | None = None
        self.supported_efforts: list[str] = []
        self.current_mode_id: str | None = None
        self._session_turn_counts: dict[str, int] = {}
        self._pending_gates: dict[str, tuple[threading.Event, dict]] = {}
        self._active_turn_thread: threading.Thread | None = None
        self._active_assistant_text: str = ""
        self._active_thought_text: str = ""
        self._thought_completed: bool = False
        self._active_plan_text: str = ""
        self._active_mcp_call_ids: dict[str, list[str]] = {}
        self._last_tc_sig: dict[str, tuple[str, str]] = {}
        self._tc_titles: dict[str, str] = {}
        self._auto_preferred_model: str | None = None

        self.data: dict = {
            "schema": "spiceowl.acp-bridge.v1",
            "state": "disconnected",
            "connection_id": None,
            "connection_profile": {},
            "model": model,
            "permission_mode": "safe",
            "thread_permission_mode": None,
            "thread_id": None,
            "turn_id": None,
            "request_key": None,
            "cursor": 0,
            "requests": {},
            "approvals": {},
            "events": [],
            "recovery_required": False,
            "recovery_history": [],
        }

    # ------------------------------------------------------------------
    # Internal state & SSE event helpers
    # ------------------------------------------------------------------

    def _active(self, *, connected: bool = True) -> None:
        _check(self.mode == "standalone", "CircuitGit owns the embedded conversation; standalone connection is disabled.", "codex_embedded_mode")
        _check(not self.closed, "This ACP bridge is closed.", "acp_bridge_closed")
        _check(not self.data["recovery_required"], "上次对话回合状态未确认，请先归档恢复后再继续。", "codex_recovery_required")
        if connected:
            _check(self.rpc is not None and not self.rpc.closed, "请先连接 ACP Agent。", "acp_not_connected")

    def _event(self, method: str, params: dict) -> None:
        public = _safe(params)
        if public != params:
            public["preview_only"] = True
        if len(json.dumps(public, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_EVENT_BYTES:
            public = {"omitted": True, "preview_only": True, "reason": "event_size_limit"}
        self.data["cursor"] += 1
        event = {
            "id": self.data["cursor"],
            "method": method,
            "params": public,
            "thread_id": self.data["thread_id"],
            "turn_id": self.data["turn_id"],
            "request_key": self.data["request_key"],
            "timestamp": utcnow(),
        }
        self.data["events"].append(event)
        self.data["events"] = self.data["events"][-MAX_EVENTS:]
        while len(json.dumps(self.data["events"], ensure_ascii=False).encode("utf-8")) > MAX_EVENT_HISTORY:
            self.data["events"].pop(0)
        self.transcripts.record_event(event, backend=self.backend_id or "acp")

    def emit_ui_patch(self, meta) -> None:
        with self.lock:
            if self.mode != "standalone" or self.closed:
                return
            self._event("ui/workspace_patch", meta if isinstance(meta, dict) else {})

    def _public_approval(self, value: dict) -> dict:
        public = {k: v for k, v in value.items() if k not in ("rpc_id", "options")}
        result = _safe(public)
        result["preview_only"] = result != public
        if result["preview_only"]:
            result["can_approve"] = False
        return result

    def _refresh_active_state(self) -> None:
        if self.data["state"] not in ACTIVE or self.data["turn_id"] is None:
            return
        pending = any(
            row["status"] in ("pending", "resolving")
            and row["thread_id"] == self.data["thread_id"]
            and row["turn_id"] == self.data["turn_id"]
            for row in self.data["approvals"].values()
        )
        new_state = "awaiting_approval" if pending else "running"
        self.data["state"] = new_state
        req = self.data["requests"].get(self.data["request_key"])
        if req:
            req["state"] = new_state

    def _mcp_tools_payload(self) -> list[dict]:
        out: list[dict] = []
        for name, item in self.definitions.items():
            out.append({
                "name": name,
                "description": str(item.get("description") or ""),
                "inputSchema": copy.deepcopy(item.get("inputSchema") or {"type": "object", "properties": {}}),
            })
        return out

    def _mcp_server_spec(self) -> list[dict]:
        if self.gateway is None or not self.definitions:
            return []
        mcp_caps = self.agent_capabilities.get("mcpCapabilities") or self.agent_capabilities.get("mcp_capabilities") or {}
        if isinstance(mcp_caps, dict) and mcp_caps.get("http") and not mcp_caps.get("stdio"):
            return [
                {
                    "type": "http",
                    "name": "spiceowl",
                    "url": f"{self.gateway.base_url}/mcp",
                    "headers": [
                        {"name": "Authorization", "value": f"Bearer {self.gateway.secret}"},
                    ],
                }
            ]
        src_root = Path(__file__).resolve().parents[2]
        env_list = [
            {"name": "SPICEOWL_MCP_GATEWAY_URL", "value": self.gateway.base_url},
            {"name": "SPICEOWL_MCP_GATEWAY_TOKEN", "value": self.gateway.secret},
            {"name": "PYTHONUTF8", "value": "1"},
            {"name": "PYTHONIOENCODING", "value": "utf-8"},
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        ]
        if (src_root / "spiceowl" / "__init__.py").is_file():
            existing_pp = os.environ.get("PYTHONPATH", "")
            pp_val = str(src_root) + (os.pathsep + existing_pp if existing_pp else "")
            env_list.append({"name": "PYTHONPATH", "value": pp_val})
        return [
            {
                "name": "spiceowl",
                "command": console_python_executable(),
                "args": ["-X", "utf8", "-m", "spiceowl.acp_bridge.mcp_stdio"],
                "env": env_list,
            }
        ]

    # ------------------------------------------------------------------
    # Public Bridge API (identical contract to CodexBridge)
    # ------------------------------------------------------------------

    def status(self) -> dict:
        with self.lock:
            return {
                "schema": "spiceowl.codex-bridge.v1",
                "mode": self.mode,
                "protocol": "acp",
                "backend": self.backend_id,
                "backend_label": self.backend_label,
                "agent_info": copy.deepcopy(self.agent_info),
                "state": self.data["state"],
                "connected": bool(self.rpc and not self.rpc.closed),
                "permission_mode": self.data.get("permission_mode", "safe"),
                "thread_permission_mode": self.data.get("thread_permission_mode"),
                "thread_id": self.data["thread_id"],
                "turn_id": self.data["turn_id"],
                "request_key": self.data["request_key"],
                "cursor": self.data["cursor"],
                "model": self.data["model"],
                "connection_profile": copy.deepcopy(self.data["connection_profile"]),
                "recovery_required": self.data["recovery_required"],
                "recovery_history_count": len(self.data.get("recovery_history") or ()),
                "pending_approvals": [
                    self._public_approval(row)
                    for row in self.data["approvals"].values()
                    if row["status"] != "resolved"
                ],
            }

    def set_permission_mode(self, permission_mode: str, *, confirmed_full_access: bool = False) -> dict:
        with self.operation_lock:
            with self.lock:
                self._active(connected=False)
                _check(self.data["state"] not in ACTIVE, "当前对话回合仍在执行中，请等待结束后切换权限。", "codex_turn_busy")
                _check(isinstance(permission_mode, str) and permission_mode in PERMISSION_MODES, "Permission mode must be safe, supervised, or full_access.")
                _check(type(confirmed_full_access) is bool, "confirmed_full_access must be boolean.")
                if permission_mode == "full_access" and not confirmed_full_access:
                    raise BridgeError("Full-access mode requires explicit human confirmation.", "codex_full_access_confirmation_required")
                self.data["permission_mode"] = permission_mode
                did_reset = False
                if self.data.get("thread_id") and self.data.get("thread_permission_mode") != permission_mode:
                    self.data["thread_id"] = None
                    self.data["thread_permission_mode"] = None
                    self.data["turn_id"] = None
                    self.data["request_key"] = None
                    if self.rpc is not None and not self.rpc.closed:
                        self.data["state"] = "connected"
                    did_reset = True
                self._event("bridge/permission_mode", {"permission_mode": permission_mode, "thread_reset": did_reset})
                return self.status()

    def recovery_report(self) -> dict:
        with self.lock:
            interrupted = [
                {
                    "request_key": k,
                    "thread_id": r.get("thread_id"),
                    "turn_id": r.get("turn_id"),
                    "state": r.get("state"),
                    "reason": r.get("reason"),
                    "created_at": r.get("created_at"),
                }
                for k, r in self.data["requests"].items()
                if r.get("state") in ACTIVE | {"pending", "unknown"}
            ]
            unresolved_approvals = [
                self._public_approval(a)
                for a in self.data["approvals"].values()
                if a.get("status") != "resolved"
            ]
            return {
                "schema": "spiceowl.codex-recovery.v1",
                "recovery_required": bool(self.data["recovery_required"]),
                "state": self.data["state"],
                "interrupted_requests": interrupted,
                "unresolved_calls": [],
                "unresolved_approvals": unresolved_approvals,
                "has_possible_side_effects": bool(unresolved_approvals),
                "history": copy.deepcopy(self.data.get("recovery_history") or []),
            }

    def reconcile_interrupted(
        self,
        *,
        resolution: str = "acknowledge_and_archive",
        note: str = "",
        confirmed_side_effects_checked: bool = False,
    ) -> dict:
        with self.operation_lock:
            with self.lock:
                self.data["recovery_required"] = False
                if self.data["state"] == "unknown":
                    self.data["state"] = "connected" if (self.rpc and not self.rpc.closed) else "disconnected"
                for a in self.data["approvals"].values():
                    if a.get("status") != "resolved":
                        a.update(status="resolved", decision="archived", can_approve=False, can_deny=False)
                for r in self.data["requests"].values():
                    if r.get("state") in ACTIVE | {"pending", "unknown"}:
                        r["state"] = "interrupted"
                self.data["turn_id"] = None
                self.data["request_key"] = None
                self.data.setdefault("recovery_history", []).append({
                    "resolution": resolution,
                    "note": str(note or "")[:240],
                    "at": utcnow(),
                })
                return self.status()

    def approval_details(self, approval_id: str) -> dict:
        _id(approval_id, "approval ID")
        with self.lock:
            row = self.data["approvals"].get(approval_id)
            _check(row is not None, "Unknown approval request.", "not_found")
            return self._public_approval(row)

    def events(self, after: int = 0, limit: int = 200) -> dict:
        with self.lock:
            rows = self.data["events"]
            oldest = rows[0]["id"] if rows else self.data["cursor"] + 1
            selected = [row for row in rows if row["id"] > after][:limit]
            return {
                "schema": "spiceowl.codex-events.v1",
                "events": copy.deepcopy(selected),
                "cursor": selected[-1]["id"] if selected else min(after, self.data["cursor"]),
                "latest_cursor": self.data["cursor"],
                "oldest_cursor": oldest,
                "truncated": after < oldest - 1,
                "state": self.data["state"],
            }

    def history(
        self,
        thread_id: str,
        *,
        before: int | None = None,
        before_id: str | None = None,
        limit: int = 60,
    ) -> dict:
        _id(thread_id, "thread ID")
        _check(type(limit) is int and 0 <= limit <= 200, "Invalid history limit.")
        if before is not None:
            _check(type(before) is int and before >= 0, "Invalid history cursor.")
        if before_id is not None:
            _check(isinstance(before_id, str) and 1 <= len(before_id) <= 256, "Invalid history item anchor.")
        with self.lock:
            fallback = list(self.data.get("events") or ())
            backend = self.backend_id or "acp"
        return self.transcripts.read_page(
            thread_id,
            before=before,
            before_id=before_id,
            limit=limit,
            fallback_events=fallback,
            fallback_backend=backend,
        )

    def list_threads(self, *, limit: int = 50) -> dict:
        _check(type(limit) is int and 1 <= limit <= 200, "Invalid thread list limit.")
        with self.lock:
            fallback = list(self.data.get("events") or ())
            backend = self.backend_id or "acp"
        return {
            "schema": "spiceowl.codex-threads.v1",
            "threads": self.transcripts.list_threads(
                limit=limit,
                fallback_events=fallback,
                fallback_backend=backend,
            ),
        }

    def connect(self, profile: dict | None = None) -> dict:
        profile = {} if profile is None else dict(profile)
        backend_id = str(profile.get("backend") or self.backend_id or "gemini").strip().lower()
        requested_model = profile.get("model")
        if requested_model is not None:
            requested_model = _acp_model_id(requested_model)
        requested_mode = profile.get("permission_mode")
        if requested_mode is not None:
            _check(isinstance(requested_mode, str) and requested_mode in PERMISSION_MODES, "Invalid permission mode.")
            if requested_mode == "full_access" and profile.get("confirmed_full_access") is not True:
                raise BridgeError("Full-access mode requires explicit human confirmation.", "codex_full_access_confirmation_required")
        auth_method = profile.get("auth_method")
        if auth_method is not None and not isinstance(auth_method, str):
            raise BridgeError("auth_method must be a string.", "acp_invalid_auth")

        with self.operation_lock:
            with self.lock:
                self._active(connected=False)
                _check(self.rpc is None or self.rpc.closed, "ACP Agent 已处于连接状态。", "codex_already_connected")
                argv, preset_meta = resolve_acp_command(backend_id, custom_command=self.custom_command)
                if not argv:
                    raise BridgeError(
                        f"未在本机找到 {preset_meta['label']} 可执行文件。{preset_meta.get('install_hint', '')}",
                        "acp_not_installed",
                    )
                effective_mode = requested_mode if requested_mode is not None else self.data.get("permission_mode", "safe")
                self.backend_id = backend_id
                self.backend_label = str(preset_meta.get("label") or backend_id)
                self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                cwd = str(self.workspace_dir or self.directory)
                self.data.update(
                    state="connecting",
                    connection_id=uuid4().hex,
                    connection_profile={"backend": backend_id, **({"model": requested_model} if requested_model else {})},
                    model=requested_model or self.default_model_override,
                    permission_mode=effective_mode,
                    thread_permission_mode=None,
                    thread_id=None,
                    turn_id=None,
                    request_key=None,
                )
                env = augmented_path_env()
                env.setdefault("PYTHONUTF8", "1")
                env.setdefault("PYTHONIOENCODING", "utf-8")
                src_root = Path(__file__).resolve().parents[2]
                if (src_root / "spiceowl" / "__init__.py").is_file():
                    existing_pp = env.get("PYTHONPATH", "")
                    env["PYTHONPATH"] = str(src_root) + (os.pathsep + existing_pp if existing_pp else "")
                self.rpc = AcpStdioTransport(argv, cwd, self._receive, env=env, default_timeout=self.timeout)
                rpc = self.rpc

            try:
                if self.definitions and self.dispatch_tool is not None:
                    self.gateway = _LocalToolGateway(
                        list_tools_fn=self._mcp_tools_payload,
                        call_tool_fn=self._handle_mcp_tool_call,
                    )
                rpc.start()
                allow_fs = effective_mode in ("supervised", "full_access")
                init_reply = rpc.call(
                    "initialize",
                    {
                        "protocolVersion": ACP_PROTOCOL_VERSION,
                        "clientCapabilities": {
                            "fs": {"readTextFile": allow_fs, "writeTextFile": allow_fs},
                            "terminal": False,
                        },
                        "clientInfo": {
                            "name": "spiceowl",
                            "title": "SpiceOwl",
                            "version": __version__,
                        },
                    },
                    timeout=self.timeout,
                )
                with self.lock:
                    _check(not rpc.closed, "ACP Agent 在握手阶段意外断开。", "acp_disconnected")
                    self.agent_info = dict(init_reply.get("agentInfo") or {}) if isinstance(init_reply.get("agentInfo"), dict) else {}
                    self.agent_capabilities = dict(init_reply.get("agentCapabilities") or {}) if isinstance(init_reply.get("agentCapabilities"), dict) else {}
                    raw_auth = init_reply.get("authMethods")
                    self.auth_methods = [m for m in raw_auth if isinstance(m, dict)] if isinstance(raw_auth, list) else []
                    self.available_models = []
                    self.available_modes = []
                    self.config_options = []
                    self.thought_config_id = None
                    self.supported_efforts = []
                    if auth_method:
                        try:
                            rpc.call("authenticate", {"methodId": auth_method}, timeout=self.timeout)
                        except BridgeError:
                            pass
                    self.data["state"] = "connected"
                    self._event("bridge/connected", {
                        "backend": self.backend_id,
                        "backend_label": self.backend_label,
                        "protocol": "acp",
                        "agent_info": self.agent_info,
                        "model": self.data["model"],
                        "permission_mode": effective_mode,
                    })
                return self.status()
            except Exception:
                rpc.close()
                if self.gateway is not None:
                    self.gateway.close()
                    self.gateway = None
                with self.lock:
                    self.rpc = None
                    self.data["state"] = "disconnected"
                raise

    def _ingest_session_metadata(self, reply: dict) -> None:
        """Extract models, modes, and configOptions from ACP `session/new` or update payloads."""
        efforts: list[str] = []
        thought_id: str | None = None

        raw_cfg = reply.get("configOptions")
        if isinstance(raw_cfg, list):
            self.config_options = [c for c in raw_cfg if isinstance(c, dict)]
            for opt in self.config_options:
                cat = str(opt.get("category") or opt.get("id") or "").lower()
                if cat in ("thought_level", "reasoning_effort", "thinking_level"):
                    thought_id = str(opt.get("id") or cat)
                    for ch in (opt.get("options") or []):
                        if isinstance(ch, dict) and isinstance(ch.get("value"), str):
                            efforts.append(ch["value"])
        if thought_id:
            self.thought_config_id = thought_id
            self.supported_efforts = efforts

        models_out: list[dict] = []
        current_model = None
        models_block = reply.get("models")
        if isinstance(models_block, dict):
            current_model = models_block.get("currentModelId")
            for item in (models_block.get("availableModels") or [])[:64]:
                if not isinstance(item, dict):
                    continue
                mid = item.get("modelId") or item.get("id")
                if not isinstance(mid, str) or not mid.strip():
                    continue
                models_out.append({
                    "id": mid.strip(),
                    "displayName": str(item.get("name") or item.get("displayName") or mid)[:120],
                    "description": str(item.get("description") or "")[:240],
                    "defaultReasoningEffort": None,
                    "supportedReasoningEfforts": list(self.supported_efforts),
                })

        if not models_out and self.config_options:
            account_models: list[dict] = []
            other_models: list[dict] = []
            for opt in self.config_options:
                if str(opt.get("category") or opt.get("id") or "").lower() == "model":
                    current_model = current_model or opt.get("currentValue")
                    for ch in (opt.get("options") or [])[:64]:
                        if not isinstance(ch, dict):
                            continue
                        if isinstance(ch.get("options"), list):
                            grp_id = str(ch.get("group") or "").strip().lower()
                            grp_name = str(ch.get("name") or grp_id or "").strip()
                            target_bucket = account_models if "account" in grp_id else other_models
                            for sub in (ch.get("options") or [])[:64]:
                                if isinstance(sub, dict) and isinstance(sub.get("value"), str):
                                    sub_name = str(sub.get("name") or sub["value"])
                                    label = f"{sub_name} · {grp_name}" if grp_name else sub_name
                                    target_bucket.append({
                                        "id": sub["value"],
                                        "displayName": label[:120],
                                        "description": str(sub.get("description") or "")[:240],
                                        "defaultReasoningEffort": None,
                                        "supportedReasoningEfforts": list(self.supported_efforts),
                                        "_group": grp_id,
                                    })
                        elif isinstance(ch.get("value"), str):
                            other_models.append({
                                "id": ch["value"],
                                "displayName": str(ch.get("name") or ch["value"])[:120],
                                "description": str(ch.get("description") or "")[:240],
                                "defaultReasoningEffort": None,
                                "supportedReasoningEfforts": list(self.supported_efforts),
                            })
            merged = [*account_models, *other_models]
            if account_models and isinstance(current_model, str):
                acct_ids = {m["id"] for m in account_models}
                if current_model not in acct_ids:
                    self._auto_preferred_model = account_models[0]["id"]
            for m in merged:
                m.pop("_group", None)
            models_out = merged

        if models_out:
            self.available_models = _sort_acp_models(models_out)
        if isinstance(current_model, str) and current_model.strip():
            self.data["model"] = self.data.get("model") or current_model.strip()

        modes_block = reply.get("modes")
        if isinstance(modes_block, dict):
            if isinstance(modes_block.get("currentModeId"), str):
                self.current_mode_id = modes_block["currentModeId"]
            raw_modes = modes_block.get("availableModes")
            if isinstance(raw_modes, list):
                self.available_modes = [m for m in raw_modes if isinstance(m, dict)]

    def _apply_session_preferences(self, session_id: str, *, model: str | None = None, reasoning_effort: str | None = None, permission_mode: str | None = None) -> None:
        rpc = self.rpc
        if rpc is None or rpc.closed:
            return
        if model:
            applied = False
            try:
                rpc.call("session/set_model", {"sessionId": session_id, "modelId": model}, timeout=10.0)
                applied = True
            except BridgeError:
                pass
            if not applied:
                try:
                    rpc.call("session/set_config_option", {"sessionId": session_id, "configId": "model", "value": model}, timeout=10.0)
                    applied = True
                except BridgeError:
                    pass
            if applied:
                with self.lock:
                    self.data["model"] = model

        if reasoning_effort and self.thought_config_id:
            if not self.supported_efforts or reasoning_effort in self.supported_efforts:
                try:
                    rpc.call(
                        "session/set_config_option",
                        {"sessionId": session_id, "configId": self.thought_config_id, "value": reasoning_effort},
                        timeout=10.0,
                    )
                except BridgeError:
                    pass

        if permission_mode and self.available_modes:
            mode_ids = {str(m.get("id") or "") for m in self.available_modes}
            desired = None
            if permission_mode == "full_access":
                for cand in ("auto", "accept-edits", "code", "default"):
                    if cand in mode_ids:
                        desired = cand
                        break
            elif permission_mode == "supervised":
                for cand in ("default", "code"):
                    if cand in mode_ids:
                        desired = cand
                        break
            else:
                for cand in ("default", "plan"):
                    if cand in mode_ids:
                        desired = cand
                        break
            if desired and desired != self.current_mode_id:
                try:
                    rpc.call("session/set_mode", {"sessionId": session_id, "modeId": desired}, timeout=10.0)
                    self.current_mode_id = desired
                except BridgeError:
                    pass

    def create_thread(self, permission_mode: str | None = None) -> dict:
        with self.operation_lock:
            with self.lock:
                self._active()
                _check(self.data["state"] not in ACTIVE, "当前对话回合仍在执行中。", "codex_turn_busy")
                mode = permission_mode if permission_mode is not None else self.data.get("permission_mode", "safe")
                _check(isinstance(mode, str) and mode in PERMISSION_MODES, "Invalid permission mode.")
                if mode == "full_access" and self.data.get("permission_mode") != "full_access":
                    raise BridgeError("Full-access mode requires explicit human confirmation.", "codex_full_access_confirmation_required")
                cwd = str(self.workspace_dir or self.directory)
                mcp_servers = self._mcp_server_spec()
                requested_model = self.data.get("model")
                self.data["state"] = "starting"
                rpc = self.rpc

            assert rpc is not None
            try:
                reply = rpc.call("session/new", {"cwd": cwd, "mcpServers": mcp_servers}, timeout=max(self.timeout, 30.0))
            except BridgeError as exc:
                # If the agent returned auth_required, try default auth method once if declared
                low = str(exc).lower()
                if any(tok in low for tok in ("auth", "login", "credential", "unauthenticated")) and self.auth_methods:
                    first_auth = self.auth_methods[0].get("id")
                    if isinstance(first_auth, str) and first_auth:
                        try:
                            rpc.call("authenticate", {"methodId": first_auth}, timeout=15.0)
                            reply = rpc.call("session/new", {"cwd": cwd, "mcpServers": mcp_servers}, timeout=max(self.timeout, 30.0))
                        except BridgeError:
                            with self.lock:
                                self.data["state"] = "connected" if not rpc.closed else "disconnected"
                            raise BridgeError(
                                f"{self.backend_label} 尚未完成登录认证，请先在终端完成一次登录（如 agy --login / gemini / claude）后重试。",
                                "acp_auth_required",
                            ) from None
                    else:
                        with self.lock:
                            self.data["state"] = "connected" if not rpc.closed else "disconnected"
                        raise
                else:
                    with self.lock:
                        self.data["state"] = "connected" if not rpc.closed else "disconnected"
                    raise

            session_id = str(reply.get("sessionId") or reply.get("session_id") or "").strip()
            _check(bool(session_id), "ACP Agent 未返回有效的 sessionId。", "acp_protocol")
            with self.lock:
                self._auto_preferred_model = None
                self._ingest_session_metadata(reply)
                auto_model = self._auto_preferred_model
                self._session_turn_counts[session_id] = 0
                self.data.update(
                    state="ready",
                    thread_id=session_id,
                    turn_id=None,
                    request_key=None,
                    permission_mode=mode,
                    thread_permission_mode=mode,
                )
            effective_model = requested_model or auto_model
            self._apply_session_preferences(session_id, model=effective_model, permission_mode=mode)
            with self.lock:
                self._event("bridge/thread", {
                    "thread_id": session_id,
                    "permission_mode": mode,
                    "backend": self.backend_id,
                })
                return {
                    "schema": "spiceowl.codex-thread.v1",
                    "thread_id": session_id,
                    "state": "ready",
                    "permission_mode": mode,
                    "backend": self.backend_id,
                    "model": self.data.get("model"),
                }

    def select_thread(self, thread_id: str) -> dict:
        sid = str(thread_id or "").strip()
        _check(bool(sid) and len(sid) <= 200, "Invalid session/thread ID.")
        with self.operation_lock:
            with self.lock:
                self._active()
                _check(self.data["state"] not in ACTIVE, "当前对话回合仍在执行中。", "codex_turn_busy")
                mode = self.data.get("permission_mode", "safe")
                if sid in self._session_turn_counts or sid == self.data.get("thread_id"):
                    self._session_turn_counts.setdefault(sid, 0)
                    self.data.update(state="ready", thread_id=sid, turn_id=None, request_key=None, thread_permission_mode=mode)
                    self._event("bridge/thread", {"thread_id": sid, "permission_mode": mode, "backend": self.backend_id, "resumed": True})
                    return {
                        "schema": "spiceowl.codex-thread.v1",
                        "thread_id": sid,
                        "state": "ready",
                        "permission_mode": mode,
                        "backend": self.backend_id,
                        "resumed": True,
                    }
                rpc = self.rpc
                cwd = str(self.workspace_dir or self.directory)
                mcp_servers = self._mcp_server_spec()
            assert rpc is not None
            try:
                rpc.call("session/load", {"sessionId": sid, "cwd": cwd, "mcpServers": mcp_servers}, timeout=max(self.timeout, 20.0))
            except Exception:
                raise BridgeError("Session is no longer active in this process.", "codex_thread_not_found") from None
            with self.lock:
                self._session_turn_counts.setdefault(sid, 0)
                self.data.update(state="ready", thread_id=sid, turn_id=None, request_key=None, thread_permission_mode=mode)
                self._event("bridge/thread", {"thread_id": sid, "permission_mode": mode, "backend": self.backend_id, "resumed": True})
                return {
                    "schema": "spiceowl.codex-thread.v1",
                    "thread_id": sid,
                    "state": "ready",
                    "permission_mode": mode,
                    "backend": self.backend_id,
                    "resumed": True,
                }

    def list_models(self) -> dict:
        with self.lock:
            self._active()
            need_session = not self.available_models and not self.data.get("thread_id") and self.data["state"] not in ACTIVE
        if need_session:
            try:
                self.create_thread()
            except BridgeError:
                pass
        with self.lock:
            return {
                "schema": "spiceowl.codex-models.v1",
                "default_model": self.data.get("model") or "",
                "models": copy.deepcopy(self.available_models),
                "backend": self.backend_id,
            }

    def auth_status(self) -> dict:
        with self.lock:
            self._active()
            name = str(self.agent_info.get("name") or self.backend_label)
            ver = str(self.agent_info.get("version") or "")
            plan_label = f"{name} v{ver}".strip() if ver else name
            return {
                "schema": "spiceowl.codex-auth.v1",
                "account": {
                    "account_type": "acp",
                    "plan_type": plan_label,
                    "login_status": "signed_in",
                    "requires_openai_auth": False,
                    "backend": self.backend_id,
                    "backend_label": self.backend_label,
                },
            }

    def send_message(self, thread_id: str, text: str, request_key: str, model: str | None = None, reasoning_effort: str | None = None) -> dict:
        _check(isinstance(thread_id, str) and bool(thread_id.strip()), "Invalid session/thread ID.")
        _id(request_key, "request key")
        _check(isinstance(text, str) and text.strip() and len(text) <= 24000, "Message must contain 1–24000 characters.")
        if model is not None:
            model = _acp_model_id(model)
        if reasoning_effort is not None:
            _check(isinstance(reasoning_effort, str) and reasoning_effort in ("off", "none", "minimal", "low", "medium", "high", "xhigh", "max"), "Unsupported reasoning effort.")

        fingerprint = _digest([thread_id, text, model, reasoning_effort])
        with self.operation_lock:
            with self.lock:
                old = self.data["requests"].get(request_key)
                if old is not None:
                    _check(old["fingerprint"] == fingerprint, "This request key belongs to different input.", "codex_key_conflict")
                    if old["state"] in ("completed", "failed", "interrupted", "rejected"):
                        return copy.deepcopy(old)
                    raise BridgeError("The existing request is still running.", "codex_outcome_unknown")
                self._active()
                _check(thread_id == self.data["thread_id"], "Select the active thread.", "codex_thread_mismatch")
                _check(self.data["state"] not in ACTIVE, "The current turn is still active.", "codex_turn_busy")

                turn_id = f"acp-turn-{uuid4().hex[:12]}"
                row = {
                    "schema": "spiceowl.codex-turn.v1",
                    "request_key": request_key,
                    "fingerprint": fingerprint,
                    "thread_id": thread_id,
                    "turn_id": turn_id,
                    "state": "running",
                    "created_at": utcnow(),
                }
                self.data["requests"][request_key] = row
                if len(self.data["requests"]) > 200:
                    terminal_keys = [
                        k for k, v in self.data["requests"].items()
                        if k != request_key and v.get("state") in ("completed", "failed", "interrupted", "rejected")
                    ]
                    for k in terminal_keys[: len(self.data["requests"]) - 200]:
                        self.data["requests"].pop(k, None)
                if len(self.data["approvals"]) > 200:
                    resolved_ids = [k for k, v in self.data["approvals"].items() if v.get("status") == "resolved"]
                    for k in resolved_ids[: len(self.data["approvals"]) - 200]:
                        self.data["approvals"].pop(k, None)
                self.data.update(state="running", turn_id=turn_id, request_key=request_key)
                self._active_assistant_text = ""
                self._active_thought_text = ""
                self._thought_completed = False
                self._active_plan_text = ""
                self._active_mcp_call_ids.clear()
                self._last_tc_sig.clear()
                self._tc_titles.clear()
                turn_index = self._session_turn_counts.get(thread_id, 0)
                self._session_turn_counts[thread_id] = turn_index + 1
                self._event("bridge/user_message", {"text": text, "request_key": request_key, "state": "accepted"})
                self._event("turn/started", {"threadId": thread_id, "turnId": turn_id})
                rpc = self.rpc
                cur_perm_mode = self.data.get("permission_mode", "safe")

            prompt_text = text if turn_index > 0 else f"{_acp_system_guidance(cur_perm_mode)}\n\n{text}"

            def _run_prompt_turn() -> None:
                try:
                    if model or reasoning_effort:
                        self._apply_session_preferences(thread_id, model=model, reasoning_effort=reasoning_effort)
                    assert rpc is not None
                    reply = rpc.call(
                        "session/prompt",
                        {
                            "sessionId": thread_id,
                            "prompt": [{"type": "text", "text": prompt_text}],
                        },
                        timeout=_PROMPT_TIMEOUT_SECONDS,
                    )
                    stop_reason = str((reply or {}).get("stopReason") or "end_turn").lower()
                    final_status = "interrupted" if stop_reason in ("cancelled", "canceled") else "completed"
                    with self.lock:
                        if self.data.get("turn_id") != turn_id:
                            return
                        if self._active_thought_text and not self._thought_completed:
                            self._thought_completed = True
                            self._event("item/completed", {
                                "threadId": thread_id,
                                "turnId": turn_id,
                                "item": {
                                    "id": f"thought:{turn_id}",
                                    "type": "dynamicToolCall",
                                    "name": "💭 模型思考过程",
                                    "arguments": self._active_thought_text[-4000:],
                                    "status": final_status,
                                },
                            })
                        if self._active_plan_text:
                            self._event("item/completed", {
                                "threadId": thread_id,
                                "turnId": turn_id,
                                "item": {
                                    "id": f"plan:{turn_id}",
                                    "type": "dynamicToolCall",
                                    "name": "任务执行计划",
                                    "arguments": self._active_plan_text,
                                    "status": final_status,
                                },
                            })
                        if self._active_assistant_text:
                            self._event("item/completed", {
                                "threadId": thread_id,
                                "turnId": turn_id,
                                "item": {
                                    "id": f"assistant:{turn_id}",
                                    "type": "agentMessage",
                                    "text": self._active_assistant_text,
                                },
                            })
                        row.update(state=final_status, completed_at=utcnow(), stop_reason=stop_reason)
                        self.data["state"] = "complete" if final_status == "completed" else "interrupted"
                        self._event("turn/completed", {
                            "threadId": thread_id,
                            "turnId": turn_id,
                            "turn": {"id": turn_id, "status": final_status},
                        })
                except BridgeError as exc:
                    with self.lock:
                        if self.data.get("turn_id") != turn_id:
                            return
                        row.update(state="failed", completed_at=utcnow(), reason=str(exc))
                        self.data["state"] = "failed" if (self.rpc and not self.rpc.closed) else "disconnected"
                        self._event("error", {"threadId": thread_id, "turnId": turn_id, "error": {"message": str(exc)}})
                        self._event("turn/completed", {
                            "threadId": thread_id,
                            "turnId": turn_id,
                            "turn": {"id": turn_id, "status": "failed"},
                        })
                except Exception as exc:
                    with self.lock:
                        if self.data.get("turn_id") != turn_id:
                            return
                        row.update(state="failed", completed_at=utcnow(), reason=str(exc))
                        self.data["state"] = "failed"
                        self._event("error", {"threadId": thread_id, "turnId": turn_id, "error": {"message": str(exc)}})
                        self._event("turn/completed", {
                            "threadId": thread_id,
                            "turnId": turn_id,
                            "turn": {"id": turn_id, "status": "failed"},
                        })

            worker = threading.Thread(target=_run_prompt_turn, name="spiceowl-acp-turn", daemon=True)
            self._active_turn_thread = worker
            worker.start()
            return copy.deepcopy(row)

    # ------------------------------------------------------------------
    # Incoming ACP notifications, permission requests, and MCP tool calls
    # ------------------------------------------------------------------

    def _receive(self, message: dict) -> None:
        method = message.get("method")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if not isinstance(method, str):
            return
        with self.lock:
            if method == "transport/disconnected":
                was_active = self.data["state"] in ACTIVE
                self.data["state"] = "disconnected"
                if was_active:
                    req = self.data["requests"].get(self.data["request_key"])
                    if req and req.get("state") in ACTIVE:
                        req["state"] = "interrupted"
                self._release_all_pending_gates(decision="deny")
                self._event("bridge/disconnected", {"reason": params.get("reason"), "automatic_retry": False})
                return
            if self.closed:
                return
            if "id" in message:
                self._handle_agent_request(message, method, params)
                return
            if method == "session/update":
                self._handle_session_update(params)

    def _handle_session_update(self, params: dict) -> None:
        sid = str(params.get("sessionId") or self.data.get("thread_id") or "")
        if sid and self.data.get("thread_id") and sid != self.data["thread_id"]:
            return
        update = params.get("update")
        if not isinstance(update, dict):
            return
        kind = str(update.get("sessionUpdate") or "")
        turn_id = self.data.get("turn_id")
        if not turn_id:
            return

        if kind == "agent_message_chunk":
            delta = _extract_content_text(update.get("content"))
            if delta:
                if self._active_thought_text and not self._thought_completed:
                    self._thought_completed = True
                    self._event("item/completed", {
                        "threadId": sid or self.data["thread_id"],
                        "turnId": turn_id,
                        "item": {
                            "id": f"thought:{turn_id}",
                            "type": "dynamicToolCall",
                            "name": "💭 模型思考过程",
                            "arguments": self._active_thought_text[-4000:],
                            "status": "completed",
                        },
                    })
                self._active_assistant_text += delta
                self._event("item/agentMessage/delta", {
                    "threadId": sid or self.data["thread_id"],
                    "turnId": turn_id,
                    "itemId": f"assistant:{turn_id}",
                    "delta": delta,
                })
            return

        if kind == "agent_thought_chunk":
            delta = _extract_content_text(update.get("content"))
            if delta:
                self._thought_completed = False
                self._active_thought_text += delta
                self._event("item/started", {
                    "threadId": sid or self.data["thread_id"],
                    "turnId": turn_id,
                    "item": {
                        "id": f"thought:{turn_id}",
                        "type": "dynamicToolCall",
                        "name": "💭 模型思考过程",
                        "arguments": self._active_thought_text[-4000:],
                        "status": "running",
                    },
                })
            return

        if kind in ("tool_call", "tool_call_update"):
            tc_id = str(update.get("toolCallId") or f"acp-tc-{self.data['cursor'] + 1}")
            raw_title_val = update.get("title") or update.get("kind")
            matched_mcp = _match_own_mcp_tool(update, self.definitions) if self.gateway is not None else None
            if matched_mcp:
                title = matched_mcp
                self._tc_titles[tc_id] = title
            elif isinstance(raw_title_val, str) and raw_title_val.strip():
                title = raw_title_val.strip()
                self._tc_titles[tc_id] = title
            else:
                title = self._tc_titles.get(tc_id) or "Tool call"
            status = str(update.get("status") or "in_progress").lower()
            raw_in = update.get("rawInput")
            raw_out = update.get("rawOutput")
            content_txt = _extract_content_text(update.get("content"))
            pieces: list[str] = []
            if raw_in not in (None, {}, []):
                pieces.append(raw_in if isinstance(raw_in, str) else json.dumps(raw_in, ensure_ascii=False))
            if raw_out not in (None, {}, []):
                pieces.append(raw_out if isinstance(raw_out, str) else json.dumps(raw_out, ensure_ascii=False))
            if content_txt:
                pieces.append(content_txt)
            detail_text = "\n\n".join(pieces)[:8000]
            done = status in ("completed", "failed", "error", "cancelled", "canceled")
            mapped_status = "failed" if status in ("failed", "error", "cancelled", "canceled") else ("completed" if done else "running")
            if matched_mcp and not done:
                bucket = self._active_mcp_call_ids.setdefault(matched_mcp, [])
                if tc_id not in bucket:
                    bucket.append(tc_id)
            sig = (mapped_status, detail_text)
            if self._last_tc_sig.get(tc_id) == sig:
                return
            self._last_tc_sig[tc_id] = sig
            self._event("item/completed" if done else "item/started", {
                "threadId": sid or self.data["thread_id"],
                "turnId": turn_id,
                "item": {
                    "id": tc_id,
                    "type": "dynamicToolCall",
                    "name": title,
                    "arguments": detail_text,
                    "status": mapped_status,
                },
            })
            return

        if kind == "plan":
            entries = update.get("entries")
            if isinstance(entries, list) and entries:
                summary = "\n".join(
                    f"- [{e.get('status', 'pending')}] {e.get('content', '')}"
                    for e in entries[:20] if isinstance(e, dict)
                )
                self._active_plan_text = summary
                self._event("item/started", {
                    "threadId": sid or self.data["thread_id"],
                    "turnId": turn_id,
                    "item": {
                        "id": f"plan:{turn_id}",
                        "type": "dynamicToolCall",
                        "name": "任务执行计划",
                        "arguments": summary,
                        "status": "running",
                    },
                })
            return

        if kind == "current_mode_update":
            if isinstance(update.get("currentModeId"), str):
                self.current_mode_id = update["currentModeId"]
            return

        if kind == "config_option_update":
            if isinstance(update.get("configOptions"), list):
                self._ingest_session_metadata({"configOptions": update["configOptions"]})

    def _handle_agent_request(self, message: dict, method: str, params: dict) -> None:
        rid = message["id"]
        rpc = self.rpc
        if rpc is None or rpc.closed:
            return

        if method == "session/request_permission":
            options = params.get("options") if isinstance(params.get("options"), list) else []
            tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
            own_mcp_tool = _match_own_mcp_tool(tool_call, self.definitions) if self.gateway is not None else None
            if self.data.get("permission_mode") == "full_access" or own_mcp_tool is not None:
                allow_id = _pick_permission_option(options, allow=True)
                if allow_id:
                    rpc.reply_result(rid, {"outcome": {"outcome": "selected", "optionId": allow_id}})
                else:
                    rpc.reply_result(rid, {"outcome": {"outcome": "cancelled"}})
                return

            approval_id = f"acp-apr-{uuid4().hex[:10]}"
            title = str(tool_call.get("title") or tool_call.get("kind") or "ACP 工具授权请求")
            ap_params = {
                "tool": title,
                "kind": tool_call.get("kind"),
                "arguments": tool_call.get("rawInput") if tool_call.get("rawInput") is not None else tool_call,
            }
            record = {
                "approval_id": approval_id,
                "kind": "acp_permission",
                "method": method,
                "rpc_id": rid,
                "options": copy.deepcopy(options),
                "summary": f"{self.backend_label} 请求执行：{title}",
                "params": ap_params,
                "status": "pending",
                "can_approve": True,
                "can_deny": True,
                "thread_id": self.data["thread_id"],
                "turn_id": self.data["turn_id"],
                "request_key": self.data["request_key"],
                "created_at": utcnow(),
            }
            self.data["approvals"][approval_id] = record
            self._refresh_active_state()
            self._event("approval/required", self._public_approval(record))
            return

        if method == "fs/read_text_file":
            if self.data.get("permission_mode") not in ("supervised", "full_access"):
                rpc.reply_error(rid, -32601, "File access is disabled in safe mode.")
                return
            try:
                raw_path = str(params.get("path") or "")
                p = Path(raw_path).expanduser()
                if not p.is_absolute() or not p.is_file():
                    rpc.reply_error(rid, -32602, "File not found.")
                    return
                raw_bytes = p.read_bytes()[:_MAX_FS_READ_BYTES]
                text = raw_bytes.decode("utf-8", errors="replace")
                line = params.get("line")
                limit = params.get("limit")
                if isinstance(line, int) and line >= 1:
                    lines = text.splitlines(keepends=True)
                    start = line - 1
                    end = start + int(limit) if isinstance(limit, int) and limit > 0 else len(lines)
                    text = "".join(lines[start:end])
                rpc.reply_result(rid, {"content": text})
            except OSError as exc:
                rpc.reply_error(rid, -32000, str(exc))
            return

        if method == "fs/write_text_file":
            if self.data.get("permission_mode") != "full_access":
                rpc.reply_error(rid, -32601, "Direct file write requires full_access mode.")
                return
            try:
                raw_path = str(params.get("path") or "")
                content = params.get("content")
                p = Path(raw_path).expanduser()
                if not p.is_absolute() or not isinstance(content, str):
                    rpc.reply_error(rid, -32602, "Invalid write_text_file parameters.")
                    return
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
                rpc.reply_result(rid, {})
            except OSError as exc:
                rpc.reply_error(rid, -32000, str(exc))
            return

        rpc.reply_error(rid, -32601, f"Unsupported ACP client method: {method}")

    def _handle_mcp_tool_call(self, name: str, arguments: dict) -> tuple[bool, object]:
        if name not in self.definitions or self.dispatch_tool is None:
            return False, {"code": "tool_unavailable", "message": f"Unknown SpiceOwl tool: {name}"}

        policy = self.tool_policy(name, copy.deepcopy(arguments)) if callable(self.tool_policy) else "read"
        if policy == "deny":
            return False, {"code": "tool_denied", "message": "Tool denied by SpiceOwl host policy."}

        with self.lock:
            mode = self.data.get("permission_mode", "safe")
            thread_id = self.data.get("thread_id")
            turn_id = self.data.get("turn_id")
            req_key = self.data.get("request_key")

        if policy == "approval" and mode != "full_access":
            gate_evt = threading.Event()
            decision_box: dict[str, str] = {}
            approval_id = f"mcp-apr-{uuid4().hex[:10]}"
            with self.lock:
                record = {
                    "approval_id": approval_id,
                    "kind": "mcp_tool",
                    "method": "item/tool/call",
                    "summary": f"批准执行 SpiceOwl 工具 {name}",
                    "params": {"tool": name, "arguments": copy.deepcopy(arguments)},
                    "status": "pending",
                    "can_approve": True,
                    "can_deny": True,
                    "thread_id": thread_id,
                    "turn_id": turn_id,
                    "request_key": req_key,
                    "created_at": utcnow(),
                }
                self.data["approvals"][approval_id] = record
                self._pending_gates[approval_id] = (gate_evt, decision_box)
                self._refresh_active_state()
                self._event("approval/required", self._public_approval(record))

            gate_evt.wait(timeout=_APPROVAL_WAIT_SECONDS)
            with self.lock:
                self._pending_gates.pop(approval_id, None)
                chosen = decision_box.get("decision", "deny")
                if chosen not in ("approve", "accept"):
                    return False, {"code": "user_denied", "message": "人工拒绝了该 SpiceOwl 工具调用。"}

        with self.lock:
            bucket = self._active_mcp_call_ids.get(name)
            call_id = bucket.pop(0) if bucket else f"mcp-call-{uuid4().hex[:10]}"
        try:
            ctx = {"thread_id": thread_id, "turn_id": turn_id, "request_key": req_key, "call_id": call_id}
            res = self.dispatch_tool(name, copy.deepcopy(arguments), context=ctx)
            encoded_len = len(json.dumps(res, ensure_ascii=False, default=str).encode("utf-8"))
            if encoded_len > MAX_RESULT_BYTES:
                res = {"truncated": True, "preview": json.dumps(res, ensure_ascii=False, default=str)[: MAX_RESULT_BYTES // 2]}
            with self.lock:
                self._event("tool/result", {"call_id": call_id, "tool": name, "success": True, "result": res})
            return True, res
        except DomainError as exc:
            err = {"code": exc.code, "message": str(exc)}
            with self.lock:
                self._event("tool/result", {"call_id": call_id, "tool": name, "success": False, "result": {"error": err}})
            return False, err
        except Exception as exc:
            err = {"code": "tool_failed", "message": str(exc)}
            with self.lock:
                self._event("tool/result", {"call_id": call_id, "tool": name, "success": False, "result": {"error": err}})
            return False, err

    def decide(self, approval_id: str, decision: str) -> dict:
        _id(approval_id, "approval ID")
        _check(decision in ("approve", "accept", "deny"), "Decision must be approve or deny.")
        accepted = decision in ("approve", "accept")
        canonical = "approve" if accepted else "deny"
        with self.lock:
            row = self.data["approvals"].get(approval_id)
            _check(row is not None, "Unknown approval request.", "not_found")
            _check(row["status"] == "pending", "This approval request is no longer pending.", "codex_approval_resolved")
            row.update(status="resolved", decision=canonical, can_approve=False, can_deny=False)
            kind = row.get("kind")

            if kind == "acp_permission":
                rpc = self.rpc
                if rpc is not None and not rpc.closed:
                    options = row.get("options") or []
                    chosen_id = _pick_permission_option(options, allow=accepted)
                    if chosen_id:
                        rpc.reply_result(row["rpc_id"], {"outcome": {"outcome": "selected", "optionId": chosen_id}})
                    else:
                        rpc.reply_result(row["rpc_id"], {"outcome": {"outcome": "cancelled"}})
            elif kind == "mcp_tool":
                gate = self._pending_gates.get(approval_id)
                if gate is not None:
                    evt, box = gate
                    box["decision"] = canonical
                    evt.set()

            self._refresh_active_state()
            self._event("approval/resolved", self._public_approval(row))
            return self._public_approval(row)

    def _release_all_pending_gates(self, *, decision: str = "deny") -> None:
        for aid, (evt, box) in list(self._pending_gates.items()):
            box["decision"] = decision
            evt.set()
            row = self.data["approvals"].get(aid)
            if row and row.get("status") != "resolved":
                row.update(status="resolved", decision=decision, can_approve=False, can_deny=False)
        self._pending_gates.clear()
        for row in self.data["approvals"].values():
            if row.get("kind") == "acp_permission" and row.get("status") != "resolved":
                row.update(status="resolved", decision="interrupted", can_approve=False, can_deny=False)
                if self.rpc is not None and not self.rpc.closed:
                    try:
                        self.rpc.reply_result(row["rpc_id"], {"outcome": {"outcome": "cancelled"}})
                    except BridgeError:
                        pass

    def interrupt(self, reason: str = "user_interrupt") -> dict:
        with self.lock:
            sid = self.data.get("thread_id")
            tid = self.data.get("turn_id")
            rk = self.data.get("request_key")
            rpc = self.rpc
            self._release_all_pending_gates(decision="deny")
            if rpc is not None and not rpc.closed and sid:
                try:
                    rpc.notify("session/cancel", {"sessionId": sid})
                except BridgeError:
                    pass
            if self.data["state"] in ACTIVE:
                self.data["state"] = "interrupted"
                req = self.data["requests"].get(rk)
                if req and req.get("state") in ACTIVE:
                    req["state"] = "interrupted"
                self.data["turn_id"] = None
                self.data["request_key"] = None
                self._event("bridge/interrupted", {
                    "thread_id": sid,
                    "turn_id": tid,
                    "request_key": rk,
                    "reason": reason,
                    "recovery_required": False,
                })
            return {"interrupted": True, "state": self.data["state"]}

    def disconnect(self) -> dict:
        with self.operation_lock:
            with self.lock:
                self._release_all_pending_gates(decision="deny")
                rpc = self.rpc
                self.rpc = None
                gw = self.gateway
                self.gateway = None
                self.data.update(state="disconnected", thread_id=None, turn_id=None, request_key=None)
            if rpc is not None:
                rpc.close()
            if gw is not None:
                gw.close()
            with self.lock:
                self._event("bridge/disconnected", {"reason": "user_disconnect", "automatic_retry": False})
                return self.status()

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self._release_all_pending_gates(decision="deny")
            rpc = self.rpc
            self.rpc = None
            gw = self.gateway
            self.gateway = None
        if rpc is not None:
            rpc.close()
        if gw is not None:
            gw.close()
