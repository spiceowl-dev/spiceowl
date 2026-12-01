"""Cross-platform bounded JSON-RPC 2.0 stdio transport for ACP agents."""

from __future__ import annotations

import json
import os
import queue
import select
import subprocess
import threading
import time

from spiceowl._platform import IS_WINDOWS, popen_isolation_kwargs, terminate_process_tree
from spiceowl.codex_bridge.transport import BridgeError


MAX_LINE = 4 * 1024 * 1024
MAX_STDERR_BYTES = 8192


def encode_jsonrpc(value: dict) -> str:
    try:
        raw = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        if len(raw.encode("utf-8")) > MAX_LINE:
            raise ValueError("size")
        return raw
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise BridgeError("ACP protocol data exceeds JSON bounds.", "acp_protocol") from None


class AcpStdioTransport:
    """Line-delimited JSON-RPC 2.0 over stdio for any ACP-compliant Agent process.

    Differences from Codex ``StdioTransport``:
    - Always includes ``"jsonrpc": "2.0"`` per ACP strict JSON-RPC 2.0 spec.
    - Supports per-call timeouts (including ``timeout=None`` for long-running
      streaming ``session/prompt`` turns).
    - Captures a bounded stderr ring buffer for actionable startup/auth errors.
    - Tolerates non-JSON diagnostic stdout lines before handshake cleanly.
    """

    def __init__(
        self,
        argv: list[str],
        cwd: str,
        callback,
        *,
        env: dict[str, str] | None = None,
        default_timeout: float = 20.0,
    ) -> None:
        self.argv = list(argv)
        self.cwd = str(cwd)
        self.callback = callback
        self.env = dict(env) if env is not None else None
        self.default_timeout = float(default_timeout)
        self.process: subprocess.Popen | None = None
        self.lock = threading.RLock()
        self.closed = True
        self.pending: dict[int | str, queue.Queue] = {}
        self.sequence = 0
        self.reader: threading.Thread | None = None
        self.err_reader: threading.Thread | None = None
        self._stderr_chunks: list[bytes] = []
        self._stderr_len = 0

    def stderr_tail(self) -> str:
        with self.lock:
            return b"".join(self._stderr_chunks).decode("utf-8", errors="replace").strip()

    def start(self) -> None:
        with self.lock:
            if self.process is not None:
                raise BridgeError("ACP transport was already started.", "acp_transport_used")
            kwargs = popen_isolation_kwargs()
            if IS_WINDOWS:
                no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if no_window:
                    kwargs["creationflags"] = int(kwargs.get("creationflags", 0)) | int(no_window)
            try:
                self.process = subprocess.Popen(
                    self.argv,
                    cwd=self.cwd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=self.env,
                    **kwargs,
                )
                if not IS_WINDOWS and self.process.stdin is not None:
                    os.set_blocking(self.process.stdin.fileno(), False)
            except (OSError, ValueError) as exc:
                raise BridgeError(f"无法启动 ACP Agent 进程：{exc}", "acp_start_failed") from None
            self.closed = False
            self.reader = threading.Thread(target=self._read_stdout, name="spiceowl-acp-rpc", daemon=True)
            self.err_reader = threading.Thread(target=self._read_stderr, name="spiceowl-acp-err", daemon=True)
            self.reader.start()
            self.err_reader.start()

    def _read_stderr(self) -> None:
        proc = self.process
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                chunk = proc.stderr.read(2048)
                if not chunk:
                    break
                with self.lock:
                    self._stderr_chunks.append(chunk)
                    self._stderr_len += len(chunk)
                    while self._stderr_len > MAX_STDERR_BYTES and self._stderr_chunks:
                        dropped = self._stderr_chunks.pop(0)
                        self._stderr_len -= len(dropped)
        except OSError:
            pass

    def _send_windows(self, raw: bytes, timeout: float) -> None:
        done = threading.Event()
        err: list[Exception] = []

        def _write() -> None:
            try:
                assert self.process is not None and self.process.stdin is not None
                pending = memoryview(raw)
                while pending:
                    written = os.write(self.process.stdin.fileno(), pending)
                    if written <= 0:
                        raise OSError("short write")
                    pending = pending[written:]
            except (OSError, ValueError) as exc:
                err.append(exc)
            finally:
                done.set()

        w = threading.Thread(target=_write, name="spiceowl-acp-write", daemon=True)
        w.start()
        if not done.wait(timeout):
            raise BridgeError("ACP input write timed out.", "acp_timeout")
        if err:
            raise err[0]

    def send(self, message: dict) -> None:
        payload = {"jsonrpc": "2.0", **message}
        raw = (encode_jsonrpc(payload) + "\n").encode("utf-8")
        with self.lock:
            if self.closed or self.process is None or self.process.stdin is None:
                raise BridgeError("ACP Agent 连接已断开。", "acp_disconnected")
            try:
                if IS_WINDOWS:
                    self._send_windows(raw, self.default_timeout)
                else:
                    pending = memoryview(raw)
                    deadline = time.monotonic() + self.default_timeout
                    while pending:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not select.select([], [self.process.stdin], [], remaining)[1]:
                            raise BridgeError("ACP input write timed out.", "acp_timeout")
                        try:
                            written = os.write(self.process.stdin.fileno(), pending)
                        except BlockingIOError:
                            continue
                        if written <= 0:
                            raise OSError("short write")
                        pending = pending[written:]
            except BridgeError:
                raise
            except (OSError, ValueError):
                raise BridgeError("ACP 通道写入失败。", "acp_disconnected") from None

    def notify(self, method: str, params: dict | None = None) -> None:
        self.send({"method": method, "params": params if params is not None else {}})

    def reply_result(self, rid, result: dict) -> None:
        self.send({"id": rid, "result": result})

    def reply_error(self, rid, code: int, message: str) -> None:
        self.send({"id": rid, "error": {"code": int(code), "message": str(message)}})

    def call(self, method: str, params: dict | None = None, *, timeout: float | None = -1.0) -> dict:
        eff_timeout = self.default_timeout if timeout == -1.0 else timeout
        with self.lock:
            self.sequence += 1
            rid = self.sequence
            reply_queue: queue.Queue = queue.Queue(maxsize=1)
            self.pending[rid] = reply_queue
        try:
            self.send({"id": rid, "method": method, "params": params if params is not None else {}})
            try:
                reply = reply_queue.get(timeout=eff_timeout)
            except queue.Empty:
                raise BridgeError(f"ACP 请求 {method} 超时。", "acp_timeout") from None
            if "error" in reply:
                err_obj = reply["error"]
                if isinstance(err_obj, dict):
                    if err_obj.get("code") == "transport_closed":
                        tail = self.stderr_tail()
                        hint = f"（{tail[-240:]}）" if tail else ""
                        raise BridgeError(f"ACP Agent 在响应 {method} 前意外断开{hint}。", "acp_disconnected")
                    err_msg = str(err_obj.get("message") or "ACP request rejected.")
                    err_data = err_obj.get("data")
                    if isinstance(err_data, str) and err_data and err_data not in err_msg:
                        err_msg = f"{err_msg}: {err_data}"
                    elif isinstance(err_data, dict) and err_data.get("details"):
                        err_msg = f"{err_msg}: {err_data['details']}"
                    raise BridgeError(err_msg[:400], "acp_rpc_error")
                raise BridgeError("ACP Agent returned an invalid error response.", "acp_protocol")
            result = reply.get("result")
            if result is None:
                return {}
            if not isinstance(result, dict):
                return {"value": result}
            return result
        finally:
            with self.lock:
                self.pending.pop(rid, None)

    def _read_stdout(self) -> None:
        reason = "stream_closed"
        proc = self.process
        try:
            assert proc is not None and proc.stdout is not None
            while True:
                line = proc.stdout.readline(MAX_LINE + 1)
                if not line:
                    break
                if len(line) > MAX_LINE:
                    reason = "protocol_limit"
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                if not text.startswith("{"):
                    # Ignore stray non-JSON startup logs printed to stdout by some CLIs
                    continue
                try:
                    msg = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "method" not in msg and "id" in msg:
                    rid = msg["id"]
                    with self.lock:
                        target = self.pending.get(rid)
                    if target is not None:
                        try:
                            target.put_nowait(msg)
                        except queue.Full:
                            pass
                else:
                    try:
                        self.callback(msg)
                    except Exception:
                        pass
        except Exception:
            reason = "reader_failed"
        finally:
            with self.lock:
                self.closed = True
                for target in self.pending.values():
                    try:
                        target.put_nowait({"error": {"code": "transport_closed"}})
                    except queue.Full:
                        pass
            try:
                self.callback({"method": "transport/disconnected", "params": {"reason": reason}})
            except Exception:
                pass

    def close(self) -> None:
        with self.lock:
            self.closed = True
            proc = self.process
        if proc is not None:
            if proc.poll() is None:
                try:
                    terminate_process_tree(proc, force=True, grace_timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except OSError:
                        pass
            if self.reader is not None and self.reader is not threading.current_thread():
                self.reader.join(timeout=2.0)
            if self.err_reader is not None and self.err_reader is not threading.current_thread():
                self.err_reader.join(timeout=1.0)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass
