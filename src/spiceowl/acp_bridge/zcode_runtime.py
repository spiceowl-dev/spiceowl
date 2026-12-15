"""Locate and launch the native ZCode agent runtime.

ZCode installs no ``zcode`` command on PATH by default: the desktop app bundles its
agent runtime under ``resources/glm`` as either a native ``zcode-agent`` binary or a
Node bundle (``zcode.cjs``) that must be run with Electron's Node. The runtime's
``app-server --stdio`` mode also refuses to start unless it can find the built-in
provider catalog, which the desktop app normally passes through the environment.

Discovery is pure filesystem plus a Windows registry read so read-only status and
health endpoints stay instant and side-effect free, like ``presets.py``.
``ZcodeRuntimeProcess`` then owns the single ``app-server --stdio`` child and speaks
the ZCode Protocol: newline-delimited JSON requests ``{id, method, params}``,
responses ``{id, result | error}`` and notifications ``{method, params}``, with no
``jsonrpc`` field. The protocol is undocumented and has changed between ZCode
releases (0.16 removed ``session/steer`` and ``session/rewind``); only the surface
verified against CLI 0.18.0 is used.
"""

from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading

from spiceowl._platform import IS_WINDOWS, popen_isolation_kwargs, terminate_process_tree, windows_batch_argv
from spiceowl.acp_bridge.presets import find_cli_executable

APP_SERVER_ARGS: tuple[str, ...] = ("app-server", "--stdio")
STARTUP_TIMEOUT_SECONDS = 20.0
DEFAULT_BASE_URL = "https://zcode.z.ai"
_STDERR_TAIL_LINES = 20
# Runtime configuration an operator may set for the Connector. Every other
# ``ZCODE_*`` / ``ZAI_*`` variable belongs to a parent ZCode process (endpoint
# pipe and token, session identity, broker sockets) and is never forwarded.
_PASSTHROUGH_ENV: frozenset[str] = frozenset({
    "ZCODE_BASE_URL",
    "ZCODE_BUILTIN_PROVIDER_CONFIG_FILE",
    "ZCODE_DATA_BASE_DIR",
    "ZCODE_PERSONAL_PROVIDER_CONFIG_FILE",
})


class ZcodeRuntimeError(RuntimeError):
    """The ZCode runtime is missing, stopped, or answered with an error."""


class ZcodeRuntime:
    """How to start ``zcode app-server --stdio`` on this machine."""

    def __init__(self, argv: list[str], *, kind: str, catalog: Path | None = None) -> None:
        self.argv: list[str] = argv  # prefix; APP_SERVER_ARGS are appended at launch
        self.kind: str = kind  # "cli" | "native" | "electron" | "node"
        self.catalog: Path | None = catalog

    @property
    def command_preview(self) -> str:
        names = [Path(self.argv[0]).name]
        names += [Path(part).name for part in self.argv[1:] if part.lower().endswith(".cjs")]
        return " ".join([*names, APP_SERVER_ARGS[0]])

    def build_env(self, base_env: dict[str, str] | None = None) -> dict[str, str]:
        """Return the child environment: runtime configuration only, never a parent's session secrets."""
        source = os.environ if base_env is None else base_env
        env = {k: v for k, v in source.items() if not k.startswith(("ZCODE_", "ZAI_")) or k in _PASSTHROUGH_ENV}
        if self.catalog is not None:
            env.setdefault("ZCODE_BUILTIN_PROVIDER_CONFIG_FILE", str(self.catalog))
        env.setdefault("ZCODE_BASE_URL", DEFAULT_BASE_URL)
        if self.kind == "electron":
            env["ELECTRON_RUN_AS_NODE"] = "1"
        return env


def _catalog_near(runtime_file: Path) -> Path | None:
    """Find the provider catalog shipped with a runtime bundle (``<resources>/config/provider``)."""
    for resources in (runtime_file.parent.parent, runtime_file.parent):
        candidate = resources / "config" / "provider" / "zcode-builtin.json"
        if candidate.is_file():
            return candidate
    return None


def _runtime_from_bundle(glm_dir: Path, resources: Path, electron_binaries: list[Path]) -> ZcodeRuntime | None:
    catalog = resources / "config" / "provider" / "zcode-builtin.json"
    catalog = catalog if catalog.is_file() else None
    native = glm_dir / ("zcode-agent.exe" if IS_WINDOWS else "zcode-agent")
    if native.is_file():
        return ZcodeRuntime([str(native)], kind="native", catalog=catalog)
    bundle = glm_dir / "zcode.cjs"
    if not bundle.is_file():
        return None
    for electron in electron_binaries:
        if electron.is_file():
            return ZcodeRuntime([str(electron), str(bundle)], kind="electron", catalog=catalog)
    node = shutil.which("node")
    if node:
        return ZcodeRuntime([node, str(bundle)], kind="node", catalog=catalog)
    return None


def runtime_from_install_dir(install_dir: str | Path) -> ZcodeRuntime | None:
    """Describe the runtime bundled inside a ZCode desktop installation."""
    install = Path(install_dir).expanduser()
    mac_contents = install / "Contents"
    if mac_contents.is_dir():
        resources = mac_contents / "Resources"
        return _runtime_from_bundle(
            resources / "glm",
            resources,
            [mac_contents / "MacOS" / name for name in ("ZCode", "zcode")],
        )
    resources = install / "resources"
    return _runtime_from_bundle(
        resources / "glm",
        resources,
        [install / name for name in ("ZCode.exe", "zcode.exe", "ZCode", "zcode", "AppRun")],
    )


def _windows_registry_install_dirs() -> list[str]:
    if not IS_WINDOWS:
        return []
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return []
    found: list[str] = []
    subkeys = (
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
        r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
    )
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for subkey in subkeys:
            try:
                with winreg.OpenKey(root, subkey) as uninstall:
                    for index in range(winreg.QueryInfoKey(uninstall)[0]):
                        try:
                            with winreg.OpenKey(uninstall, winreg.EnumKey(uninstall, index)) as app:
                                if not str(winreg.QueryValueEx(app, "DisplayName")[0]).strip().lower().startswith("zcode"):
                                    continue
                                location = str(winreg.QueryValueEx(app, "InstallLocation")[0]).strip()
                        except OSError:
                            continue
                        if location and location not in found:
                            found.append(location)
            except OSError:
                continue
    return found


def _default_install_dirs() -> list[Path]:
    home = Path.home()
    if sys.platform == "darwin":
        return [Path("/Applications/ZCode.app"), home / "Applications" / "ZCode.app"]
    if IS_WINDOWS:
        dirs = [home / "AppData" / "Local" / "Programs" / "ZCode"]
        if os.environ.get("ProgramFiles"):
            dirs.append(Path(os.environ["ProgramFiles"]) / "ZCode")
        return dirs
    return [Path("/opt/ZCode"), Path("/opt/zcode"), Path("/usr/lib/zcode"), home / ".local" / "share" / "zcode"]


def _cli_runtime(executable: str) -> ZcodeRuntime | None:
    exe = executable if os.path.sep in executable else find_cli_executable(executable)
    if not exe or not Path(exe).is_file():
        return None
    real = Path(exe).resolve()
    return ZcodeRuntime([exe], kind="cli", catalog=_catalog_near(real) if real.suffix.lower() == ".cjs" else None)


def find_zcode_runtime() -> ZcodeRuntime | None:
    """Return the first usable ZCode runtime, or ``None`` when ZCode is not installed."""
    override = (os.environ.get("SPICEOWL_ZCODE_EXECUTABLE") or "").strip()
    if override:
        return _cli_runtime(override)

    install_override = (os.environ.get("SPICEOWL_ZCODE_INSTALL_DIR") or "").strip()
    if install_override:
        return runtime_from_install_dir(install_override)

    cli = _cli_runtime("zcode")
    if cli is not None:
        return cli

    for location in [*_windows_registry_install_dirs(), *_default_install_dirs()]:
        runtime = runtime_from_install_dir(location)
        if runtime is not None:
            return runtime
    return None


def rpc_error(method: str, error) -> ZcodeRuntimeError:
    """Turn a ZCode Protocol error object into a readable ``ZcodeRuntimeError``."""
    err = error if isinstance(error, dict) else {}
    message = str(err.get("message") or "ZCode 运行时拒绝了请求。")
    data = err.get("data")
    detail = ""
    if isinstance(data, dict):
        detail = str(data.get("message") or data.get("code") or "").strip()
    elif isinstance(data, str):
        detail = data.strip()
    if detail and detail not in message:
        message = f"{message}（{detail[:400]}）"
    if str(err.get("code")) in ("-32601", "-32602"):
        message = f"{method} 未被 ZCode 运行时接受：{message}"
    return ZcodeRuntimeError(message)


class ZcodeRuntimeProcess:
    """One owned ``zcode app-server --stdio`` child speaking the ZCode Protocol."""

    def __init__(self, spec: ZcodeRuntime, on_notification, on_request) -> None:
        self.spec = spec
        self.on_notification = on_notification  # (method, params), called on the reader thread
        self.on_request = on_request            # (message), called on a dedicated thread
        self.process: subprocess.Popen | None = None
        self.lock = threading.RLock()
        self.closed = True
        self.failure = ""
        self.pending: dict[int, queue.Queue] = {}
        self.sequence = 0
        self._stderr_tail: deque[str] = deque(maxlen=_STDERR_TAIL_LINES)
        self._ready = threading.Event()

    def stderr_tail(self) -> str:
        with self.lock:
            return " | ".join(self._stderr_tail)

    def start(self, cwd: str) -> None:
        with self.lock:
            if self.process is not None:
                raise ZcodeRuntimeError("ZCode 运行时已经启动。")
            try:
                self.process = subprocess.Popen(
                    windows_batch_argv([*self.spec.argv, *APP_SERVER_ARGS]),
                    cwd=cwd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=self.spec.build_env(),
                    **popen_isolation_kwargs(),
                )
            except (OSError, ValueError) as exc:
                raise ZcodeRuntimeError(f"无法启动 ZCode 运行时：{exc}") from None
            self.closed = False
            threading.Thread(target=self._read_stdout, name="zcode-acp-out", daemon=True).start()
            threading.Thread(target=self._read_stderr, name="zcode-acp-err", daemon=True).start()
        # The runtime announces itself with `startup/*` notifications; a runtime that
        # cannot find its provider catalog exits before printing anything.
        self._ready.wait(STARTUP_TIMEOUT_SECONDS)
        if self.failure:
            self.close()
            raise ZcodeRuntimeError(self.failure)
        if not self._ready.is_set():
            self.close()
            raise ZcodeRuntimeError(f"ZCode 运行时在 {STARTUP_TIMEOUT_SECONDS:g} 秒内未完成启动。")

    def _write(self, obj: dict) -> None:
        line = (json.dumps(obj) + "\n").encode("utf-8")
        with self.lock:
            if self.closed or self.process is None or self.process.stdin is None:
                raise ZcodeRuntimeError(self.failure or "ZCode 运行时连接已断开。")
            try:
                self.process.stdin.write(line)
                self.process.stdin.flush()
            except OSError:
                raise ZcodeRuntimeError(self.failure or "ZCode 运行时连接已断开。") from None

    def call(self, method: str, params: dict | None = None, *, timeout: float = 30.0) -> dict:
        """Send a request and wait for its response; server requests are answered meanwhile."""
        with self.lock:
            if self.closed:
                raise ZcodeRuntimeError(self.failure or "ZCode 运行时连接已断开。")
            self.sequence += 1
            rid = self.sequence
            box: queue.Queue = queue.Queue(maxsize=1)
            self.pending[rid] = box
        try:
            self._write({"id": rid, "method": method, "params": params if params is not None else {}})
            try:
                msg = box.get(timeout=timeout)
            except queue.Empty:
                raise ZcodeRuntimeError(f"ZCode 运行时未在 {timeout:g} 秒内回应 {method}。") from None
        finally:
            with self.lock:
                self.pending.pop(rid, None)
        if "error" in msg:
            raise rpc_error(method, msg["error"])
        result = msg.get("result")
        return result if isinstance(result, dict) else {}

    def reply(self, rid, result: dict) -> None:
        self._try_write({"id": rid, "result": result})

    def reply_error(self, rid, message: str) -> None:
        self._try_write({"id": rid, "error": {"code": -32001, "message": message}})

    def _try_write(self, obj: dict) -> None:
        try:
            self._write(obj)
        except ZcodeRuntimeError:
            pass

    def _read_stderr(self) -> None:
        proc = self.process
        if proc is None or proc.stderr is None:
            return
        try:
            for raw in proc.stderr:
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    with self.lock:
                        self._stderr_tail.append(line[:400])
        except OSError:
            pass

    def _read_stdout(self) -> None:
        reason = "stream_closed"
        proc = self.process
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                self._ready.set()
                if "method" in msg and "id" in msg:
                    # A permission prompt must not block the reader that delivers its answer.
                    threading.Thread(target=self._serve_request, args=(msg,), name="zcode-acp-req", daemon=True).start()
                elif "id" in msg:
                    with self.lock:
                        box = self.pending.pop(msg["id"], None)
                    if box is not None:
                        try:
                            box.put_nowait(msg)
                        except queue.Full:
                            pass
                elif "method" in msg:
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    self.on_notification(str(msg.get("method")), params)
        except Exception:
            reason = "reader_failed"
        finally:
            tail = self.stderr_tail()
            self._fail(f"ZCode 运行时已断开（{reason}）。{(' ' + tail[-400:]) if tail else ''}".strip())

    def _serve_request(self, msg: dict) -> None:
        try:
            self.on_request(msg)
        except Exception as exc:  # noqa: BLE001 - never leave a runtime request unanswered
            self.reply_error(msg["id"], str(exc)[:400])

    def _fail(self, message: str) -> None:
        with self.lock:
            self.failure = message
            self.closed = True
            waiters = list(self.pending.values())
            self.pending.clear()
        for box in waiters:
            try:
                box.put_nowait({"error": {"code": "transport_closed", "message": message}})
            except queue.Full:
                pass
        self._ready.set()
        self.on_notification("transport/disconnected", {"reason": "runtime_exited", "message": message})

    def close(self) -> None:
        proc = self.process
        self.process = None
        with self.lock:
            self.closed = True
        if proc is None:
            return
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            terminate_process_tree(proc, force=True, grace_timeout=1.5)
