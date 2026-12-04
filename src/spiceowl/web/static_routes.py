"""Static asset routing, loopback HTTP server, and connector authorization popup HTML."""

from html import escape as html_escape
from http.server import ThreadingHTTPServer
import json
import re
import socketserver

from spiceowl._platform import IS_WINDOWS
from spiceowl.domain.common import DomainError
from spiceowl.web.showcase_assets import SHOWCASE_ASSETS

APP_SCRIPT_MODULES = (
    "app-core.js",
    "app-direct.js",
    "app-library.js",
    "app-overview.js",
    "app-agent.js",
    "app.js",
)

DEFAULT_WEB_ORIGINS = frozenset({"https://spiceowl-dev.github.io", "https://ainalog-dev.github.io", "https://chipdock-dev.github.io"})
CONNECTOR_CAPABILITIES = {
    "ssh_setup": True,
    "ssh_import": True,
    "embed": True,
    "acp": True,
    "mcp_server": True,
    "chipdock_workbench": True,
    "codex_history": True,
    "local_library": True,
}
_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9._-]+(?::\d{1,5})?$")
_HOST_HEADER_RE = re.compile(r"^(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9._-]+)(?::\d{1,5})?$")


class _LoopbackHTTPServer(ThreadingHTTPServer):
    """Loopback HTTP server avoiding Windows SO_REUSEADDR conflicts and DNS stalls."""

    allow_reuse_address = not IS_WINDOWS
    daemon_threads = True

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name = str(self.server_address[0])
        self.server_port = self.server_address[1]


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DomainError("Duplicate JSON keys are not allowed.")
        result[key] = value
    return result


def _live_request(body):
    if set(body) - {"operation", "args", "idempotency_key"} or not {"operation", "args"} <= set(body):
        raise DomainError("Live control requires only operation, args and an optional idempotency_key.")
    operation, args = body["operation"], body["args"]
    if not isinstance(operation, str) or operation not in {"scan", "submit", "status", "collect", "watch", "unwatch"} or not isinstance(args, dict):
        raise DomainError("Unsupported live simulation operation.")
    expected = set() if operation == "scan" else {"configuration", "source_commit"}
    if operation in {"status", "collect", "watch", "unwatch"}:
        expected.add("run_id")
    if set(args) - {"project_id"} != expected:
        raise DomainError("Live control requires the exact project, configuration, commit and run identity for this operation.")
    for field in ("project_id", "configuration", "run_id"):
        if field in args and (not isinstance(args[field], str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,179}", args[field])):
            raise DomainError("Invalid live simulation identity: " + field)
    if "source_commit" in args and (not isinstance(args["source_commit"], str) or not re.fullmatch("[a-f0-9]{40}", args["source_commit"])):
        raise DomainError("A full lowercase source commit is required.")
    key = body.get("idempotency_key")
    if "idempotency_key" in body and (operation not in {"submit", "collect"} or not isinstance(key, str) or not 8 <= len(key) <= 160 or not key.isprintable()):
        raise DomainError("A stable printable key is accepted only for submit or collect.")
    return operation, args, key


def _build_static_routes() -> dict[str, tuple[str, str]]:
    routes: dict[str, tuple[str, str]] = {
        "/": ("index.html", "text/html; charset=utf-8"),
        "/app.css": ("app.css", "text/css; charset=utf-8"),
        "/owl.svg": ("owl.svg", "image/svg+xml"),
        "/workflow.html": ("workflow.html", "text/html; charset=utf-8"),
        "/workflow.js": ("workflow.js", "text/javascript; charset=utf-8"),
        "/workflow.css": ("workflow.css", "text/css; charset=utf-8"),
    }
    for script_name in APP_SCRIPT_MODULES:
        routes["/" + script_name] = (script_name, "text/javascript; charset=utf-8")
    for filename in (
        "bootstrap-dut.publication.scs",
        "bootstrap-tb.publication.scs",
        "inverter-dut.publication.scs",
        "bootstrap-evidence.publication.json",
        "source-manifest.json",
    ):
        routes["/" + filename] = (
            filename,
            "application/json; charset=utf-8" if filename.endswith(".json") else "text/plain; charset=utf-8",
        )
    media_types = {
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".svg": "image/svg+xml",
        ".webp": "image/webp",
    }
    for filename in SHOWCASE_ASSETS:
        routes["/" + filename] = (filename, media_types["." + filename.rsplit(".", 1)[1]])
    return routes


_STATIC_ROUTES = _build_static_routes()
_DISCOVERY_ENDPOINTS = {
    "health": "GET /health",
    "auth.verify": "POST /api/auth/verify",
    "state": "GET /api/state",
    "hosts.list": "GET /api/hosts",
    "hosts.register": "POST /api/hosts",
    "hosts.probe": "POST /api/hosts/{host_id}/probe",
    "direct.runs.list": "GET /api/direct/runs",
    "direct.runs.submit": "POST /api/direct/submit",
    "direct.runs.inspect": "GET /api/direct/runs/{run_id}",
    "direct.runs.waveforms": "GET /api/direct/runs/{run_id}/waveforms",
    "direct.batches.list": "GET /api/direct/batches",
    "watch.events": "GET /api/direct/watch-events",
    "watch.policy": "GET /api/direct/watch-policy",
    "library.read": "POST /api/library/read",
    "library.execute": "POST /api/library/execute",
    "library.local_workspace": "GET/POST /api/library/local/workspace",
}


def _connect_page_html(target_origin: str, port: int, nonce: str) -> bytes:
    """Render the 1-click local Connector authorization popup for the official web app."""
    safe_origin = html_escape(target_origin, quote=True)
    js_origin = json.dumps(target_origin)
    js_nonce = json.dumps(nonce)
    js_base = json.dumps(f"http://127.0.0.1:{port}")
    body = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>授权 SpiceOwl 本机连接器</title>
<style>
body{{margin:0;padding:24px;font:14px/1.6 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f4f5f0;color:#172e35}}
.card{{max-width:460px;margin:16px auto;background:#fff;border:1px solid #d7dcd3;border-radius:10px;padding:22px;box-shadow:0 8px 24px rgba(23,46,53,.08)}}
h1{{margin:0 0 8px;font-size:19px}}p{{margin:0 0 12px;color:#4a5d62}}
code{{background:#eef2ee;padding:2px 6px;border-radius:4px;font-size:12px}}
ul{{margin:8px 0 16px;padding-left:18px;color:#2f474d}}li{{margin-bottom:4px}}
.actions{{display:flex;gap:10px;margin-top:16px}}
button{{border:0;border-radius:6px;padding:10px 16px;font:600 14px/1 inherit;cursor:pointer}}
.primary{{background:#1f6f54;color:#fff}}.secondary{{background:#eef2ee;color:#172e35}}
.err{{color:#b42318;font-size:13px;min-height:18px}}
</style>
</head>
<body>
<div class="card">
  <h1>🦉 授权网页连接本机 SpiceOwl Connector</h1>
  <p>以下网页请求连接您本机后台运行的服务（<code>127.0.0.1:{port}</code>）：</p>
  <p><strong>{safe_origin}</strong></p>
  <ul>
    <li>读取本机 <code>~/.ssh/config</code> 别名并校验远端 EDA 服务器</li>
    <li>按您的操作提交 SSH / LSF / Slurm 仿真与流式读取远端大波形</li>
    <li>连接本机已安装的 Codex / Gemini 等 ACP Agent 并接收夜间值守事件</li>
  </ul>
  <p style="font-size:12px">授权仅保存在当前浏览器标签页，关闭标签页或点击“断开连接”后立即失效。</p>
  <div id="err" class="err"></div>
  <div class="actions">
    <button id="approve" class="primary" type="button">确认授权并回到网页</button>
    <button id="cancel" class="secondary" type="button">取消</button>
  </div>
</div>
<script>
const targetOrigin = {js_origin};
const nonce = {js_nonce};
const baseUrl = {js_base};
document.getElementById('cancel').onclick = () => {{ window.close(); }};
document.getElementById('approve').onclick = async () => {{
  const btn = document.getElementById('approve');
  btn.disabled = true;
  document.getElementById('err').textContent = '';
  try {{
    const res = await fetch('/connect/approve', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{origin: targetOrigin, nonce}}),
    }});
    const data = await res.json();
    if (!res.ok) throw new Error(data.error?.message || '授权失败');
    if (window.opener) {{
      window.opener.postMessage({{type: 'spiceowl.connector.authorized', token: data.token, baseUrl, version: data.version, capabilities: data.capabilities || null}}, targetOrigin);
    }}
    window.close();
  }} catch (e) {{
    btn.disabled = false;
    document.getElementById('err').textContent = e.message || '授权失败';
  }}
}};
</script>
</body>
</html>"""
    return body.encode("utf-8")
