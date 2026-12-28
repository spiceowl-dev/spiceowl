"""Bounded loopback HTTP interface for synthetic runs and host connectivity."""

from http.server import BaseHTTPRequestHandler
from importlib.resources import files
import json
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit

from spiceowl import __version__
from spiceowl._platform import IS_WINDOWS
from spiceowl.domain.common import DomainError, require_id
from spiceowl.local_library import (
    EXECUTE_OPERATIONS as _LOCAL_LIBRARY_EXECUTES,
    READ_OPERATIONS as _LOCAL_LIBRARY_READS,
    LocalLibraryError,
    LocalLibraryManager,
)
from spiceowl.web.payload_helpers import (
    prepare_kwargs_from_payload as _prepare_kwargs_from_payload,
    register_and_probe_diagnosed_host as _register_and_probe_diagnosed_host,
)
from spiceowl.web.static_routes import (
    APP_SCRIPT_MODULES,
    CONNECTOR_CAPABILITIES,
    DEFAULT_WEB_ORIGINS,
    _DISCOVERY_ENDPOINTS,
    _HOST_HEADER_RE,
    _ORIGIN_RE,
    _STATIC_ROUTES,
    _LoopbackHTTPServer,
    _build_static_routes,
    _connect_page_html,
    _live_request,
    _unique,
)


def make_server(controller, port=0, live_client_config=None, *, codex_executable=None,
                codex_model=None, acp_custom_command=None, pdk_lut_path=None,
                circuitgit_client_config=None,
                circuitgit_sdk_path=None, enable_direct_exec=False, allowed_origins=None,
                frame_ancestors=None, ssh_dir=None, bind_host="127.0.0.1",
                auth_token=None, remote_server=False, remote_registry_path=None,
                owner_user=None, owner_hostname=None, rate_limiter=None,
                library_workspace=None):
    token = auth_token if (isinstance(auth_token, str) and auth_token) else secrets.token_urlsafe(32)
    is_remote_server = bool(remote_server)
    auth_verifier = None
    if is_remote_server:
        import getpass as _getpass
        import socket as _socket
        from spiceowl.server_auth import ServerAuthVerifier
        resolved_owner = (str(owner_user).strip() if owner_user else "") or None
        if not resolved_owner:
            try:
                resolved_owner = _getpass.getuser() or None
            except Exception:
                resolved_owner = None
        resolved_hostname = (str(owner_hostname).strip() if owner_hostname else "") or None
        if not resolved_hostname:
            try:
                resolved_hostname = _socket.gethostname() or None
            except OSError:
                resolved_hostname = None
        auth_verifier = ServerAuthVerifier(
            bearer_token=token,
            data_dir=controller.store.directory,
            owner_user=resolved_owner,
            hostname=resolved_hostname,
            rate_limiter=rate_limiter,
        )
    remote_tunnel_manager = None
    if not is_remote_server:
        from pathlib import Path
        from spiceowl.remote_client import RemoteTunnelManager
        ssh_cfg = (Path(ssh_dir).expanduser() / "config") if ssh_dir is not None else None
        reg_p = Path(remote_registry_path).expanduser() if remote_registry_path is not None else None
        remote_tunnel_manager = RemoteTunnelManager(registry_path=reg_p, ssh_config_path=ssh_cfg)
    extra_origins = frozenset(allowed_origins) if allowed_origins is not None else DEFAULT_WEB_ORIGINS
    extra_frame_ancestors = frozenset(
        origin for origin in (frame_ancestors or ())
        if isinstance(origin, str) and _ORIGIN_RE.fullmatch(origin)
    )
    pairing_nonces: dict[str, tuple[str, float]] = {}
    ssh_setup_sessions: dict[str, tuple[str, str, float]] = {}
    local_library = LocalLibraryManager(
        getattr(controller.store, "directory", None),
        explicit_workspace=library_workspace,
    )
    circuitgit_entry_box: dict[str, object] = {"entry": None}
    chipdock_status_box: dict[str, object] = {
        "status": None,
        "seq": 0,
        "client_seen": False,
        "cond": threading.Condition(),
    }
    live_client = None
    if live_client_config is not None:
        from spiceowl.integrations.live import LiveSimulationClient
        live_client = LiveSimulationClient(live_client_config)
    from spiceowl.direct import DirectExecutionManager, DirectRecoverySupervisor
    from spiceowl.batch import DirectBatchManager
    from spiceowl.watch_handoff import WatchHandoffManager, build_codex_bridge_pusher
    from spiceowl.waveform_stage import WaveformStageStore
    from spiceowl.circuit_vcs import CircuitVcsStore
    direct_manager = DirectExecutionManager(controller.store.directory, hosts=getattr(controller, "hosts", None))
    direct_manager.pdk_lut_path = pdk_lut_path
    from spiceowl.onboarding.oa_symbols import connector as oa_connector
    local_library.oa_request = oa_connector(controller, ssh_dir)
    local_library.pdk_lut_path = pdk_lut_path
    local_library.direct_manager = direct_manager if enable_direct_exec else None
    direct_manager.local_library = local_library
    controller.local_library = local_library
    batch_manager = DirectBatchManager(controller.store.directory, direct_manager)
    handoff_manager = WatchHandoffManager(controller.store.directory)
    waveform_stage_store = WaveformStageStore(controller.store.directory / "waveform_stage.json")
    circuit_vcs_store = CircuitVcsStore(controller.store.directory / "circuit_vcs")
    from spiceowl.acp_bridge import UnifiedAgentBridge
    agent_ui_lock = threading.Lock()
    agent_ui_state: dict[str, object] = {"revision": 0, "patches": []}
    last_direct_run_patch_sig: dict[str, tuple] = {}
    workspace_source_box: dict = {}
    mcp_access_file = controller.store.directory / "mcp_access_mode.json"
    mcp_access_box: dict[str, str | None] = {"mode": None}
    try:
        if mcp_access_file.is_file():
            saved_mcp = json.loads(mcp_access_file.read_text(encoding="utf-8"))
            if isinstance(saved_mcp, dict) and saved_mcp.get("mcp_access_mode") in ("read_only", "read_write"):
                mcp_access_box["mode"] = saved_mcp["mcp_access_mode"]
    except (OSError, ValueError):
        pass

    def _get_mcp_access_mode(fallback_perm: str = "safe") -> str:
        from spiceowl.acp_bridge.mcp_connector import normalize_mcp_access_mode
        return normalize_mcp_access_mode(mcp_access_box.get("mode"), fallback_permission_mode=fallback_perm)

    def _set_mcp_access_mode(mode: str) -> str:
        if mode not in ("read_only", "read_write"):
            raise DomainError("mcp_access_mode must be 'read_only' or 'read_write'.")
        mcp_access_box["mode"] = mode
        try:
            mcp_access_file.parent.mkdir(parents=True, exist_ok=True)
            mcp_access_file.write_text(json.dumps({"mcp_access_mode": mode}, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass
        return mode

    def _sync_workspace_source(res: dict, *, host_id: str | None = None, source_origin: str = "ssh") -> None:
        if not isinstance(res, dict):
            return
        text = res.get("text") if isinstance(res.get("text"), str) else res.get("netlist_text")
        if not isinstance(text, str) or not text.strip():
            return
        run_rec = res.get("run") if isinstance(res.get("run"), dict) else {}
        org = res.get("organization") if isinstance(res.get("organization"), dict) else {}
        lib_name = res.get("lib_name") or res.get("library_name") or run_rec.get("library_name") or org.get("library") or None
        cell_name = res.get("cell_name") or run_rec.get("cell_name") or None
        view_name = res.get("view_name") or run_rec.get("view_name") or org.get("view") or None
        project_name = res.get("project_name") or run_rec.get("project_name") or lib_name or cell_name or None
        resolved_host = host_id or res.get("host_id") or run_rec.get("host_id") or None
        resolved_origin = run_rec.get("source_origin") or res.get("source_origin") or source_origin
        support = dict(res.get("support_files") or {}) if isinstance(res.get("support_files"), dict) else {}
        workspace_source_box.clear()
        workspace_source_box.update({
            "host_id": resolved_host,
            "file_name": res.get("file_name") or run_rec.get("file_name"),
            "maestro_config": res.get("maestro_config"),
            "maestro_applied": bool(res.get("maestro_applied")),
            "rnl_applied": bool(res.get("rnl_applied")),
            "from_schematic": bool(res.get("from_schematic")),
            "netlist_text": text,
            "support_files": support,
            "project_name": project_name,
            "library_name": lib_name,
            "cell_name": cell_name,
            "view_name": view_name,
            "entry_path": res.get("entry_path"), "aliases": res.get("aliases", {}),
            "workspace_ref":res.get("workspace_ref"),"external_models":res.get("external_models",{}),
            "source_origin": resolved_origin,
        })

    def record_ui_patch(kind: str, payload: dict) -> int:
        with agent_ui_lock:
            if kind == "direct_run_updated" and isinstance(payload, dict):
                rid = str(payload.get("run_id") or "")
                if rid:
                    sig = (
                        payload.get("state"),
                        payload.get("raw_remote_state"),
                        payload.get("collection_phase"),
                        bool(payload.get("ai_report_ready")),
                        bool(payload.get("has_html")),
                        payload.get("title"),
                        payload.get("mode"),
                    )
                    if last_direct_run_patch_sig.get(rid) == sig:
                        return int(agent_ui_state["revision"])
                    last_direct_run_patch_sig[rid] = sig
                    if len(last_direct_run_patch_sig) > 256:
                        oldest_key = next(iter(last_direct_run_patch_sig))
                        last_direct_run_patch_sig.pop(oldest_key, None)
            rev = int(agent_ui_state["revision"]) + 1
            agent_ui_state["revision"] = rev
            entry = {"revision": rev, "kind": kind, "payload": payload}
            patches = list(agent_ui_state["patches"])
            patches.append(entry)
            agent_ui_state["patches"] = patches[-32:]
        bridge_obj = getattr(controller, "codex", None)
        if bridge_obj is not None and hasattr(bridge_obj, "emit_ui_patch"):
            meta = {"revision": rev, "kind": kind}
            if kind=="workspace_changed":
                meta.update(payload)
            elif kind == "ui_configure" and isinstance(payload, dict):
                meta["changed_fields"] = sorted(payload.keys())[:32]
            elif kind == "library_open" and isinstance(payload, dict):
                p = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
                meta["host_id"] = payload.get("host_id")
                meta["file_name"] = p.get("file_name")
                meta["cell_name"] = p.get("cell_name")
            elif kind == "direct_run_submitted" and isinstance(payload, dict):
                meta["run_id"] = payload.get("run_id")
                meta["host_id"] = payload.get("host_id")
                meta["state"] = payload.get("state")
                meta["simulator"] = payload.get("simulator")
            elif kind == "direct_run_updated" and isinstance(payload, dict):
                meta["run_id"] = payload.get("run_id")
                meta["state"] = payload.get("state")
                meta["raw_remote_state"] = payload.get("raw_remote_state")
                meta["collection_phase"] = payload.get("collection_phase")
                meta["ai_report_ready"] = payload.get("ai_report_ready")
                meta["has_html"] = payload.get("has_html")
                meta["title"] = payload.get("title")
                meta["mode"] = payload.get("mode")
            elif kind == "direct_scope_report_updated" and isinstance(payload, dict):
                meta["scope"] = payload.get("scope")
                meta["project"] = payload.get("project")
                meta["testbench"] = payload.get("testbench")
                meta["title"] = payload.get("title")
                meta["mode"] = payload.get("mode")
            elif kind == "direct_watch_script_updated" and isinstance(payload, dict):
                meta["sha256"] = payload.get("sha256")
                meta["source"] = payload.get("source")
                meta["note"] = payload.get("note")
                meta["rules"] = payload.get("rules")
            elif kind == "chipdock_action" and isinstance(payload, dict):
                meta["operation"] = payload.get("operation")
                if payload.get("project"):
                    meta["project"] = payload.get("project")
                if payload.get("panel"):
                    meta["panel"] = payload.get("panel")
                if payload.get("operation") == "log_milestone":
                    meta["version"] = payload.get("version")
                    meta["title"] = payload.get("title")
                    meta["status"] = payload.get("status")
                    meta["run_id"] = payload.get("run_id")
                elif payload.get("operation") == "open_waveforms":
                    for k in ("mode", "stage_revision", "run_id", "active_view_id", "title", "focus_reason", "view_count"):
                        if payload.get(k) is not None:
                            meta[k] = payload.get(k)
                elif payload.get("operation") == "vcs_updated":
                    for k in ("lib_key", "cell_key", "target_version", "target_rev_id", "pr_number", "ci_status", "title"):
                        if payload.get(k) is not None:
                            meta[k] = payload.get(k)
            bridge_obj.emit_ui_patch(meta)
        return rev

    def _ensure_terminal_run_collected(run_id: str) -> None:
        run_cur = direct_manager.read(run_id)
        if run_cur.get("collection_phase") != "complete" and (
            run_cur.get("raw_remote_state") in {"completed", "failed", "timed_out", "cancelled", "preflight_failed"}
            or run_cur.get("state") in {
                "completed", "simulator_complete_pending_measurements", "failed",
                "timed_out", "cancelled", "cancelled_confirmed", "preflight_failed",
                "oom_killed", "failed_verified", "failed_unverified",
            }
        ):
            try:
                direct_manager.collect(run_id)
            except DomainError:
                pass

    supervisor_ref = {"supervisor": None}

    def on_run_launched(run_record: dict) -> None:
        sup = supervisor_ref.get("supervisor")
        if sup is not None and isinstance(run_record, dict):
            try:
                sup.watch_launched_run(run_record)
            except Exception:
                pass

    definitions, dispatcher = [], None
    ui_base_url_box: dict[str, str] = {"url": f"http://127.0.0.1:{port}"}
    mcp_token_lock = threading.Lock()
    mcp_token_box: dict[str, str | None] = {"token": None}

    def _get_mcp_token() -> str:
        with mcp_token_lock:
            if mcp_token_box["token"] is None:
                from spiceowl.acp_bridge.mcp_connector import ensure_mcp_token
                tok, _ = ensure_mcp_token(controller.store.directory)
                mcp_token_box["token"] = tok
            return str(mcp_token_box["token"])

    if controller.agent_mode == 'standalone':
        from spiceowl.standalone_agent import build_standalone_dispatcher
        dispatcher = build_standalone_dispatcher(controller, live_client=live_client,
            local_workspace_access=not is_remote_server,
            pdk_lut_path=pdk_lut_path, circuitgit_client_config=circuitgit_client_config,
            circuitgit_sdk_path=circuitgit_sdk_path,
            direct_manager=direct_manager if enable_direct_exec else None,
            handoff_manager=handoff_manager,
            ui_patch_sink=record_ui_patch, ssh_dir=ssh_dir,
            active_source_box=workspace_source_box,
            circuitgit_entry_box=circuitgit_entry_box,
            chipdock_status_box=chipdock_status_box,
            waveform_stage_store=waveform_stage_store,
            vcs_store=circuit_vcs_store,
            on_run_launched=on_run_launched,
            ui_base_url_box=ui_base_url_box)
        definitions = [{key: row[key] for key in ('name', 'description', 'inputSchema')}
                       for row in dispatcher.definitions()]
    controller.codex = UnifiedAgentBridge(controller.store.directory / 'codex', mode=controller.agent_mode,
        dispatch_tool=dispatcher.dispatch if dispatcher else None,
        tool_policy=dispatcher.policy if dispatcher else None, tool_definitions=definitions,
        codex_executable=codex_executable, codex_model=codex_model,
        acp_custom_command=acp_custom_command)
    agent_pusher = build_codex_bridge_pusher(controller.codex)
    direct_supervisor = DirectRecoverySupervisor(
        direct_manager,
        interval_seconds=4,
        max_backoff_seconds=120,
        handoff_manager=handoff_manager,
        agent_pusher=agent_pusher,
        on_run_update=lambda rec: record_ui_patch("direct_run_updated", {
            "run_id": rec.get("run_id"),
            "state": rec.get("state"),
            "raw_remote_state": rec.get("raw_remote_state"),
            "collection_phase": rec.get("collection_phase"),
            "ai_report_ready": bool((rec.get("ai_report") or {}).get("available")),
            "has_html": bool((rec.get("ai_report") or {}).get("has_html")),
            "mode": (rec.get("ai_report") or {}).get("mode"),
        }),
    )
    supervisor_ref["supervisor"] = direct_supervisor
    direct_monitor = direct_supervisor.monitor
    direct_supervisor.resume()

    class Handler(BaseHTTPRequestHandler):
        server_version = "SpiceOwl"
        sys_version = ""

        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, *_):
            # Do not log user questions, bodies, tokens, or URLs.
            pass

        def _request_host(self):
            hosts = self.headers.get_all("Host", [])
            if len(hosts) != 1:
                return None
            return hosts[0]

        def _same_host_origins(self):
            host_val = self._request_host()
            if not host_val or not _HOST_HEADER_RE.fullmatch(host_val):
                return set()
            return {f"http://{host_val}", f"https://{host_val}"}

        def _extract_token(self, *, path: str = "", allow_query: bool = False) -> str:
            auth_hdr = self.headers.get("Authorization", "")
            if isinstance(auth_hdr, str) and auth_hdr.lower().startswith("bearer "):
                candidate = auth_hdr[7:].strip()
                if candidate:
                    return candidate
            supplied = self.headers.get("X-SpiceOwl-Token", "")
            if supplied:
                return supplied
            if allow_query and self.command == "GET" and (
                path in ("/api/codex/events", "/api/direct/scope-reports/html", "/ssh/setup")
                or path.endswith("/ai-report.html")
            ):
                q = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                return (q.get("token") or [""])[0]
            return ""

        def _cors_origin(self):
            origin = self.headers.get("Origin")
            if origin is None:
                return None
            actual_port = self.server.server_address[1]
            allowed = {f"http://127.0.0.1:{actual_port}", f"http://localhost:{actual_port}"} | set(extra_origins)
            if is_remote_server:
                allowed |= self._same_host_origins()
            if origin in allowed:
                return origin
            return None

        def _default_csp(self):
            ancestors = " ".join(["'self'", *sorted(extra_frame_ancestors)]) if extra_frame_ancestors else "'none'"
            return (
                "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
                f"connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors {ancestors}; form-action 'self'"
            )

        def _report_html_csp(self):
            ancestors = " ".join(["'self'", *sorted(extra_origins | extra_frame_ancestors)])
            return (
                "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "img-src data:; font-src data:; connect-src 'none'; object-src 'none'; "
                f"base-uri 'none'; frame-ancestors {ancestors}; form-action 'none'"
            )

        def send_content(self, status, body, content_type="application/json; charset=utf-8", *, csp=None, extra_headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", csp or self._default_csp())
            if isinstance(extra_headers, dict):
                for hkey, hval in extra_headers.items():
                    self.send_header(hkey, hval)
            cors_origin = self._cors_origin()
            if cors_origin is not None:
                self.send_header("Access-Control-Allow-Origin", cors_origin)
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Vary", "Origin")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def reply(self, value, status=200):
            self.send_content(status, json.dumps(value, ensure_ascii=False, allow_nan=False).encode())

        def check_origin(self, *, path: str = ""):
            actual_port = self.server.server_address[1]
            host_val = self._request_host()
            origin = self.headers.get("Origin")
            loopback_origins = {f"http://127.0.0.1:{actual_port}", f"http://localhost:{actual_port}"}

            if is_remote_server:
                if not host_val or not _HOST_HEADER_RE.fullmatch(host_val):
                    raise DomainError("Invalid Host header.", "forbidden")
                same_host_origins = {f"http://{host_val}", f"https://{host_val}"}
                allowed_origins = same_host_origins | loopback_origins | set(extra_origins)
                if origin is not None and origin not in allowed_origins:
                    raise DomainError("Cross-origin access is not permitted.", "forbidden")
                if self.command == "OPTIONS":
                    return
                if self.command == "GET" and (path == "/health" or path in _STATIC_ROUTES):
                    return
                if self.command == "POST" and path in ("/api/auth/verify", "/ssh/setup/action"):
                    return
                if path == "/mcp":
                    return
                supplied = self._extract_token(path=path, allow_query=True)
                if not supplied:
                    raise DomainError("请先输入 SpiceOwl Server 登录密码或配对码完成身份验证。", "auth_required")
                if not secrets.compare_digest(supplied, token):
                    if auth_verifier is not None:
                        client_ip = self.client_address[0] if self.client_address else "unknown"
                        allowed, retry_after = auth_verifier.rate_limiter.check(client_ip)
                        if not allowed:
                            self._last_retry_after = retry_after
                            raise DomainError(f"登录失败次数过多，请在 {retry_after} 秒后重试。", "rate_limited")
                        rl = auth_verifier.rate_limiter.record_failure(client_ip)
                        if rl["locked"]:
                            self._last_retry_after = rl["retry_after"]
                            raise DomainError(f"登录失败次数过多，请在 {rl['retry_after']} 秒后重试。", "rate_limited")
                    raise DomainError("请先输入 SpiceOwl Server 登录密码或配对码完成身份验证。", "auth_required")
                return

            authorities = {f"127.0.0.1:{actual_port}", f"localhost:{actual_port}"}
            if host_val not in authorities:
                raise DomainError("This server accepts only its loopback origin.", "forbidden")
            is_web_origin = origin is not None and origin in extra_origins
            if origin is not None and origin not in loopback_origins and not is_web_origin:
                raise DomainError("Cross-origin access is not permitted.", "forbidden")
            if self.command == "OPTIONS":
                return
            if path == "/health" and self.command == "GET":
                return
            if path == "/api/auth/verify" and self.command == "POST":
                return
            if path == "/mcp":
                if is_web_origin:
                    raise DomainError("External web origins cannot invoke the local MCP endpoint directly.", "forbidden")
                return
            if path in ("/connect", "/connect/approve", "/ssh/setup", "/ssh/setup/action"):
                if is_web_origin:
                    raise DomainError("Local confirmation or SSH setup must occur inside the loopback popup.", "forbidden")
                return
            # Cross-origin web app MUST present the paired session token for EVERY API call (including GET & SSE).
            if is_web_origin:
                supplied = self._extract_token(path=path, allow_query=True)
                if not supplied or not secrets.compare_digest(supplied, token):
                    raise DomainError("Pair this web tab with your local SpiceOwl Connector first.", "forbidden")
                return
            if self.command != "GET":
                supplied = self._extract_token(path=path, allow_query=False)
                if not supplied or not secrets.compare_digest(supplied, token):
                    raise DomainError("Refresh the console before making changes.", "forbidden")

        def body(self, max_bytes=16384):
            lengths = self.headers.get_all("Content-Length", [])
            if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not lengths[0].isdigit():
                raise DomainError("A bounded Content-Length is required.")
            size = int(lengths[0])
            if not 0 < size <= max_bytes:
                raise DomainError(f"Request body must be between 1 and {max_bytes} bytes.", "too_large")
            if self.headers.get_content_type() != "application/json":
                raise DomainError("Use application/json.")
            try:
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise DomainError("Incomplete request body.")
                value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            except (UnicodeError, ValueError, RecursionError):
                raise DomainError("Invalid JSON request body.") from None
            if not isinstance(value, dict):
                raise DomainError("Expected a JSON object.")
            return value

        def codex_events(self, query):
            values = parse_qs(query, keep_blank_values=True)
            raw = values.get('after', ['0'])
            last = self.headers.get('Last-Event-ID', '0')
            if set(values) - {'after', 'token'} or len(raw) != 1 or any(not v.isdigit() or len(v) > 15 for v in (*raw, last)):
                raise DomainError('Invalid Codex event cursor.')
            after = max(int(raw[0]), int(last))
            # Validate before sending SSE headers. This endpoint only reads events.
            batch = controller.codex.events(after=after)
            self.send_response(200)
            headers_map = {'Content-Type': 'text/event-stream; charset=utf-8',
                    'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                    'Referrer-Policy': 'no-referrer', 'Connection': 'close'}
            cors_origin = self._cors_origin()
            if cors_origin is not None:
                headers_map['Access-Control-Allow-Origin'] = cors_origin
                headers_map['Access-Control-Allow-Private-Network'] = 'true'
                headers_map['Vary'] = 'Origin'
            for key, value in headers_map.items():
                self.send_header(key, value)
            self.end_headers()
            deadline = time.monotonic() + 15
            try:
                while not controller._closing.is_set():
                    if batch.get('truncated'):
                        gap = {'id': max(0, batch['oldest_cursor'] - 1), 'method': 'bridge/cursor_gap',
                            'params': {'oldest_cursor': batch['oldest_cursor'], 'cursor': batch['cursor']},
                            'thread_id': None, 'turn_id': None, 'request_key': None}
                        self.wfile.write(('event: bridge\ndata: ' + json.dumps(gap) + '\n\n').encode())
                    for event in batch['events']:
                        self.wfile.write(('id: ' + str(event['id']) + '\nevent: bridge\ndata: '
                            + json.dumps(event, ensure_ascii=False, allow_nan=False) + '\n\n').encode())
                        after = event['id']
                    self.wfile.write(b': heartbeat\n\n')
                    self.wfile.flush()
                    if time.monotonic() >= deadline: break
                    if controller._closing.wait(0.25): break
                    batch = controller.codex.events(after=after)
            except (BrokenPipeError, ConnectionError, TimeoutError):
                pass

        def codex_control(self, action, body):
            fields = {
                'connect': ({'backend', 'auth_method', 'model', 'profile', 'permission_mode', 'confirmed_full_access'}, set()),
                'permission': ({'permission_mode', 'confirmed_full_access'}, {'permission_mode'}),
                'thread': ({'permission_mode'}, set()),
                'thread-select': ({'thread_id'}, {'thread_id'}),
                'message': ({'thread_id', 'text', 'request_key', 'model', 'reasoning_effort'}, {'thread_id', 'text', 'request_key'}),
                'approval': ({'approval_id', 'decision'}, {'approval_id', 'decision'}),
                'interrupt': (set(), set()),
                'recover': ({'resolution', 'note', 'confirmed_side_effects_checked'}, set()),
                'disconnect': (set(), set()),
            }
            if action not in fields:
                raise DomainError('Unknown Codex client operation.', 'not_found')
            allowed, required = fields[action]
            if set(body) - allowed or not required <= set(body):
                raise DomainError('Use exactly the documented Codex client arguments.')
            bridge = controller.codex
            if action == 'connect': return bridge.connect(body)
            if action == 'permission': return bridge.set_permission_mode(**body)
            if action == 'thread': return bridge.create_thread(**body)
            if action == 'thread-select': return bridge.select_thread(**body)
            if action == 'message': return bridge.send_message(**body)
            if action == 'approval': return bridge.decide(**body)
            if action == 'interrupt': return bridge.interrupt()
            if action == 'recover': return bridge.reconcile_interrupted(**body)
            return bridge.disconnect()

        def dispatch(self):
            url = urlsplit(self.path)
            path = url.path
            self.check_origin(path=path)
            if self.command == "OPTIONS":
                cors_origin = self._cors_origin()
                if cors_origin is None:
                    raise DomainError("Cross-origin preflight is not permitted.", "forbidden")
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", cors_origin)
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-SpiceOwl-Token, X-SpiceOwl-Expected-User")
                self.send_header("Access-Control-Max-Age", "600")
                self.send_header("Vary", "Origin, Access-Control-Request-Private-Network")
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return
            if self.command == "GET" and path == "/health":
                health_payload = {
                    "ok": True,
                    "product": "spiceowl",
                    "connector": True,
                    "server_mode": is_remote_server,
                    "auth_required": is_remote_server,
                    "version": __version__,
                    "port": self.server.server_address[1],
                    "capabilities": dict(CONNECTOR_CAPABILITIES) | {"remote_tunnel": not is_remote_server},
                }
                if is_remote_server and auth_verifier is not None:
                    health_payload["auth_mode"] = auth_verifier.auth_mode()
                    health_payload["local_only"] = str(bind_host) in ("127.0.0.1", "::1", "localhost")
                return self.reply(health_payload)
            if self.command == "POST" and path == "/api/auth/verify":
                client_ip = self.client_address[0] if self.client_address else "unknown"
                if is_remote_server and auth_verifier is not None:
                    allowed, retry_after = auth_verifier.rate_limiter.check(client_ip)
                    if not allowed:
                        self._last_retry_after = retry_after
                        raise DomainError(f"登录失败次数过多，请在 {retry_after} 秒后重试。", "rate_limited")
                req_body: dict = {}
                if self.headers.get("Content-Length", "0").isdigit() and int(self.headers.get("Content-Length", "0")) > 0:
                    req_body = self.body(max_bytes=2048)
                supplied = ""
                for key in ("secret", "password"):
                    raw_val = req_body.get(key)
                    if isinstance(raw_val, str) and raw_val:
                        supplied = raw_val
                        break
                if not supplied:
                    raw_tok = req_body.get("token")
                    if isinstance(raw_tok, str) and raw_tok.strip():
                        supplied = raw_tok.strip()
                if not supplied:
                    supplied = self._extract_token(path=path, allow_query=False)
                expected_user = ""
                raw_exp = req_body.get("expected_user")
                if isinstance(raw_exp, str) and raw_exp.strip():
                    expected_user = raw_exp.strip()
                elif isinstance(self.headers.get("X-SpiceOwl-Expected-User"), str):
                    expected_user = self.headers.get("X-SpiceOwl-Expected-User", "").strip()

                if is_remote_server and auth_verifier is not None:
                    ok, matched_mode = auth_verifier.verify_login_secret(supplied)
                    if not ok:
                        rl = auth_verifier.rate_limiter.record_failure(client_ip)
                        if rl["locked"]:
                            self._last_retry_after = rl["retry_after"]
                            raise DomainError(
                                f"登录失败次数过多，请在 {rl['retry_after']} 秒后重试。",
                                "rate_limited",
                            )
                        rem = rl["remaining_attempts"]
                        raise DomainError(
                            f"登录密码或配对码无效，请核对后重试（当前窗口还可尝试 {rem} 次）。",
                            "auth_required",
                        )
                    auth_verifier.rate_limiter.record_success(client_ip)
                    if expected_user and auth_verifier.owner_user and expected_user != auth_verifier.owner_user:
                        raise DomainError(
                            f"用户归属不匹配：当前端口运行的是 Linux 用户 '{auth_verifier.owner_user}' 的 SpiceOwl Server，而非预期的 '{expected_user}'。请核对服务器账号或端口号。",
                            "server_owner_mismatch",
                        )
                    return self.reply({
                        "ok": True,
                        "authenticated": True,
                        "server_mode": True,
                        "version": __version__,
                        "auth_mode": matched_mode,
                        "owner_user": auth_verifier.owner_user,
                        "hostname": auth_verifier.hostname,
                        "session_token": auth_verifier.bearer_token,
                        "capabilities": dict(CONNECTOR_CAPABILITIES),
                    })
                if not supplied or not secrets.compare_digest(supplied, token):
                    raise DomainError("登录口令无效，请核对服务器终端打印的口令。", "auth_required")
                return self.reply({
                    "ok": True,
                    "authenticated": True,
                    "server_mode": is_remote_server,
                    "version": __version__,
                    "capabilities": dict(CONNECTOR_CAPABILITIES),
                })
            if self.command == "GET" and path == "/api/v1/discovery":
                disc_data = {
                    "product": "spiceowl",
                    "api_version": "1.0",
                    "version": __version__,
                    "server_mode": is_remote_server,
                    "auth_required": is_remote_server,
                    "capabilities": dict(CONNECTOR_CAPABILITIES),
                    "endpoints": dict(_DISCOVERY_ENDPOINTS),
                }
                if is_remote_server and auth_verifier is not None:
                    disc_data["owner_user"] = auth_verifier.owner_user
                    disc_data["auth_mode"] = auth_verifier.auth_mode()
                return self.reply({"ok": True, "data": disc_data})
            if self.command == "GET" and path == "/connect":
                query = parse_qs(url.query, keep_blank_values=True)
                target = (query.get("origin") or [""])[0]
                if target not in extra_origins:
                    raise DomainError("This origin is not permitted to pair with the local SpiceOwl Connector.", "forbidden")
                now_mono = time.monotonic()
                for stale in [k for k, (_, exp) in pairing_nonces.items() if exp < now_mono]:
                    pairing_nonces.pop(stale, None)
                nonce = secrets.token_urlsafe(24)
                pairing_nonces[nonce] = (target, now_mono + 300.0)
                page = _connect_page_html(target, self.server.server_address[1], nonce)
                return self.send_content(
                    200,
                    page,
                    "text/html; charset=utf-8",
                    csp="default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
                )
            if self.command == "POST" and path == "/connect/approve":
                req = self.body()
                target = req.get("origin")
                nonce = req.get("nonce")
                entry = pairing_nonces.pop(nonce, None) if isinstance(nonce, str) else None
                if entry is None or entry[0] != target or entry[1] < time.monotonic():
                    raise DomainError("Pairing session expired or invalid; reopen from SpiceOwl Web.", "forbidden")
                return self.reply({
                    "authorized": True,
                    "token": token,
                    "version": __version__,
                    "capabilities": dict(CONNECTOR_CAPABILITIES) | {"remote_tunnel": not is_remote_server},
                })
            if self.command == "GET" and path == "/ssh/setup":
                from spiceowl.onboarding.ssh_setup_ui import build_ssh_setup_state, ssh_setup_csp, ssh_setup_html
                query = parse_qs(url.query, keep_blank_values=True)
                actual_port = self.server.server_address[1]
                loopback_origins = {f"http://127.0.0.1:{actual_port}", f"http://localhost:{actual_port}"}
                allowed_targets = set(extra_origins) | loopback_origins
                if is_remote_server:
                    allowed_targets |= self._same_host_origins()
                default_target = next(iter(self._same_host_origins()), f"http://127.0.0.1:{actual_port}") if is_remote_server else f"http://127.0.0.1:{actual_port}"
                target = (query.get("origin") or [default_target])[0]
                if target not in allowed_targets:
                    raise DomainError("This origin is not permitted to open the local SSH setup wizard.", "forbidden")
                now_mono = time.monotonic()
                for stale in [k for k, (_, _, exp) in ssh_setup_sessions.items() if exp < now_mono]:
                    ssh_setup_sessions.pop(stale, None)
                if len(ssh_setup_sessions) >= 32:
                    oldest = min(ssh_setup_sessions, key=lambda k: ssh_setup_sessions[k][2])
                    ssh_setup_sessions.pop(oldest, None)
                request_id = secrets.token_urlsafe(18)
                setup_csrf = secrets.token_urlsafe(24)
                csp_nonce = secrets.token_urlsafe(18)
                ssh_setup_sessions[request_id] = (target, setup_csrf, now_mono + 1800.0)
                initial_alias = (query.get("alias") or [""])[0][:96]
                page = ssh_setup_html(
                    target,
                    request_id,
                    setup_csrf,
                    build_ssh_setup_state(ssh_dir),
                    csp_nonce,
                    brand="SpiceOwl",
                    action_path="/ssh/setup/action",
                    post_message_type="spiceowl.ssh.updated",
                    initial_alias=initial_alias,
                )
                return self.send_content(200, page, "text/html; charset=utf-8", csp=ssh_setup_csp(csp_nonce))
            if self.command == "POST" and path == "/ssh/setup/action":
                from spiceowl.onboarding.ssh_setup_ui import dispatch_ssh_setup_action
                req = self.body(max_bytes=32768)
                req_id = req.get("request_id")
                req_csrf = req.get("csrf")
                entry = ssh_setup_sessions.get(req_id) if isinstance(req_id, str) else None
                if entry is None or entry[2] < time.monotonic() or not isinstance(req_csrf, str) or not secrets.compare_digest(req_csrf, entry[1]):
                    raise DomainError("SSH setup session expired or invalid; reopen the SSH Setup Wizard.", "forbidden")
                action = req.get("action", "")
                payload = req.get("payload")
                result = dispatch_ssh_setup_action(ssh_dir, action, payload)
                if action == "delete_host" and isinstance(payload, dict) and result.get("deleted"):
                    alias = payload.get("alias")
                    if isinstance(alias, str) and alias.strip():
                        remaining = set((result.get("state") or {}).get("existing_aliases") or [])
                        if alias.strip() not in remaining:
                            result["removed_registered_hosts"] = controller.hosts.remove_by_ssh_target(alias.strip())
                elif action == "diagnose" and isinstance(payload, dict) and result.get("ok"):
                    alias = payload.get("alias")
                    diag = result.get("diagnosis") or {}
                    if isinstance(alias, str) and alias.strip():
                        try:
                            host, _, probe_res = _register_and_probe_diagnosed_host(controller.hosts, alias.strip(), diag)
                            if host is not None:
                                result["auto_connected"] = bool((probe_res or {}).get("identity", {}).get("verified"))
                                result["host_id"] = host["host_id"]
                        except Exception:
                            result["auto_connected"] = False
                return self.reply(result)
            if self.command == "GET" and path in _STATIC_ROUTES:
                name, media = _STATIC_ROUTES[path]
                return self.send_content(200, files("spiceowl.web").joinpath("static", name).read_bytes(), media)
            if path.startswith("/api/remote-connect/"):
                if is_remote_server or remote_tunnel_manager is None:
                    raise DomainError("Remote tunnel management is only available on the local SpiceOwl Connector.", "not_found")
                sub_action = path.removeprefix("/api/remote-connect/")
                if self.command == "GET" and sub_action == "context":
                    return self.reply(remote_tunnel_manager.context())
                if self.command == "POST" and sub_action == "parse":
                    from spiceowl.remote_client import _redact_profile, infer_connection_spec
                    req = self.body(max_bytes=8192)
                    allowed_keys = {"connect_code", "name", "url", "ssh_target", "jump_host", "tunnel_mode", "remote_port", "token", "secret", "password", "expected_user", "legacy_rsa"}
                    if set(req) - allowed_keys:
                        raise DomainError("Unsupported fields for remote-connect parse.")
                    secret_arg = req.get("secret") or req.get("password") or req.get("token")
                    spec = infer_connection_spec(
                        connect_code=req.get("connect_code"),
                        name=req.get("name"),
                        url=req.get("url"),
                        ssh_target=req.get("ssh_target"),
                        jump_host=req.get("jump_host"),
                        tunnel_mode=req.get("tunnel_mode"),
                        remote_port=int(req["remote_port"]) if req.get("remote_port") not in (None, "") else None,
                        token=secret_arg,
                        expected_user=req.get("expected_user"),
                        legacy_rsa=req.get("legacy_rsa") if "legacy_rsa" in req else None,
                        registry_path=remote_tunnel_manager._reg_path(),
                        ssh_config_path=remote_tunnel_manager._ssh_config_path,
                    )
                    return self.reply({"ok": True, "spec": _redact_profile(spec)})
                if self.command == "POST" and sub_action == "connect":
                    req = self.body(max_bytes=8192)
                    allowed_keys = {
                        "connect_code", "name", "url", "ssh_target", "jump_host", "tunnel_mode",
                        "remote_port", "token", "secret", "password", "expected_user",
                        "legacy_rsa", "ssh_password", "deploy_key",
                        "prefer_loopback", "remember",
                    }
                    if set(req) - allowed_keys:
                        raise DomainError("Unsupported fields for remote-connect connect.")
                    raw_port = req.get("remote_port")
                    port_arg = int(raw_port) if raw_port not in (None, "") else None
                    secret_arg = req.get("secret") or req.get("password") or req.get("token")
                    res = remote_tunnel_manager.connect(
                        connect_code=req.get("connect_code"),
                        name=req.get("name"),
                        url=req.get("url"),
                        ssh_target=req.get("ssh_target"),
                        jump_host=req.get("jump_host"),
                        tunnel_mode=req.get("tunnel_mode"),
                        remote_port=port_arg,
                        token=secret_arg,
                        expected_user=req.get("expected_user"),
                        legacy_rsa=req.get("legacy_rsa") if "legacy_rsa" in req else None,
                        ssh_password=req.get("ssh_password"),
                        deploy_key=bool(req.get("deploy_key", False)),
                        prefer_loopback=bool(req.get("prefer_loopback", True)),
                        remember=bool(req.get("remember", True)),
                    )
                    return self.reply(res)
                if self.command == "POST" and sub_action == "disconnect":
                    req = self.body(max_bytes=2048) if int(self.headers.get("Content-Length", "0") or "0") > 0 else {}
                    if set(req) - {"name"}:
                        raise DomainError("remote-connect disconnect accepts only optional name.")
                    return self.reply(remote_tunnel_manager.disconnect(req.get("name")))
                raise DomainError("Unknown remote-connect operation.", "not_found")
            if path == "/mcp":
                if controller.agent_mode != "standalone" or dispatcher is None:
                    raise DomainError("Local MCP server is only available in standalone mode.", "not_found")
                supplied_mcp = self.headers.get("X-SpiceOwl-MCP-Token", "")
                if not supplied_mcp:
                    auth_hdr = self.headers.get("Authorization", "")
                    if isinstance(auth_hdr, str) and auth_hdr.lower().startswith("bearer "):
                        supplied_mcp = auth_hdr[7:].strip()
                expected_mcp = _get_mcp_token()
                authed = bool(supplied_mcp) and (
                    secrets.compare_digest(supplied_mcp, expected_mcp)
                    or (is_remote_server and secrets.compare_digest(supplied_mcp, token))
                )
                if not authed:
                    return self.reply({"ok": False, "error": {"code": "unauthorized", "message": "Invalid or missing MCP bearer token."}}, 401)
                if self.command == "GET":
                    return self.reply({"ok": False, "error": {"code": "method_not_allowed", "message": "Use POST /mcp for Streamable HTTP MCP JSON-RPC."}}, 405)
                if self.command == "DELETE":
                    return self.send_content(204, b"", "application/json; charset=utf-8")
                if self.command == "POST":
                    from spiceowl.acp_bridge.mcp_connector import dispatch_streamable_mcp_request
                    req_body = self.body(max_bytes=1024 * 1024 + 8192)
                    perm_fn = lambda: _get_mcp_access_mode(
                        controller.codex.status().get("permission_mode", "safe") if controller.codex else "safe"
                    )
                    status_code, payload = dispatch_streamable_mcp_request(
                        req_body,
                        definitions=dispatcher.definitions(),
                        dispatch_tool=dispatcher.dispatch,
                        tool_policy=dispatcher.policy,
                        permission_mode_fn=perm_fn,
                        ui_base_url=ui_base_url_box["url"],
                    )
                    if payload is None:
                        return self.send_content(status_code, b"", "application/json; charset=utf-8")
                    return self.reply(payload, status_code)
                raise DomainError("Unsupported HTTP method on /mcp.", "method_not_allowed")
            if path.startswith("/api/mcp/"):
                sub_mcp = path.removeprefix("/api/mcp/")
                if controller.agent_mode != "standalone" or dispatcher is None:
                    if self.command == "GET" and sub_mcp == "status":
                        return self.reply({"schema": "spiceowl.mcp-setup.v1", "enabled": False, "clients": {}})
                    raise DomainError("Local MCP setup is only available in standalone mode.", "forbidden")
                from spiceowl.acp_bridge.mcp_connector import (
                    build_mcp_setup_payload,
                    install_mcp_config,
                    launch_agent_desktop_app,
                    open_spiceowl_ui,
                    uninstall_mcp_config,
                )
                live_ui = ui_base_url_box["url"]
                live_mcp = f"{live_ui}/mcp"
                live_tok = _get_mcp_token()
                cur_perm = controller.codex.status().get("permission_mode", "safe") if controller.codex else "safe"
                cur_mcp_access = _get_mcp_access_mode(cur_perm)
                if self.command == "GET" and sub_mcp == "status":
                    return self.reply(build_mcp_setup_payload(
                        mcp_url=live_mcp,
                        ui_url=live_ui,
                        token=live_tok,
                        tool_count=len(definitions),
                        permission_mode=cur_perm,
                        mcp_access_mode=cur_mcp_access,
                    ))
                if self.command == "POST" and sub_mcp == "access":
                    req = self.body(max_bytes=2048)
                    if set(req) != {"mcp_access_mode"}:
                        raise DomainError("MCP access update requires only mcp_access_mode.")
                    next_access = _set_mcp_access_mode(str(req["mcp_access_mode"]))
                    setup = build_mcp_setup_payload(
                        mcp_url=live_mcp, ui_url=live_ui, token=live_tok,
                        tool_count=len(definitions), permission_mode=cur_perm,
                        mcp_access_mode=next_access,
                    )
                    return self.reply({
                        "ok": True,
                        "mcp_access_mode": next_access,
                        "writes_allowed": next_access == "read_write",
                        "setup": setup,
                    })
                if self.command == "POST" and sub_mcp == "install":
                    req = self.body(max_bytes=2048)
                    if set(req) != {"backend"}:
                        raise DomainError("MCP install requires only backend.")
                    res = install_mcp_config(req["backend"], mcp_url=live_mcp, token=live_tok)
                    res["setup"] = build_mcp_setup_payload(
                        mcp_url=live_mcp, ui_url=live_ui, token=live_tok,
                        tool_count=len(definitions), permission_mode=cur_perm,
                        mcp_access_mode=cur_mcp_access,
                    )
                    return self.reply(res)
                if self.command == "POST" and sub_mcp == "uninstall":
                    req = self.body(max_bytes=2048)
                    if set(req) != {"backend"}:
                        raise DomainError("MCP uninstall requires only backend.")
                    res = uninstall_mcp_config(req["backend"])
                    res["setup"] = build_mcp_setup_payload(
                        mcp_url=live_mcp, ui_url=live_ui, token=live_tok,
                        tool_count=len(definitions), permission_mode=cur_perm,
                        mcp_access_mode=cur_mcp_access,
                    )
                    return self.reply(res)
                if self.command == "POST" and sub_mcp == "launch":
                    req = self.body(max_bytes=2048)
                    if set(req) != {"backend"}:
                        raise DomainError("MCP launch requires only backend.")
                    return self.reply(launch_agent_desktop_app(req["backend"]))
                if self.command == "POST" and sub_mcp == "open-ui":
                    req = self.body(max_bytes=2048)
                    if set(req) - {"view", "run_id", "open_browser"}:
                        raise DomainError("MCP open-ui accepts only optional view, run_id, and open_browser.")
                    return self.reply(open_spiceowl_ui(
                        live_ui,
                        view=req.get("view", "direct"),
                        run_id=req.get("run_id"),
                        open_browser=bool(req.get("open_browser", True)),
                        ui_patch_sink=record_ui_patch,
                    ))
                raise DomainError("Unknown MCP operation.", "not_found")
            if self.command == "GET" and path == "/api/state":
                extra_state = {"csrf_token": token, "server_mode": is_remote_server}
                if is_remote_server and auth_verifier is not None:
                    extra_state["owner_user"] = auth_verifier.owner_user
                    extra_state["auth_mode"] = auth_verifier.auth_mode()
                return self.reply(controller.state() | extra_state)
            if path.startswith('/api/codex/'):
                action = path.removeprefix('/api/codex/')
                if self.command == 'GET' and action == 'events':
                    return self.codex_events(url.query)
                if self.command == 'GET' and action == 'approval':
                    query = parse_qs(url.query, keep_blank_values=True)
                    if set(query) != {'approval_id'} or len(query['approval_id']) != 1:
                        raise DomainError('Select one exact pending approval.')
                    return self.reply(controller.codex.approval_details(query['approval_id'][0]))
                if self.command == 'GET' and action == 'ui-patches':
                    query = parse_qs(url.query, keep_blank_values=True)
                    if set(query) - {'after'}:
                        raise DomainError('ui-patches accepts only optional after cursor.')
                    raw_after = (query.get('after') or ['0'])[0]
                    if not raw_after.isdigit() or len(raw_after) > 12:
                        raise DomainError('Invalid ui-patches cursor.')
                    after_rev = int(raw_after)
                    with agent_ui_lock:
                        cur_rev = int(agent_ui_state["revision"])
                        selected = [p for p in agent_ui_state["patches"] if p["revision"] > after_rev]
                    return self.reply({
                        "schema": "spiceowl.codex-ui-patches.v1",
                        "revision": cur_rev,
                        "patches": selected,
                    })
                if self.command == 'GET' and action == 'history':
                    query = parse_qs(url.query, keep_blank_values=True)
                    if set(query) - {'thread_id', 'before', 'before_id', 'limit', 'token'} or 'thread_id' not in query or len(query['thread_id']) != 1:
                        raise DomainError('Codex history requires thread_id and accepts optional before, before_id, limit.')
                    tid = query['thread_id'][0]
                    before_val = None
                    if 'before' in query:
                        if len(query['before']) != 1 or not query['before'][0].isdigit() or len(query['before'][0]) > 12:
                            raise DomainError('Invalid history cursor.')
                        before_val = int(query['before'][0])
                    before_id_val = None
                    if 'before_id' in query:
                        if len(query['before_id']) != 1 or not 1 <= len(query['before_id'][0]) <= 256:
                            raise DomainError('Invalid history item anchor.')
                        before_id_val = query['before_id'][0]
                    limit_val = 60
                    if 'limit' in query:
                        if len(query['limit']) != 1 or not query['limit'][0].isdigit() or len(query['limit'][0]) > 4:
                            raise DomainError('Invalid history limit.')
                        limit_val = int(query['limit'][0])
                    return self.reply(controller.codex.history(
                        tid, before=before_val, before_id=before_id_val, limit=limit_val,
                    ))
                if self.command == 'GET' and action == 'threads':
                    query = parse_qs(url.query, keep_blank_values=True)
                    if set(query) - {'limit', 'token'}:
                        raise DomainError('Codex threads accepts optional limit only.')
                    limit_val = 50
                    if 'limit' in query:
                        if len(query['limit']) != 1 or not query['limit'][0].isdigit() or len(query['limit'][0]) > 4:
                            raise DomainError('Invalid thread list limit.')
                        limit_val = int(query['limit'][0])
                    return self.reply(controller.codex.list_threads(limit=limit_val))
                if url.query: raise DomainError('Codex client operations do not accept extra query arguments.')
                if self.command == 'GET' and action == 'status':
                    return self.reply(controller.codex.status())
                if self.command == 'GET' and action == 'backends':
                    if hasattr(controller.codex, 'list_backends'):
                        return self.reply(controller.codex.list_backends())
                    from spiceowl.acp_bridge import discover_agent_backends
                    found = discover_agent_backends(
                        codex_executable=codex_executable,
                        acp_custom_command=acp_custom_command,
                    )
                    rec = next((b["id"] for b in found if b["installed"]), "gemini")
                    return self.reply({
                        "schema": "spiceowl.agent-backends.v1",
                        "backends": found,
                        "recommended": rec,
                        "active_backend": None,
                    })
                if self.command == 'GET' and action == 'models':
                    return self.reply(controller.codex.list_models())
                if self.command == 'GET' and action == 'auth':
                    return self.reply(controller.codex.auth_status())
                if self.command == 'GET' and action == 'recovery':
                    return self.reply(controller.codex.recovery_report())
                if self.command == 'POST':
                    return self.reply(self.codex_control(action, self.body()), 202)
                raise DomainError('Unknown Codex client operation.', 'not_found')
            if path == '/api/agent/next-action' and self.command == 'POST':
                from spiceowl.orchestrator import evaluate_next_action
                return self.reply(evaluate_next_action(self.body()))
            if path == '/api/agent/eval' and self.command == 'POST':
                from spiceowl.agent_eval import compare_baselines, run_agent_eval
                req = self.body()
                if set(req) - {'baseline', 'repeats'}:
                    raise DomainError('Agent evaluation accepts optional baseline and repeats only.')
                baseline = req.get('baseline', 'compare')
                repeats = req.get('repeats', 1)
                if baseline == 'compare':
                    return self.reply(compare_baselines(repeats=repeats))
                return self.reply(run_agent_eval(baseline=baseline, repeats=repeats))
            if path == "/api/live/runtime" and self.command == "GET":
                if url.query:
                    raise DomainError("Live runtime reads do not accept browser configuration or query parameters.")
                if live_client is None:
                    return self.reply({"enabled": False, "project_id": None, "runtime": None})
                return self.reply({"enabled": True, "project_id": live_client.project_id, "runtime": live_client.runtime()})
            if path == "/api/live/control" and self.command == "POST":
                if url.query:
                    raise DomainError("Live control does not accept query parameters.")
                operation, args, key = _live_request(self.body())
                if live_client is None:
                    raise DomainError("Real simulation is not enabled by this server's operator configuration.", "live_not_configured")
                return self.reply(live_client.execute(operation, args, idempotency_key=key), 202)
            if path == "/api/live/submission" and self.command == "GET":
                query = parse_qs(url.query, keep_blank_values=True)
                if set(query) != {"key"} or len(query["key"]) != 1 or not 8 <= len(query["key"][0]) <= 160 or not query["key"][0].isprintable():
                    raise DomainError("An exact saved submission key is required.")
                if live_client is None:
                    raise DomainError("Real simulation is not enabled by this server's operator configuration.", "live_not_configured")
                return self.reply(live_client.lookup_submission(query["key"][0]))
            if path == "/api/direct/runs" and self.command == "GET":
                if url.query:
                    raise DomainError("Direct runs read does not accept query parameters.")
                batch_map = batch_manager.run_batch_map()
                runs_list = direct_manager.list(batch_map=batch_map)
                return self.reply({
                    "runs": runs_list,
                    "monitor": direct_monitor.snapshot(),
                    "recovery_reports": direct_manager.list_recovery_reports(),
                    "scope_reports": direct_manager.list_scope_reports(),
                })
            if path == "/api/direct/scope-reports" and self.command == "GET":
                if url.query:
                    raise DomainError("Scope reports list does not accept query parameters.")
                return self.reply({"reports": direct_manager.list_scope_reports()})
            if path == "/api/direct/scope-reports/read" and self.command == "GET":
                query = parse_qs(url.query, keep_blank_values=True)
                if set(query) - {"scope", "project", "testbench"} or not {"scope", "project"} <= set(query):
                    raise DomainError("Scope report read requires scope, project, and optional testbench.")
                scope = (query.get("scope") or [""])[0]
                project = (query.get("project") or [""])[0]
                testbench = (query.get("testbench") or [None])[0]
                if testbench == "":
                    testbench = None
                return self.reply({
                    "report": direct_manager.read_scope_report(
                        scope=scope, project=project, testbench=testbench,
                    ),
                })
            if path == "/api/direct/scope-reports/html" and self.command == "GET":
                query = parse_qs(url.query, keep_blank_values=True)
                if set(query) - {"scope", "project", "testbench", "download", "token"} or not {"scope", "project"} <= set(query):
                    raise DomainError("Scope report HTML read requires scope, project, and optional testbench/download.")
                scope = (query.get("scope") or [""])[0]
                project = (query.get("project") or [""])[0]
                testbench = (query.get("testbench") or [None])[0]
                if testbench == "":
                    testbench = None
                rep = direct_manager.read_scope_report(scope=scope, project=project, testbench=testbench)
                html_text = rep.get("html") if isinstance(rep, dict) else None
                if not isinstance(html_text, str) or not html_text.strip():
                    raise DomainError("No saved HTML scope report is available.", "not_found")
                download = (query.get("download") or ["0"])[0] in ("1", "true", "yes")
                slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{project}-{testbench}" if testbench else project).strip("-") or "scope"
                extra = {"Content-Disposition": f'attachment; filename="{slug}-report.html"'} if download else None
                return self.send_content(
                    200,
                    html_text.encode("utf-8"),
                    "text/html; charset=utf-8",
                    csp=self._report_html_csp(),
                    extra_headers=extra,
                )
            if path == "/api/direct/scope-reports/generate" and self.command == "POST":
                req = self.body()
                allowed = {"scope", "project", "testbench", "custom_prompt", "mode"}
                if set(req) - allowed or not {"scope", "project"} <= set(req):
                    raise DomainError("Scope report generation requires scope, project, and optional testbench/custom_prompt/mode.")
                custom_prompt = req.get("custom_prompt")
                if custom_prompt is not None and (not isinstance(custom_prompt, str) or len(custom_prompt) > 2000):
                    raise DomainError("custom_prompt must be a string of at most 2000 characters.")
                raw_mode = req.get("mode")
                mode = "fast" if raw_mode is None else raw_mode
                if not isinstance(mode, str) or mode not in {"fast", "deep"}:
                    raise DomainError("mode must be 'fast' or 'deep'.")
                handoff = direct_supervisor.push_scope_report(
                    scope=req["scope"],
                    project=req["project"],
                    testbench=req.get("testbench"),
                    custom_prompt=custom_prompt,
                    mode=mode,
                )
                return self.reply({"handoff": handoff}, 202)
            if path == "/api/direct/scope-reports/instant" and self.command == "POST":
                req = self.body(max_bytes=65536)
                allowed = {"scope", "project", "testbench", "title", "summary"}
                if set(req) - allowed or not {"scope", "project"} <= set(req):
                    raise DomainError("Instant scope report requires scope, project, and optional testbench/title/summary.")
                saved = direct_manager.render_fast_scope_report(
                    scope=req["scope"],
                    project=req["project"],
                    testbench=req.get("testbench"),
                    title=req.get("title"),
                    summary=req.get("summary"),
                    source="instant",
                    mode="instant",
                )
                record_ui_patch("direct_scope_report_updated", {
                    "scope": req["scope"],
                    "project": req["project"],
                    "testbench": req.get("testbench"),
                    "title": saved.get("title"),
                    "mode": "instant",
                })
                return self.reply({"report": saved})
            if path == "/api/direct/scope-reports/save" and self.command == "POST":
                req = self.body(max_bytes=4 * 1024 * 1024 + 65536)
                allowed = {"scope", "project", "testbench", "title", "summary", "html", "markdown", "run_ids", "source", "mode"}
                if set(req) - allowed or not {"scope", "project"} <= set(req):
                    raise DomainError("Scope report save requires scope, project, and supported report fields only.")
                saved = direct_manager.save_scope_report(
                    scope=req["scope"],
                    project=req["project"],
                    testbench=req.get("testbench"),
                    title=req.get("title"),
                    summary=req.get("summary"),
                    html=req.get("html"),
                    markdown=req.get("markdown"),
                    run_ids=req.get("run_ids"),
                    source=req.get("source") or "user",
                    mode=req.get("mode"),
                )
                record_ui_patch("direct_scope_report_updated", {
                    "scope": req["scope"],
                    "project": req["project"],
                    "testbench": req.get("testbench"),
                    "title": saved.get("title"),
                    "mode": saved.get("mode"),
                })
                return self.reply({"report": saved})
            if path == "/api/local-report/read" and self.command == "POST":
                from pathlib import Path as _Path
                from urllib.parse import unquote as _unquote
                req = self.body(max_bytes=16384)
                if set(req) != {"path"} or not isinstance(req.get("path"), str):
                    raise DomainError("Local report read requires only a string path.", "invalid_local_report")
                raw_path = req["path"].strip()
                if not raw_path or len(raw_path) > 2048 or "\x00" in raw_path:
                    raise DomainError("Invalid local report path.", "invalid_local_report")
                if raw_path.lower().startswith("file://"):
                    parsed_file = urlsplit(raw_path)
                    raw_path = _unquote(parsed_file.path or "")
                    if re.match(r"^/[A-Za-z]:/", raw_path):
                        raw_path = raw_path[1:]
                elif raw_path.startswith("~"):
                    raw_path = str(_Path(raw_path).expanduser())
                candidate = _Path(raw_path)
                if not candidate.is_absolute():
                    raise DomainError("Local report path must be absolute.", "invalid_local_report")
                ext = candidate.suffix.lower()
                allowed_exts = {
                    ".html": "html",
                    ".htm": "html",
                    ".md": "markdown",
                    ".markdown": "markdown",
                    ".svg": "svg",
                    ".txt": "text",
                }
                if ext not in allowed_exts:
                    raise DomainError("Only .html, .htm, .md, .svg, and .txt report files can be previewed.", "invalid_local_report")
                # Reject symlinks anywhere along the requested path.
                probe = candidate
                while True:
                    try:
                        if probe.is_symlink():
                            raise DomainError("Symlink report paths are not permitted.", "forbidden")
                    except OSError:
                        raise DomainError("Report file is inaccessible.", "not_found") from None
                    if probe.parent == probe:
                        break
                    probe = probe.parent
                try:
                    resolved = candidate.resolve(strict=True)
                except OSError:
                    raise DomainError("Report file was not found.", "not_found") from None
                if not resolved.is_file():
                    raise DomainError("Report path is not a regular file.", "not_found")
                state_roots = [controller.store.directory.resolve(), direct_manager.data_dir.resolve()]
                home_root = _Path.home().resolve()
                in_state = any(resolved.is_relative_to(r) for r in state_roots)
                in_home = resolved.is_relative_to(home_root)
                if not (in_state or in_home):
                    raise DomainError("Report file must reside inside the user workspace or SpiceOwl state directory.", "forbidden")
                if not in_state and in_home:
                    rel_parts = resolved.relative_to(home_root).parts
                    for idx, seg in enumerate(rel_parts):
                        if seg.startswith("."):
                            # Allow only ~/.local/state/spiceowl/...
                            if not (idx == 0 and seg == ".local" and len(rel_parts) >= 3 and rel_parts[1] == "state" and rel_parts[2] == "spiceowl"):
                                raise DomainError("Hidden dotfiles and credential directories cannot be read as reports.", "forbidden")
                        if seg.lower() in ("keychains", "cookies", "credentials"):
                            raise DomainError("Protected system directories cannot be read as reports.", "forbidden")
                try:
                    size_bytes = resolved.stat().st_size
                except OSError:
                    raise DomainError("Report file could not be inspected.", "not_found") from None
                if size_bytes > 8 * 1024 * 1024:
                    raise DomainError("Report file exceeds the 8 MiB preview limit.", "invalid_local_report")
                try:
                    content = resolved.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    raise DomainError("Failed to read report file.", "not_found") from None
                return self.reply({
                    "path": str(resolved),
                    "name": resolved.name,
                    "kind": allowed_exts[ext],
                    "size_bytes": size_bytes,
                    "content": content,
                })
            if path == "/api/direct/prepare" and self.command == "POST":
                if url.query:
                    raise DomainError("Direct prepare does not accept query parameters.")
                payload = self.body(max_bytes=2 * 1024 * 1024 + 65536)
                prep_kwargs, _ = _prepare_kwargs_from_payload(payload, allow_recheck=False)
                run = direct_manager.prepare(**prep_kwargs)
                return self.reply({"run": run}, 201)
            if path == "/api/direct/submit" and self.command == "POST":
                if url.query:
                    raise DomainError("Direct submit does not accept query parameters.")
                payload = self.body(max_bytes=2 * 1024 * 1024 + 65536)
                prep_kwargs, recheck_resources = _prepare_kwargs_from_payload(payload, allow_recheck=True)
                run = direct_manager.submit(recheck_resources=recheck_resources, **prep_kwargs)
                on_run_launched(run)
                return self.reply({"run": run}, 202)
            if path == "/api/library/ssh-browse" and self.command == "POST":
                from pathlib import Path as _Path
                from spiceowl.onboarding.ssh_import import browse_remote_netlists
                body = self.body()
                if set(body) - {"host_id", "ssh_target", "path"}:
                    raise DomainError("SSH browse accepts only host_id or ssh_target and an optional path.")
                if not body.get("host_id") and not body.get("ssh_target"):
                    raise DomainError("Provide either host_id or ssh_target.")
                ssh_hostname = None
                if body.get("host_id"):
                    host = controller.hosts.inspect(require_id(body["host_id"], "host ID"))
                    ssh_target = host["ssh_target"]
                    ssh_hostname = host.get("ssh_hostname")
                else:
                    ssh_target = body["ssh_target"]
                ssh_cfg = (_Path(ssh_dir) / "config") if ssh_dir is not None else None
                return self.reply(browse_remote_netlists(
                    ssh_target,
                    ssh_cfg,
                    body.get("path"),
                    ssh_hostname=ssh_hostname,
                ))
            if path == "/api/library/ssh-import" and self.command == "POST":
                from pathlib import Path as _Path
                from spiceowl.onboarding.ssh_import import fetch_remote_netlist
                body = self.body()
                if set(body) - {"host_id", "ssh_target", "path", "include_dependencies"} or "path" not in body:
                    raise DomainError("SSH import requires path and either host_id or ssh_target.")
                if not body.get("host_id") and not body.get("ssh_target"):
                    raise DomainError("Provide either host_id or ssh_target.")
                ssh_hostname = None
                if body.get("host_id"):
                    host = controller.hosts.inspect(require_id(body["host_id"], "host ID"))
                    ssh_target = host["ssh_target"]
                    ssh_hostname = host.get("ssh_hostname")
                else:
                    ssh_target = body["ssh_target"]
                ssh_cfg = (_Path(ssh_dir) / "config") if ssh_dir is not None else None
                include_deps = body.get("include_dependencies", True)
                res = fetch_remote_netlist(
                    ssh_target,
                    ssh_cfg,
                    body["path"],
                    include_dependencies=include_deps,
                    ssh_hostname=ssh_hostname,
                )
                _sync_workspace_source(res, host_id=body.get("host_id"), source_origin="ssh")
                return self.reply(res)
            if path == "/api/library/ssh-export-schematic" and self.command == "POST":
                from pathlib import Path as _Path
                from spiceowl.onboarding.ssh_import import export_remote_schematic
                body = self.body()
                allowed_fields = {"host_id", "ssh_target", "path", "include_maestro", "preserve_rnl", "export_as_subckt", "maestro_view", "maestro_test", "cds_lib"}
                if set(body) - allowed_fields or "path" not in body:
                    raise DomainError("Schematic export requires path and either host_id or ssh_target.")
                if not body.get("host_id") and not body.get("ssh_target"):
                    raise DomainError("Provide either host_id or ssh_target.")
                ssh_hostname = None
                if body.get("host_id"):
                    host = controller.hosts.inspect(require_id(body["host_id"], "host ID"))
                    ssh_target = host["ssh_target"]
                    ssh_hostname = host.get("ssh_hostname")
                else:
                    ssh_target = body["ssh_target"]
                ssh_cfg = (_Path(ssh_dir) / "config") if ssh_dir is not None else None
                res = export_remote_schematic(
                    ssh_target,
                    ssh_cfg,
                    body["path"],
                    include_maestro=body.get("include_maestro", True),
                    preserve_rnl=body.get("preserve_rnl", True),
                    export_as_subckt=body.get("export_as_subckt"),
                    maestro_view=body.get("maestro_view"),
                    maestro_test=body.get("maestro_test"),
                    cds_lib=body.get("cds_lib"),
                    ssh_hostname=ssh_hostname,
                )
                _sync_workspace_source(res, host_id=body.get("host_id"), source_origin="ssh")
                return self.reply(res)
            if path == "/api/library/circuitgit-entry":
                if self.command == "GET":
                    entry = circuitgit_entry_box.get("entry")
                    return self.reply({"active": entry is not None, "entry": entry})
                if self.command == "POST":
                    from spiceowl.onboarding.ssh_import import validate_circuitgit_entry
                    body=self.body(max_bytes=2 * 1024 * 1024 + 65536)
                    ref=body.pop("workspace_ref",None)
                    data={}
                    if ref is not None:
                        from spiceowl.workspace_tree import canonical_source, conflict, resolve_workspace
                        data = canonical_source(resolve_workspace(local_library, ref))
                        body["entry_path"] = data["entry_path"]
                        for k in ("netlist_text","support_files"):
                            conflict(k not in body or body[k]==data[k],"Disk and canvas differ. Refresh.")
                            body[k]=data[k]
                    entry = {**validate_circuitgit_entry(body),**data}
                    from spiceowl.rnl_design import DESIGN_LOCK, Design, design_sha
                    if ref is not None:
                        entry["design_sha256"] = data["workspace_ref"]["design_sha256"]
                    else:
                        entry["design_sha256"] = Design(
                            entry["netlist_text"], entry["support_files"], strict=False
                        ).digest
                    with DESIGN_LOCK:
                        expected = entry.pop("base_design_sha256", None)
                        if expected and expected != design_sha(workspace_source_box.get("netlist_text", ""),
                                                               workspace_source_box.get("support_files")):
                            raise DomainError("Design changed. Refresh the workspace.", "source_changed")
                        circuitgit_entry_box["entry"] = entry
                        _sync_workspace_source(entry, source_origin="circuitgit")
                    return self.reply({"active": True, "entry": entry})
                if self.command == "DELETE":
                    circuitgit_entry_box["entry"] = None
                    if workspace_source_box.get("source_origin") == "circuitgit":
                        workspace_source_box.clear()
                    return self.reply({"active": False, "entry": None})
            if path == "/api/library/local/workspace":
                if self.command == "GET":
                    return self.reply(local_library.get_workspace_info())
                if self.command == "POST":
                    body = self.body()
                    if set(body) - {"workspace_dir", "reset"}:
                        raise DomainError("Local library workspace configuration accepts only workspace_dir or reset.")
                    if body.get("reset") is True:
                        return self.reply(local_library.set_workspace(reset=True))
                    return self.reply(local_library.set_workspace(workspace_dir=body.get("workspace_dir")))
            if path == "/api/library/read" and self.command == "POST":
                body = self.body(max_bytes=65536)
                if set(body) != {"operation", "args"} or not isinstance(body.get("operation"), str) or not isinstance(body.get("args"), dict):
                    raise DomainError("Library read requires exact operation and args object.")
                if body["operation"] not in _LOCAL_LIBRARY_READS:
                    raise DomainError("Unsupported library read operation.")
                return self.reply(local_library.read(body["operation"], body["args"]))
            if path == "/api/library/execute" and self.command == "POST":
                body = self.body(max_bytes=2 * 1024 * 1024 + 65536)
                if (
                    set(body) != {"operation", "args", "idempotency_key"}
                    or not isinstance(body.get("operation"), str)
                    or not isinstance(body.get("args"), dict)
                    or not isinstance(body.get("idempotency_key"), str)
                ):
                    raise DomainError("Library write requires operation, args, and idempotency_key.")
                if body["operation"] not in _LOCAL_LIBRARY_EXECUTES:
                    raise DomainError("Unsupported library write operation.")
                return self.reply(local_library.execute(body["operation"], body["args"], body["idempotency_key"]))
            if path in ("/api/chipdock/waveform-stage", "/api/codex/waveform-stage"):
                if self.command == "GET":
                    return self.reply(waveform_stage_store.get())
                if self.command == "DELETE":
                    waveform_stage_store.clear()
                    return self.reply({"active": False, "revision": waveform_stage_store.get()["revision"], "stage": None})
            if (path.startswith("/api/chipdock/vcs/") and self.command=="POST"
                    and not path.endswith("/state") and workspace_source_box.get("workspace_ref")):
                raise DomainError("Managed designs use the library Git and CI operations.","invalid_state")
            if path == "/api/chipdock/vcs/state" and self.command == "GET":
                q = parse_qs(url.query, keep_blank_values=True)
                lib_key = (q.get("lib_key") or [None])[0] or "workspace"
                cell_key = (q.get("cell_key") or [None])[0] or "top"
                lib_label = (q.get("lib_label") or [""])[0]
                cell_label = (q.get("cell_label") or [""])[0]
                return self.reply(circuit_vcs_store.get_state(lib_key, cell_key, lib_label=lib_label, cell_label=cell_label))
            if path == "/api/chipdock/vcs/snapshot" and self.command == "POST":
                req = self.body(max_bytes=2 * 1024 * 1024 + 65536)
                out = circuit_vcs_store.save_snapshot(
                    str(req.get("lib_key") or "workspace"),
                    str(req.get("cell_key") or "top"),
                    file_name=str(req.get("file_name") or "circuit.scs"),
                    netlist_text=str(req.get("netlist_text") or ""),
                    support_files=req.get("support_files") if isinstance(req.get("support_files"), dict) else None,
                    title=str(req.get("title") or ""),
                    body=str(req.get("body") or ""),
                    version=str(req.get("version") or ""),
                    actor=str(req.get("actor") or "user"),
                    metrics=req.get("metrics") if isinstance(req.get("metrics"), dict) else None,
                    run_id=req.get("run_id"),
                    lib_label=str(req.get("lib_label") or ""),
                    cell_label=str(req.get("cell_label") or ""),
                    rnl_applied=req.get("rnl_applied") if isinstance(req.get("rnl_applied"), bool) else None,
                )
                return self.reply(out, 201)
            if path == "/api/chipdock/vcs/pr" and self.command == "POST":
                req = self.body(max_bytes=2 * 1024 * 1024 + 65536)
                out = circuit_vcs_store.submit_pr(
                    str(req.get("lib_key") or "workspace"),
                    str(req.get("cell_key") or "top"),
                    title=str(req.get("title") or ""),
                    version=str(req.get("version") or ""),
                    labels=req.get("labels") if isinstance(req.get("labels"), list) else None,
                    reason_unmet=str(req.get("reason_unmet") or ""),
                    circuit_changes=str(req.get("circuit_changes") or ""),
                    body=str(req.get("body") or ""),
                    metrics=req.get("metrics") if isinstance(req.get("metrics"), dict) else None,
                    run_id=req.get("run_id"),
                    file_name=str(req.get("file_name") or "circuit.scs"),
                    netlist_text=str(req.get("netlist_text") or ""),
                    support_files=req.get("support_files") if isinstance(req.get("support_files"), dict) else None,
                    actor=str(req.get("actor") or "user"),
                    status=str(req.get("status") or "open"),
                    lib_label=str(req.get("lib_label") or ""),
                    cell_label=str(req.get("cell_label") or ""),
                    rnl_applied=req.get("rnl_applied") if isinstance(req.get("rnl_applied"), bool) else None,
                )
                return self.reply(out, 201)
            if path == "/api/chipdock/vcs/pr/status" and self.command == "POST":
                req = self.body()
                out = circuit_vcs_store.update_pr_status(
                    str(req.get("lib_key") or "workspace"),
                    str(req.get("cell_key") or "top"),
                    int(req.get("pr_number") or 0),
                    str(req.get("status") or "merged"),
                )
                return self.reply(out)
            if path == "/api/chipdock/vcs/rollback" and self.command == "POST":
                req = self.body()
                out = circuit_vcs_store.rollback(
                    str(req.get("lib_key") or "workspace"),
                    str(req.get("cell_key") or "top"),
                    req.get("target") or req.get("rev_id") or req.get("version") or "",
                    reason=str(req.get("reason") or ""),
                    actor=str(req.get("actor") or "user"),
                )
                restored = out["restored"]
                _sync_workspace_source({
                    "text": restored["text"],
                    "file_name": restored["file_name"],
                    "project_name": restored["project_name"],
                    "lib_name": restored["lib_name"],
                    "cell_name": restored["cell_name"],
                    "support_files": restored["support_files"],
                    "rnl_applied": restored["rnl_applied"],
                }, source_origin="circuitgit")
                return self.reply(out)
            if path == "/api/chipdock/vcs/ci/save" and self.command == "POST":
                req = self.body(max_bytes=2 * 1024 * 1024 + 65536)
                out = circuit_vcs_store.save_tb_ci(
                    str(req.get("lib_key") or "workspace"),
                    str(req.get("cell_key") or "top"),
                    name=str(req.get("name") or ""),
                    enabled=bool(req.get("enabled", True)),
                    tb_cell=str(req.get("tb_cell") or ""),
                    tb_file=str(req.get("tb_file") or ""),
                    tb_netlist=str(req.get("tb_netlist") or ""),
                    support_files=req.get("support_files"),
                    simulator=str(req.get("simulator") or "spectre"),
                    host_id=str(req.get("host_id") or ""),
                    analyses=req.get("analyses") if isinstance(req.get("analyses"), list) else None,
                    corners=req.get("corners") if isinstance(req.get("corners"), list) else None,
                    specs=req.get("specs") if isinstance(req.get("specs"), list) else [],
                    lib_label=str(req.get("lib_label") or ""),
                    cell_label=str(req.get("cell_label") or ""),
                )
                return self.reply(out)
            if path == "/api/chipdock/vcs/ci/run" and self.command == "POST":
                req = self.body()
                if not isinstance(req.get("submit_sim", False), bool):
                    raise DomainError("submit_sim must be a boolean.", "invalid_tool_arguments")
                out = circuit_vcs_store.run_tb_ci(
                    str(req.get("lib_key") or "workspace"),
                    str(req.get("cell_key") or "top"),
                    metrics=req.get("metrics") if isinstance(req.get("metrics"), dict) else None,
                    run_id=req.get("run_id"),
                    pr_number=req.get("pr_number"),
                    source_sha256=req.get("source_sha256"),
                    corner=str(req.get("corner") or "TT"),
                    trigger=str(req.get("trigger") or "manual"),
                    direct_manager=direct_manager if enable_direct_exec else None,
                    submit_sim=bool(req.get("submit_sim", False)),
                    host_id=req.get("host_id"),
                )
                return self.reply(out)
            if path == "/api/chipdock/schematic-status":
                cond = chipdock_status_box["cond"]
                if self.command == "GET":
                    with cond:
                        st = chipdock_status_box.get("status")
                    return self.reply({"active": st is not None, "status": st})
                if self.command == "POST":
                    from spiceowl.standalone_agent import validate_chipdock_schematic_status
                    rec = validate_chipdock_schematic_status(self.body(max_bytes=256 * 1024))
                    with cond:
                        seq = int(chipdock_status_box.get("seq") or 0) + 1
                        rec["reported_seq"] = seq
                        chipdock_status_box["seq"] = seq
                        chipdock_status_box["client_seen"] = True
                        chipdock_status_box["status"] = rec
                        cond.notify_all()
                    return self.reply({"ok": True, "status": rec})
            if path == "/api/wizard/status" and self.command == "GET":
                from pathlib import Path as _Path
                from spiceowl.onboarding_wizard import diagnose_local_environment
                return self.reply(diagnose_local_environment(
                    controller.store.directory,
                    hosts=controller.hosts,
                    direct_manager=direct_manager,
                    batch_manager=batch_manager,
                    ssh_config_path=(_Path(ssh_dir) / "config") if ssh_dir is not None else None,
                ))
            if path == "/api/wizard/demo" and self.command == "POST":
                if self.body():
                    raise DomainError("Wizard demo bootstrap takes an empty object.")
                from spiceowl.onboarding_wizard import bootstrap_vivid_demo
                return self.reply(bootstrap_vivid_demo(controller, direct_manager, batch_manager), 201)
            if path == "/api/wizard/quick-connect" and self.command == "POST":
                from spiceowl.onboarding.ssh_discovery import validate_alias
                from spiceowl.onboarding.ssh_setup import diagnose_connection
                req = self.body()
                if set(req) - {"alias"} or "alias" not in req:
                    raise DomainError("Quick connect requires only an SSH alias.")
                alias = validate_alias(req["alias"])
                diag = diagnose_connection(ssh_dir, alias)
                host, created, probe_res = _register_and_probe_diagnosed_host(controller.hosts, alias, diag)
                if host is None:
                    return self.reply({"ok": False, "diagnosis": diag})
                return self.reply({
                    "ok": bool(diag.get("ok")),
                    "host": host,
                    "created": created,
                    "probe": probe_res,
                    "diagnosis": diag,
                })
            if path == "/api/wizard/disconnect" and self.command == "POST":
                from spiceowl.onboarding.ssh_discovery import validate_alias
                req = self.body()
                if set(req) - {"alias"} or "alias" not in req:
                    raise DomainError("Disconnect requires only an SSH alias.")
                alias = validate_alias(req["alias"])
                removed = controller.hosts.remove_by_ssh_target(alias)
                if not removed:
                    host_id = re.sub(r"[^A-Za-z0-9_-]", "-", alias).strip("-")
                    if host_id and not host_id[0].isalnum():
                        host_id = "h-" + host_id
                    if host_id and controller.hosts.remove(host_id[:96]):
                        removed = [host_id[:96]]
                return self.reply({
                    "ok": True,
                    "alias": alias,
                    "disconnected": bool(removed),
                    "removed_hosts": removed,
                })
            if path == "/api/wizard/register-host" and self.command == "POST":
                from spiceowl.onboarding_wizard import quick_register_eda_host
                req = self.body()
                allowed = {
                    "host_id", "label", "ssh_target", "expected_host", "expected_user",
                    "simulator", "simulator_executable", "ssh_hostname", "probe",
                }
                required = {"host_id", "ssh_target", "expected_host", "expected_user"}
                if set(req) - allowed or not required <= set(req):
                    raise DomainError("Host registration requires host_id, ssh_target, expected_host, and expected_user.")
                if "probe" in req and type(req["probe"]) is not bool:
                    raise DomainError("probe must be boolean.")
                host, created = quick_register_eda_host(
                    controller.hosts,
                    host_id=req["host_id"],
                    label=req.get("label") or req["host_id"],
                    ssh_target=req["ssh_target"],
                    expected_host=req["expected_host"],
                    expected_user=req["expected_user"],
                    simulator=req.get("simulator", "spectre"),
                    simulator_executable=req.get("simulator_executable"),
                    ssh_hostname=req.get("ssh_hostname"),
                )
                probe_res = controller.hosts.probe(host["host_id"]) if req.get("probe") else None
                return self.reply({"host": controller.hosts.inspect(host["host_id"]), "created": created, "probe": probe_res}, 201 if created else 200)
            if path == "/api/wizard/first-sim" and self.command == "POST":
                from spiceowl.onboarding_wizard import prepare_first_simulation
                req = self.body(max_bytes=1024 * 1024 + 65536)
                allowed = {
                    "host_id", "simulator", "backend", "template_id", "netlist_text",
                    "run_key", "queue", "partition", "remote_python", "remote_root", "output_format",
                }
                if set(req) - allowed or "host_id" not in req:
                    raise DomainError("First simulation setup requires host_id and supported template parameters only.")
                return self.reply(prepare_first_simulation(
                    direct_manager,
                    host_id=req["host_id"],
                    simulator=req.get("simulator", "spectre"),
                    backend=req.get("backend", "ssh_direct"),
                    template_id=req.get("template_id"),
                    netlist_text=req.get("netlist_text"),
                    run_key=req.get("run_key"),
                    queue=req.get("queue"),
                    partition=req.get("partition"),
                    remote_python=req.get("remote_python", "/usr/bin/python3"),
                    remote_root=req.get("remote_root", ".spiceowl-runs"),
                    output_format=req.get("output_format"),
                ), 201)
            if path == "/api/direct/batches" and self.command == "GET":
                return self.reply({"batches": batch_manager.list()})
            if path == "/api/direct/batches/demo" and self.command == "POST":
                req = self.body()
                if set(req) - {"kind", "batch_id"}:
                    raise DomainError("Batch demo accepts optional kind and batch_id only.")
                kind = req.get("kind", "pvt")
                return self.reply(batch_manager.create_demo_batch(kind=kind, batch_id=req.get("batch_id")), 201)
            if path == "/api/direct/batches/prepare" and self.command == "POST":
                req = self.body(max_bytes=1024 * 1024 + 65536)
                allowed = {
                    "workspace_ref", "batch_id", "netlist_template", "support_files", "kind", "title",
                    "process_corners", "voltages", "temperatures", "voltage_param",
                    "mc_samples", "mc_base_seed", "mc_variation", "mc_seeds",
                    "specs", "max_concurrency", "host_id", "host_ids",
                    "backend", "simulator", "output_format", "cpus", "memory_gib",
                    "wall_seconds", "license_queue_seconds", "enforce_rlimit_as",
                    "scheduler", "include_dirs", "remote_python", "remote_root", "recovery_policy",
                    "project_name", "library_name", "cell_name", "view_name", "source_origin",
                }
                if set(req) - allowed or "batch_id" not in req or not ("workspace_ref" in req or "netlist_template" in req):
                    raise DomainError("Batch prepare requires batch_id, netlist_template, and supported batch fields only.")
                cpus = req.get("cpus", 1)
                memory_gib = req.get("memory_gib", 4.0)
                wall_seconds = req.get("wall_seconds", 3600)
                lq_seconds = req.get("license_queue_seconds", 120)
                enforce_as = req.get("enforce_rlimit_as", False)
                if type(cpus) is not int or not 1 <= cpus <= 4096:
                    raise DomainError("cpus must be an integer between 1 and 4096.")
                if isinstance(memory_gib, bool) or not isinstance(memory_gib, (int, float)) or not 0.0625 <= float(memory_gib) <= 16384:
                    raise DomainError("memory_gib must be a number between 0.0625 and 16384.")
                limits = {
                    "cpu_count": cpus,
                    "memory_bytes": int(round(float(memory_gib) * 2**30)),
                    "wall_seconds": wall_seconds,
                    "license_queue_seconds": lq_seconds,
                    "enforce_rlimit_as": enforce_as,
                }
                created = batch_manager.prepare(
                    batch_id=req["batch_id"],
                    workspace_ref=req.get("workspace_ref"),netlist_template=req.get("netlist_template"),
                    support_files=req.get("support_files"),
                    kind=req.get("kind", "pvt"),
                    title=req.get("title"),
                    process_corners=req.get("process_corners"),
                    voltages=req.get("voltages"),
                    temperatures=req.get("temperatures"),
                    voltage_param=req.get("voltage_param", "vdd"),
                    mc_samples=req.get("mc_samples", 0),
                    mc_base_seed=req.get("mc_base_seed", 1001),
                    mc_variation=req.get("mc_variation", "all"),
                    mc_seeds=req.get("mc_seeds"),
                    specs=req.get("specs"),
                    max_concurrency=req.get("max_concurrency", 4),
                    host_id=req.get("host_id"),
                    host_ids=req.get("host_ids"),
                    backend=req.get("backend", "ssh_direct"),
                    simulator=req.get("simulator", "spectre"),
                    output_format=req.get("output_format", "psfbin"),
                    limits=limits,
                    scheduler=req.get("scheduler"),
                    include_dirs=req.get("include_dirs"),
                    remote_python=req.get("remote_python", "/usr/bin/python3"),
                    remote_root=req.get("remote_root", ".spiceowl-runs"),
                    recovery_policy=req.get("recovery_policy"),
                    project_name=req.get("project_name"),
                    library_name=req.get("library_name"),
                    cell_name=req.get("cell_name"),
                    view_name=req.get("view_name"),
                    source_origin=req.get("source_origin"),
                )
                return self.reply(created, 201)
            if path.startswith("/api/direct/batches/"):
                sub = path.removeprefix("/api/direct/batches/").split("/")
                if len(sub) not in (1, 2):
                    raise DomainError("This endpoint does not exist.", "not_found")
                batch_id = require_id(sub[0], "direct batch ID")
                if len(sub) == 1 and self.command == "GET":
                    return self.reply(batch_manager.report(batch_id))
                if len(sub) == 2 and self.command == "POST":
                    op = sub[1]
                    req = self.body()
                    if op == "dispatch":
                        if set(req) - {"limit", "recheck_resources"}:
                            raise DomainError("Dispatch accepts optional limit and recheck_resources only.")
                        if "recheck_resources" in req and type(req["recheck_resources"]) is not bool:
                            raise DomainError("recheck_resources must be boolean.")
                        return self.reply(batch_manager.dispatch_next(
                            batch_id, limit=req.get("limit"), recheck_resources=req.get("recheck_resources"),
                        ), 202)
                    if op == "refresh":
                        if set(req) - {"auto_collect", "dispatch_more", "recheck_resources"}:
                            raise DomainError("Refresh accepts optional auto_collect, dispatch_more, and recheck_resources only.")
                        for k in ("auto_collect", "dispatch_more", "recheck_resources"):
                            if k in req and type(req[k]) is not bool:
                                raise DomainError(f"{k} must be boolean.")
                        return self.reply(batch_manager.refresh(
                            batch_id,
                            auto_collect=req.get("auto_collect", True),
                            dispatch_more=req.get("dispatch_more", False),
                            recheck_resources=req.get("recheck_resources"),
                        ))
                    if op == "cancel":
                        if req:
                            raise DomainError("Batch cancel takes an empty object.")
                        return self.reply(batch_manager.cancel(batch_id), 202)
                raise DomainError("This endpoint does not exist.", "not_found")
            if path == "/api/direct/demo-waveform" and self.command == "POST":
                req = self.body()
                allowed = {"run_id", "cycles", "glitch_cycle"}
                if set(req) - allowed:
                    raise DomainError("Demo waveform accepts optional run_id, cycles, and glitch_cycle only.")
                run_id = req.get("run_id", "demo-psfbin-500c")
                cycles = req.get("cycles", 500)
                glitch_cycle = req.get("glitch_cycle", 317)
                if type(cycles) is not int or not 10 <= cycles <= 5000:
                    raise DomainError("cycles must be an integer between 10 and 5000.")
                if type(glitch_cycle) is not int or not 0 <= glitch_cycle < cycles:
                    raise DomainError("glitch_cycle must be an integer within [0, cycles - 1].")
                run = direct_manager.create_demo_waveform_run(
                    run_id=run_id, cycles=cycles, glitch_cycle=glitch_cycle,
                )
                return self.reply(
                    {"run": run, "waveforms": direct_manager.waveform_index(run["run_id"], allow_remote=False)},
                    201,
                )
            if path == "/api/direct/watch-events" and self.command == "GET":
                query = parse_qs(url.query, keep_blank_values=True)
                state_filter = query["state"][0] if "state" in query and query["state"] else None
                st = controller.codex.status()
                return self.reply({
                    "events": handoff_manager.list_events(state=state_filter, limit=50),
                    "policy": handoff_manager.get_policy(),
                    "agent_connected": bool(st.get("connected")),
                    "agent_state": st.get("state") or "disconnected",
                })
            if path == "/api/direct/watch-policy" and self.command == "GET":
                return self.reply({"policy": handoff_manager.get_policy()})
            if path == "/api/direct/watch-policy" and self.command == "POST":
                req = self.body()
                updated = handoff_manager.update_policy(req)
                return self.reply({"policy": updated})
            if path == "/api/direct/watch-script" and self.command == "GET":
                if url.query:
                    raise DomainError("Watch script read does not accept query parameters.")
                return self.reply({"script": handoff_manager.read_watch_script()})
            if path == "/api/direct/watch-script" and self.command in ("PUT", "POST"):
                if url.query:
                    raise DomainError("Watch script save does not accept query parameters.")
                req = self.body(max_bytes=320 * 1024)
                allowed = {"code", "edits", "note", "reset", "source"}
                if set(req) - allowed:
                    raise DomainError("Watch script save accepts optional code, edits, note, reset, and source only.")
                if "reset" in req and type(req["reset"]) is not bool:
                    raise DomainError("reset must be boolean.")
                if "code" in req and req["code"] is not None and not isinstance(req["code"], str):
                    raise DomainError("code must be a string.")
                if "note" in req and req["note"] is not None and not isinstance(req["note"], str):
                    raise DomainError("note must be a string.")
                if "source" in req and req["source"] is not None and not isinstance(req["source"], str):
                    raise DomainError("source must be a string.")
                saved = handoff_manager.save_watch_script(
                    code=req.get("code"),
                    edits=req.get("edits"),
                    source=req.get("source") or "user",
                    note=req.get("note"),
                    reset=bool(req.get("reset", False)),
                )
                record_ui_patch("direct_watch_script_updated", {
                    "sha256": saved.get("sha256"),
                    "source": saved.get("source"),
                    "note": saved.get("note"),
                    "rules": saved.get("rules"),
                })
                return self.reply({"script": saved})
            if path == "/api/direct/watch-script/config" and self.command in ("PUT", "POST"):
                if url.query:
                    raise DomainError("Watch script config update does not accept query parameters.")
                req = self.body()
                note = req.get("note")
                source = req.get("source") or "user"
                updates = {k: v for k, v in req.items() if k not in ("note", "source")}
                if not updates:
                    raise DomainError("Provide at least one CONFIG field to update.")
                result = handoff_manager.update_watch_config(updates, source=source, note=note)
                saved = result["script"]
                record_ui_patch("direct_watch_script_updated", {
                    "sha256": saved.get("sha256"),
                    "source": saved.get("source"),
                    "note": saved.get("note"),
                    "rules": saved.get("rules"),
                    "config": saved.get("config"),
                })
                return self.reply({"script": saved, "policy": result["policy"]})
            if path == "/api/direct/watch-script/test" and self.command == "POST":
                if url.query:
                    raise DomainError("Watch script test does not accept query parameters.")
                req = self.body(max_bytes=320 * 1024)
                allowed = {"scenario", "run_id", "log_excerpt", "code"}
                if set(req) - allowed:
                    raise DomainError("Watch script test accepts optional scenario, run_id, log_excerpt, and code only.")
                code = req.get("code")
                if code is not None and not isinstance(code, str):
                    raise DomainError("code must be a string.")
                scenario = req.get("scenario")
                if scenario is not None and (not isinstance(scenario, str) or not scenario.strip()):
                    raise DomainError("scenario must be a non-empty string.")
                log_excerpt = req.get("log_excerpt")
                if log_excerpt is not None and not isinstance(log_excerpt, str):
                    raise DomainError("log_excerpt must be a string.")
                raw_run_id = req.get("run_id")
                run_record = None
                report = None
                host_pool = None
                log_tail = log_excerpt or ""
                if raw_run_id is not None and raw_run_id != "":
                    run_id = require_id(raw_run_id, "direct run ID")
                    run_record = direct_manager.read(run_id)
                    try:
                        report = direct_manager.report(run_id)
                    except DomainError:
                        report = None
                    if not log_tail:
                        run_dir = direct_manager.path(run_id)
                        for rel in (("collected", "psf", "spectre.out"), ("collected", "console.log")):
                            log_file = run_dir.joinpath(*rel)
                            if log_file.is_file() and not log_file.is_symlink():
                                try:
                                    with log_file.open("rb") as fh:
                                        fh.seek(0, 2)
                                        size = fh.tell()
                                        fh.seek(max(0, size - 65536))
                                        log_tail = fh.read(65536).decode("utf-8", errors="replace")
                                except OSError:
                                    log_tail = ""
                                break
                    if hasattr(controller, "hosts") and controller.hosts is not None:
                        host_pool = controller.hosts.list()
                result = handoff_manager.test_watch_script(
                    code=code,
                    scenario=scenario or "queue_timeout",
                    run_record=run_record,
                    report=report,
                    log_tail=log_tail,
                    host_pool=host_pool,
                )
                return self.reply({"test_result": result})
            if path == "/api/direct/watch-script/ai-edit" and self.command == "POST":
                if url.query:
                    raise DomainError("Watch script AI edit does not accept query parameters.")
                req = self.body()
                allowed = {"instruction", "run_id"}
                if set(req) - allowed or "instruction" not in req:
                    raise DomainError("Watch script AI edit requires instruction and optional run_id only.")
                instruction = req.get("instruction")
                if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 2000:
                    raise DomainError("instruction must be a non-empty string of at most 2000 characters.")
                raw_run_id = req.get("run_id")
                run_id = None
                if raw_run_id is not None and raw_run_id != "":
                    run_id = require_id(raw_run_id, "direct run ID")
                handoff = direct_supervisor.push_watch_script_edit(instruction.strip(), run_id=run_id)
                return self.reply({"handoff": handoff}, 202)
            if path == "/api/direct/watch-events/simulate" and self.command == "POST":
                req = self.body()
                allowed = {"scenario"}
                if set(req) - allowed:
                    raise DomainError("Watch handoff simulation accepts only scenario.")
                ev = handoff_manager.simulate_overnight_handoff(scenario=req.get("scenario") or "queue_timeout")
                return self.reply({"event": ev, "events": handoff_manager.list_events(limit=50)}, 201)
            if path.startswith("/api/direct/watch-events/") and path.endswith("/push-agent") and self.command == "POST":
                ev_id = require_id(path.removeprefix("/api/direct/watch-events/").removesuffix("/push-agent"), "watch event ID")
                ev = handoff_manager.push_event_to_agent(ev_id, agent_pusher=agent_pusher)
                return self.reply({"event": ev})
            if path.startswith("/api/direct/watch-events/") and path.endswith("/decision") and self.command == "POST":
                ev_id = require_id(path.removeprefix("/api/direct/watch-events/").removesuffix("/decision"), "watch event ID")
                req = self.body()
                allowed = {"outcome", "rationale", "resource_assessment", "config_changes", "new_run_id", "needs_human_review"}
                if set(req) - allowed or not {"outcome", "rationale"} <= set(req):
                    raise DomainError("Watch decision requires outcome and rationale.")
                ev = handoff_manager.record_agent_decision(
                    ev_id,
                    outcome=req["outcome"],
                    rationale=req["rationale"],
                    resource_assessment=req.get("resource_assessment"),
                    config_changes=req.get("config_changes"),
                    new_run_id=req.get("new_run_id"),
                    needs_human_review=bool(req.get("needs_human_review", False)),
                )
                return self.reply({"event": ev})
            if path == "/api/direct/recovery-reports" and self.command == "GET":
                query = parse_qs(url.query, keep_blank_values=True)
                if set(query) - {"q", "outcome"}:
                    raise DomainError("Recovery report search accepts only q and outcome.")
                q_val = query["q"][0] if "q" in query and query["q"] else None
                outcome_val = query["outcome"][0] if "outcome" in query and query["outcome"] else None
                return self.reply({"reports": direct_manager.list_recovery_reports(query=q_val, outcome=outcome_val)})
            if path.startswith("/api/direct/recovery-reports/") and self.command == "GET":
                target_id = require_id(path.removeprefix("/api/direct/recovery-reports/"), "recovery report ID")
                return self.reply(direct_manager.get_recovery_report(target_id))
            if path == "/api/direct/submission" and self.command == "GET":
                query = parse_qs(url.query, keep_blank_values=True)
                if set(query) != {"key"} or len(query["key"]) != 1:
                    raise DomainError("An exact submission key is required.")
                return self.reply(direct_manager.lookup_submission(query["key"][0]))
            if path.startswith("/api/direct/runs/"):
                sub = path.removeprefix("/api/direct/runs/").split("/")
                if len(sub) not in (1, 2, 3):
                    raise DomainError("This endpoint does not exist.", "not_found")
                run_id = require_id(sub[0], "direct run ID")
                if len(sub) == 1 and self.command == "GET":
                    run = direct_manager.read(run_id)
                    try:
                        rep = direct_manager.report(run_id)
                    except DomainError:
                        rep = None
                    try:
                        wf = direct_manager.waveform_index(run_id, allow_remote=False)
                    except DomainError:
                        wf = None
                    try:
                        ai_rep = direct_manager.read_ai_report(run_id)
                    except DomainError:
                        ai_rep = None
                    return self.reply({"run": run, "report": rep, "waveforms": wf, "ai_report": ai_rep, "monitor": direct_monitor.snapshot(run_id)})
                if len(sub) == 1 and self.command == "DELETE":
                    try:
                        direct_monitor.unwatch(run_id)
                    except (DomainError, KeyError, ValueError):
                        pass
                    return self.reply(direct_manager.delete(run_id))
                if len(sub) == 2 and sub[1] == "ai-report" and self.command == "GET":
                    return self.reply({"run_id": run_id, "ai_report": direct_manager.read_ai_report(run_id)})
                if len(sub) == 2 and sub[1] == "ai-report.html" and self.command == "GET":
                    query = parse_qs(url.query, keep_blank_values=True)
                    if set(query) - {"download", "token"}:
                        raise DomainError("AI report HTML accepts only optional download query parameter.")
                    ai_rep = direct_manager.read_ai_report(run_id)
                    html_text = ai_rep.get("html") if isinstance(ai_rep, dict) else None
                    if not isinstance(html_text, str) or not html_text.strip():
                        raise DomainError("No saved HTML AI report is available for this run.", "not_found")
                    download = (query.get("download") or ["0"])[0] in ("1", "true", "yes")
                    extra = {"Content-Disposition": f'attachment; filename="{run_id}-report.html"'} if download else None
                    return self.send_content(
                        200,
                        html_text.encode("utf-8"),
                        "text/html; charset=utf-8",
                        csp=self._report_html_csp(),
                        extra_headers=extra,
                    )
                if len(sub) == 2 and sub[1] == "ai-report" and self.command == "PUT":
                    req = self.body(max_bytes=4 * 1024 * 1024 + 65536)
                    if set(req) - {"title", "summary", "html", "markdown", "source", "mode"}:
                        raise DomainError("AI report save accepts title, summary, html, markdown, source, and mode only.")
                    saved = direct_manager.save_ai_report(
                        run_id,
                        title=req.get("title"),
                        summary=req.get("summary"),
                        html=req.get("html"),
                        markdown=req.get("markdown"),
                        source=req.get("source") or "user",
                        mode=req.get("mode"),
                    )
                    record_ui_patch("direct_run_updated", {
                        "run_id": run_id,
                        "ai_report_ready": True,
                        "has_html": bool(saved.get("has_html")),
                        "title": saved.get("title"),
                        "mode": saved.get("mode"),
                    })
                    return self.reply({"run_id": run_id, "ai_report": saved, "run": direct_manager.read(run_id)})
                if len(sub) == 2 and sub[1] == "inputs" and self.command == "GET":
                    res = direct_manager.read_inputs(run_id)
                    run_rec = res.get("run") if isinstance(res.get("run"), dict) else {}
                    _sync_workspace_source(
                        res,
                        host_id=run_rec.get("host_id"),
                        source_origin=run_rec.get("source_origin") or "direct",
                    )
                    return self.reply(res)
                if len(sub) == 2 and sub[1] == "waveforms" and self.command == "GET":
                    query = parse_qs(url.query, keep_blank_values=True)
                    if set(query) - {"refresh_remote", "allow_remote"}:
                        raise DomainError("Waveform index accepts only refresh_remote and allow_remote.")
                    refresh_remote = query.get("refresh_remote", ["0"])[0] in ("1", "true", "yes")
                    allow_remote = query.get("allow_remote", ["1"])[0] not in ("0", "false", "no")
                    return self.reply(direct_manager.waveform_index(
                        run_id, refresh_remote=refresh_remote, allow_remote=allow_remote,
                    ))
                if len(sub) == 3 and sub[1] == "waveforms" and self.command == "POST":
                    req = self.body()
                    wf_op = sub[2]
                    if wf_op == "query":
                        allowed = {"dataset", "signals", "x_min", "x_max", "max_points", "mode"}
                        if set(req) - allowed or not {"dataset", "signals"} <= set(req):
                            raise DomainError("Waveform query requires dataset and signals.")
                        if not isinstance(req["dataset"], str) or not req["dataset"].strip():
                            raise DomainError("dataset must be a non-empty string.")
                        for bound_name in ("x_min", "x_max"):
                            bval = req.get(bound_name)
                            if bval is not None and (isinstance(bval, bool) or not isinstance(bval, (int, float))):
                                raise DomainError(f"{bound_name} must be numeric or null.")
                        max_pts = req.get("max_points", 2000)
                        if type(max_pts) is not int or not 16 <= max_pts <= 20000:
                            raise DomainError("max_points must be an integer between 16 and 20000.")
                        mode = req.get("mode", "auto")
                        if mode not in ("auto", "exact"):
                            raise DomainError("mode must be 'auto' or 'exact'.")
                        return self.reply(direct_manager.waveform_query(
                            run_id,
                            req["dataset"],
                            req["signals"],
                            x_min=float(req["x_min"]) if req.get("x_min") is not None else None,
                            x_max=float(req["x_max"]) if req.get("x_max") is not None else None,
                            max_points=max_pts,
                            mode=mode,
                        ))
                    if wf_op == "cycles":
                        allowed = {
                            "dataset", "signals", "period", "clock_signal", "threshold", "edge",
                            "t_start", "t_end", "worst_metric", "worst_signal", "cycle_index",
                            "context_cycles", "overlay_cycles", "max_points_per_cycle",
                        }
                        if set(req) - allowed or not {"dataset", "signals"} <= set(req):
                            raise DomainError("Cycle analysis requires dataset and signals.")
                        if not isinstance(req["dataset"], str) or not req["dataset"].strip():
                            raise DomainError("dataset must be a non-empty string.")
                        for num_field in ("period", "threshold", "t_start", "t_end"):
                            val = req.get(num_field)
                            if val is not None and (isinstance(val, bool) or not isinstance(val, (int, float))):
                                raise DomainError(f"{num_field} must be numeric or null.")
                        for int_field in ("cycle_index", "context_cycles", "overlay_cycles", "max_points_per_cycle"):
                            val = req.get(int_field)
                            if val is not None and type(val) is not int:
                                raise DomainError(f"{int_field} must be an integer or null.")
                        for str_field in ("clock_signal", "worst_signal"):
                            val = req.get(str_field)
                            if val is not None and (not isinstance(val, str) or not val.strip()):
                                raise DomainError(f"{str_field} must be a non-empty string or null.")
                        return self.reply(direct_manager.waveform_cycles(
                            run_id,
                            req["dataset"],
                            req["signals"],
                            period=float(req["period"]) if req.get("period") is not None else None,
                            clock_signal=req.get("clock_signal"),
                            threshold=float(req["threshold"]) if req.get("threshold") is not None else None,
                            edge=req.get("edge", "rising"),
                            t_start=float(req["t_start"]) if req.get("t_start") is not None else None,
                            t_end=float(req["t_end"]) if req.get("t_end") is not None else None,
                            worst_metric=req.get("worst_metric", "peak_to_peak"),
                            worst_signal=req.get("worst_signal"),
                            cycle_index=req.get("cycle_index"),
                            context_cycles=req.get("context_cycles", 0),
                            overlay_cycles=req.get("overlay_cycles", 10),
                            max_points_per_cycle=req.get("max_points_per_cycle", 2000),
                        ))
                    if wf_op == "measure":
                        allowed = {"dataset", "signal", "x_min", "x_max", "tol_pct"}
                        if set(req) - allowed or not {"dataset", "signal"} <= set(req):
                            raise DomainError("Waveform measure requires dataset and signal.")
                        if not isinstance(req["dataset"], str) or not req["dataset"].strip():
                            raise DomainError("dataset must be a non-empty string.")
                        if not isinstance(req["signal"], str) or not req["signal"].strip():
                            raise DomainError("signal must be a non-empty string.")
                        for bound_name in ("x_min", "x_max", "tol_pct"):
                            bval = req.get(bound_name)
                            if bval is not None and (isinstance(bval, bool) or not isinstance(bval, (int, float))):
                                raise DomainError(f"{bound_name} must be numeric or null.")
                        return self.reply(direct_manager.waveform_measure(
                            run_id,
                            req["dataset"],
                            req["signal"],
                            x_min=float(req["x_min"]) if req.get("x_min") is not None else None,
                            x_max=float(req["x_max"]) if req.get("x_max") is not None else None,
                            tol_pct=float(req["tol_pct"]) if req.get("tol_pct") is not None else 2.0,
                        ))
                    raise DomainError("This endpoint does not exist.", "not_found")
                if len(sub) == 3 and sub[1] == "ai-report" and sub[2] == "instant" and self.command == "POST":
                    req = self.body(max_bytes=65536)
                    if set(req) - {"title", "summary", "plots"}:
                        raise DomainError("Instant AI report accepts optional title, summary, and plots only.")
                    _ensure_terminal_run_collected(run_id)
                    saved = direct_manager.render_fast_report(
                        run_id,
                        title=req.get("title"),
                        summary=req.get("summary"),
                        plots=req.get("plots"),
                        source="instant",
                        mode="instant",
                    )
                    record_ui_patch("direct_run_updated", {
                        "run_id": run_id,
                        "ai_report_ready": True,
                        "has_html": True,
                        "title": saved.get("title"),
                        "mode": "instant",
                    })
                    return self.reply({"run_id": run_id, "ai_report": saved, "run": direct_manager.read(run_id)})
                if len(sub) == 2 and self.command == "POST":
                    op = sub[1]
                    req = self.body(max_bytes=4 * 1024 * 1024 + 65536 if op == "ai-report" else 16384)
                    if op == "stage":
                        if req:
                            raise DomainError("Stage takes an empty object.")
                        return self.reply({"run": direct_manager.stage(run_id)}, 202)
                    if op == "stage-and-launch":
                        if set(req) - {"recheck_resources"} or ("recheck_resources" in req and type(req["recheck_resources"]) is not bool):
                            raise DomainError("Stage and launch accepts an empty object or boolean recheck_resources.")
                        run = direct_manager.stage_and_launch(run_id, recheck_resources=bool(req.get("recheck_resources", False)))
                        on_run_launched(run)
                        return self.reply({"run": run}, 202)
                    if op == "launch":
                        if set(req) - {"recheck_resources"} or ("recheck_resources" in req and type(req["recheck_resources"]) is not bool):
                            raise DomainError("Launch accepts an empty object or boolean recheck_resources.")
                        run = direct_manager.launch(run_id, recheck_resources=req.get("recheck_resources"))
                        on_run_launched(run)
                        return self.reply({"run": run}, 202)
                    if op == "status":
                        if req:
                            raise DomainError("Status check takes an empty object.")
                        return self.reply({"run": direct_manager.status(run_id)})
                    if op == "cancel":
                        if set(req) - {"action_key"}:
                            raise DomainError("Cancel accepts an empty object or an explicit action_key.")
                        return self.reply({"cancel": direct_manager.cancel(run_id, action_key=req.get("action_key")), "run": direct_manager.read(run_id)}, 202)
                    if op == "collect":
                        if req:
                            raise DomainError("Collect takes an empty object.")
                        collected = direct_manager.collect(run_id)
                        try:
                            rep = direct_manager.report(run_id)
                        except DomainError:
                            rep = None
                        return self.reply({"run": collected, "report": rep}, 202)
                    if op == "ai-report":
                        if req.get("action") == "save":
                            if set(req) - {"action", "title", "summary", "html", "markdown", "source", "mode"}:
                                raise DomainError("AI report save accepts action, title, summary, html, markdown, source, and mode only.")
                            saved = direct_manager.save_ai_report(
                                run_id,
                                title=req.get("title"),
                                summary=req.get("summary"),
                                html=req.get("html"),
                                markdown=req.get("markdown"),
                                source=req.get("source") or "user",
                                mode=req.get("mode"),
                            )
                            record_ui_patch("direct_run_updated", {
                                "run_id": run_id,
                                "ai_report_ready": True,
                                "has_html": bool(saved.get("has_html")),
                                "title": saved.get("title"),
                                "mode": saved.get("mode"),
                            })
                            return self.reply({"run_id": run_id, "ai_report": saved, "run": direct_manager.read(run_id)})
                        if set(req) - {"force", "custom_prompt", "mode"} or ("force" in req and type(req["force"]) is not bool):
                            raise DomainError("AI report request accepts optional boolean force, mode ('fast'|'deep'), and custom_prompt.")
                        raw_mode = req.get("mode")
                        mode = "fast" if raw_mode is None else raw_mode
                        if not isinstance(mode, str) or mode not in {"fast", "deep"}:
                            raise DomainError("mode must be 'fast' or 'deep'.")
                        custom_prompt = req.get("custom_prompt")
                        if custom_prompt is not None and (not isinstance(custom_prompt, str) or len(custom_prompt) > 2000):
                            raise DomainError("custom_prompt must be a string of at most 2000 characters.")
                        _ensure_terminal_run_collected(run_id)
                        handoff = direct_supervisor.push_completion_report(
                            run_id,
                            force=bool(req.get("force", True)),
                            custom_prompt=custom_prompt,
                            mode=mode,
                        )
                        return self.reply({"run_id": run_id, "handoff": handoff, "run": direct_manager.read(run_id)}, 202)
                    if op == "watch":
                        if set(req) - {"allow_collect"} or ("allow_collect" in req and type(req["allow_collect"]) is not bool):
                            raise DomainError("Watch accepts an empty object or boolean allow_collect.")
                        try:
                            receipt = direct_monitor.watch(run_id, allow_collect=req.get("allow_collect", False))
                            direct_monitor.start()
                        except ValueError as exc:
                            raise DomainError(str(exc), "watch_unavailable") from None
                        return self.reply({"monitor": receipt, "run": direct_manager.read(run_id)}, 202)
                    if op == "unwatch":
                        if req:
                            raise DomainError("Unwatch takes an empty object.")
                        try:
                            receipt = direct_monitor.unwatch(run_id)
                        except ValueError as exc:
                            raise DomainError(str(exc), "watch_unavailable") from None
                        return self.reply({"monitor": receipt, "run": direct_manager.read(run_id)})
                    if op == "policy":
                        return self.reply({"run": direct_manager.set_recovery_policy(run_id, req)})
                    if op == "recover":
                        if set(req) - {"execute"} or ("execute" in req and type(req["execute"]) is not bool):
                            raise DomainError("Recover accepts an empty object or boolean execute.")
                        outcome = direct_manager.evaluate_and_recover(
                            run_id, execute=req.get("execute", True), monitor=direct_monitor,
                        )
                        return self.reply(outcome, 202 if outcome["decision"].get("result") == "allow" else 200)
                raise DomainError("This endpoint does not exist.", "not_found")
            if self.command == "POST" and path == "/api/demo":
                if self.body():
                    raise DomainError("Demo loading takes an empty object.")
                return self.reply(controller.seed_demo())
            if self.command == "POST" and path == "/api/connections":
                return self.reply(controller.add_connection(self.body()), 201)
            if self.command == "POST" and path == "/api/diagnose":
                return self.reply(controller.diagnose(self.body()), 202)
            if self.command == "POST" and path == "/api/agent-questions":
                return self.reply(controller.ask(self.body()), 202)
            if self.command == "GET" and path == "/api/hosts":
                return self.reply({"hosts": controller.hosts.list()})
            if self.command == "POST" and path == "/api/hosts":
                host, created = controller.hosts.register(self.body())
                return self.reply(host, 201 if created else 200)
            if self.command == "POST" and path == "/api/hosts/import-pool":
                body = self.body()
                if set(body) != {"template_id", "names"}:
                    raise DomainError("Pool import requires only template_id and names.")
                return self.reply(controller.hosts.import_pool(body["template_id"], body["names"]))
            if self.command == "POST" and path == "/api/hosts/scan":
                body = self.body()
                if not body:
                    return self.reply(controller.hosts.scan())
                if set(body) != {"host_ids"} or not isinstance(body["host_ids"], list):
                    raise DomainError("Pool scan takes an empty object or exactly a host_ids list.")
                return self.reply(controller.hosts.scan(body["host_ids"]))
            if self.command == "POST" and path == "/api/hosts/live-status":
                from spiceowl.host_activity import inspect_pool_live_status
                body = self.body()
                if not body:
                    return self.reply(inspect_pool_live_status(controller.hosts, direct_manager, include_licenses=True))
                if set(body) != {"host_ids"} or not isinstance(body["host_ids"], list):
                    raise DomainError("Live status takes an empty object or exactly a host_ids list.")
                return self.reply(inspect_pool_live_status(controller.hosts, direct_manager, host_ids=body["host_ids"], include_licenses=False))
            if self.command == "POST" and path == "/api/placement/recommend":
                body = self.body()
                if "host_ids" in body:
                    host_ids = body.pop("host_ids")
                    if not isinstance(host_ids, list):
                        raise DomainError("Placement host_ids must be a list of registered host IDs.")
                    return self.reply(controller.hosts.recommend(body, host_ids))
                return self.reply(controller.hosts.recommend(body))
            if self.command == "POST" and path == "/api/execution/plan":
                return self.reply(controller.plan_execution(self.body()))
            parts = path.strip("/").split("/")
            if len(parts) >= 3 and parts[0] == "api":
                identifier = require_id(parts[2])
                if parts[1] == "agent-questions" and len(parts) == 3 and self.command == "GET":
                    return self.reply(controller.questions.get(identifier))
                if parts[1] == "native-agents" and len(parts) == 4 and parts[3] == "probe" and self.command == "POST":
                    if self.body():
                        raise DomainError("Agent readiness check takes an empty object.")
                    return self.reply(controller.probe_native_agent(identifier))
                if parts[1] == "hosts" and len(parts) == 4 and parts[3] == "probe" and self.command == "POST":
                    if self.body():
                        raise DomainError("A host probe takes an empty object and uses its registered profile.")
                    return self.reply(controller.hosts.probe(identifier))
                if parts[1] == "connections":
                    if len(parts) == 3 and self.command == "PATCH":
                        return self.reply(controller.change_connection(identifier, self.body()))
                    if len(parts) == 3 and self.command == "DELETE":
                        if self.body():
                            raise DomainError("Removal takes an empty object.")
                        return self.reply(controller.remove_connection(identifier))
                    if len(parts) == 4 and parts[3] == "probe" and self.command == "POST":
                        body = self.body()
                        if set(body) != {"level"}:
                            raise DomainError("A probe requires only level.")
                        return self.reply(controller.probe(identifier, body["level"]))
                if parts[1] == "runs":
                    if len(parts) == 3 and self.command == "GET":
                        return self.reply(controller.store.get("run", identifier))
                    if len(parts) == 4 and parts[3] == "advance" and self.command == "POST":
                        if self.body():
                            raise DomainError("Replay takes an empty object.")
                        return self.reply(controller.advance(identifier))
                if parts[1] == "sessions" and len(parts) == 3 and self.command == "GET":
                    query = parse_qs(url.query, keep_blank_values=True)
                    raw = query.get("after", ["0"])
                    if set(query) - {"after"} or len(raw) != 1 or not raw[0].isdigit() or len(raw[0]) > 15:
                        raise DomainError("Invalid event cursor.")
                    return self.reply(controller.store.session(identifier, int(raw[0])))
                if parts[1] == "turns" and len(parts) == 4 and parts[3] == "cancel" and self.command == "POST":
                    if self.body():
                        raise DomainError("Cancellation takes an empty object.")
                    return self.reply(controller.store.cancel_turn(identifier))
            raise DomainError("This endpoint does not exist.", "not_found")

        def handle_request(self):
            self._last_retry_after = None
            try:
                self.dispatch()
            except LocalLibraryError as exc:
                self.send_content(
                    exc.status,
                    json.dumps(
                        {"error": {"code": exc.code, "message": str(exc), "details": exc.details}},
                        ensure_ascii=False,
                        allow_nan=False,
                    ).encode(),
                )
            except DomainError as exc:
                status = {
                    "auth_required": 401,
                    "server_owner_mismatch": 403,
                    "rate_limited": 429,
                    "not_found": 404,
                    "conflict": 409,
                    "unresolved_turn": 409,
                    "busy": 429,
                    "forbidden": 403,
                    "too_large": 413,
                }.get(exc.code, 400)
                err_payload = {"code": exc.code, "message": str(exc)}
                extra_hdrs = None
                if exc.code == "rate_limited" and isinstance(self._last_retry_after, int) and self._last_retry_after > 0:
                    err_payload["retry_after"] = self._last_retry_after
                    extra_hdrs = {"Retry-After": str(self._last_retry_after)}
                self.send_content(
                    status,
                    json.dumps({"error": err_payload}, ensure_ascii=False, allow_nan=False).encode(),
                    extra_headers=extra_hdrs,
                )
            except (TimeoutError, ConnectionError):
                self.close_connection = True
            except Exception:
                self.reply({"error": {"code": "internal_error", "message": "The local operation failed. Stored history is preserved."}}, 500)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = handle_request

    try:
        server = _LoopbackHTTPServer((bind_host, port), Handler)
    except BaseException:
        try:
            direct_supervisor.stop(timeout=1)
        except Exception:
            pass
        if controller.codex is not None:
            try:
                controller.codex.close()
            except Exception:
                pass
            controller.codex = None
        raise
    ui_base_url_box["url"] = f"http://127.0.0.1:{server.server_address[1]}"
    server.spiceowl_token = token
    server.get_mcp_token = _get_mcp_token
    server.remote_server = is_remote_server
    server.auth_verifier = auth_verifier
    server.remote_tunnel_manager = remote_tunnel_manager
    server.controller = controller
    server.direct_manager = direct_manager
    server.batch_manager = batch_manager
    server.handoff_manager = handoff_manager
    server.direct_supervisor = direct_supervisor
    server.circuitgit_entry_box = circuitgit_entry_box
    server.chipdock_status_box = chipdock_status_box
    server.waveform_stage_store = waveform_stage_store
    server.circuit_vcs_store = circuit_vcs_store
    server.workspace_source_box = workspace_source_box
    server.local_library = local_library
    from spiceowl.workspace_tree import watch
    stop_watch=watch(local_library,record_ui_patch)
    original_close = server.server_close
    def close_with_monitor():
        stop_watch()
        try:
            if remote_tunnel_manager is not None:
                remote_tunnel_manager.close_all()
        finally:
            try:
                direct_supervisor.stop(timeout=1)
            finally:
                original_close()
    server.server_close = close_with_monitor
    return server
