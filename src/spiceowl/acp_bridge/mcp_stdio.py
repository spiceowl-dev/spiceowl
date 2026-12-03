"""Zero-dependency pure-Python stdio MCP Server bridging ACP agents to SpiceOwl tools.

Launched as a child process by any ACP-compliant Agent (Gemini / Antigravity,
Claude Code ACP, OpenCode, Kimi CLI, Qwen Code, Goose, etc.) via `session/new`
`mcpServers`. Speaks standard MCP JSON-RPC 2.0 over stdin/stdout and forwards
`tools/list` and `tools/call` to the live SpiceOwl process over an authenticated,
ephemeral loopback-only HTTP gateway (`127.0.0.1:<port>`).
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

from spiceowl import __version__


SUPPORTED_MCP_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
_MAX_STDIN_BYTES = 2 * 1024 * 1024


def _gateway_request(method: str, path: str, body: dict | None = None, *, timeout: float = 600.0) -> dict:
    base_url = (os.environ.get("SPICEOWL_MCP_GATEWAY_URL") or "").strip().rstrip("/")
    secret = (os.environ.get("SPICEOWL_MCP_GATEWAY_TOKEN") or "").strip()
    if not base_url or not secret:
        raise RuntimeError("SpiceOwl MCP gateway environment is not configured.")
    headers = {
        "Accept": "application/json",
        "X-SpiceOwl-MCP-Token": secret,
    }
    payload = None
    if method != "GET":
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body if body is not None else {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base_url + path, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            err = json.loads(raw.decode("utf-8"))
            if isinstance(err, dict):
                return err
        except Exception:
            pass
        return {"ok": False, "error": {"code": f"http_{exc.code}", "message": f"Gateway HTTP {exc.code}"}}
    except (OSError, urllib.error.URLError) as exc:
        return {"ok": False, "error": {"code": "gateway_unreachable", "message": str(exc)}}


def _send(msg: dict) -> None:
    raw = (json.dumps(msg, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write(raw)
        buf.flush()
    else:
        sys.stdout.write(raw.decode("utf-8"))
        sys.stdout.flush()


def _reply_ok(rid, result: dict) -> None:
    _send({"jsonrpc": "2.0", "id": rid, "result": result})


def _reply_err(rid, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": rid, "error": {"code": int(code), "message": str(message)}})


def _handle_request(msg: dict) -> None:
    rid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if not isinstance(method, str):
        if rid is not None:
            _reply_err(rid, -32600, "Invalid JSON-RPC request")
        return

    # Notifications have no id -> never send a response
    if rid is None:
        return

    if method == "initialize":
        req_ver = params.get("protocolVersion")
        chosen = req_ver if isinstance(req_ver, str) and req_ver in SUPPORTED_MCP_PROTOCOL_VERSIONS else SUPPORTED_MCP_PROTOCOL_VERSIONS[0]
        _reply_ok(rid, {
            "protocolVersion": chosen,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "spiceowl", "version": __version__},
            "instructions": (
                "SpiceOwl + ChipDock EDA design, simulation, host resource, library import, waveform analysis, "
                "and overnight watch tools. Call `spiceowl_direct_read(operation='skills')` to discover built-in "
                "workflow skills, and use `chipdock_workbench` to keep the live ChipDock schematic, panels, "
                "waveforms, and DC annotations synchronized with every design step."
            ),
        })
        return

    if method == "ping":
        _reply_ok(rid, {})
        return

    if method == "tools/list":
        res = _gateway_request("GET", "/mcp/tools", timeout=15.0)
        tools = res.get("tools") if isinstance(res, dict) and isinstance(res.get("tools"), list) else []
        _reply_ok(rid, {"tools": tools})
        return

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments")
        if not isinstance(name, str) or not name.strip():
            _reply_err(rid, -32602, "Tool name is required.")
            return
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            _reply_err(rid, -32602, "Tool arguments must be a JSON object.")
            return
        res = _gateway_request("POST", "/mcp/call", {"name": name, "arguments": arguments}, timeout=600.0)
        if not isinstance(res, dict):
            res = {"ok": False, "error": {"code": "invalid_gateway_reply", "message": "Invalid gateway reply"}}
        is_error = not bool(res.get("ok"))
        payload = res.get("result") if not is_error else res.get("error", res)
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        _reply_ok(rid, {
            "content": [{"type": "text", "text": text}],
            "isError": is_error,
        })
        return

    if method in ("resources/list", "resources/templates/list"):
        _reply_ok(rid, {"resources": []} if method == "resources/list" else {"resourceTemplates": []})
        return

    if method == "prompts/list":
        _reply_ok(rid, {"prompts": []})
        return

    _reply_err(rid, -32601, f"Unsupported MCP method: {method}")


def main() -> int:
    stdin_buf = sys.stdin.buffer
    while True:
        raw = stdin_buf.readline(_MAX_STDIN_BYTES + 1)
        if not raw:
            break
        if len(raw) > _MAX_STDIN_BYTES:
            continue
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            continue
        try:
            msg = json.loads(text)
        except ValueError:
            continue
        if isinstance(msg, dict):
            _handle_request(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
