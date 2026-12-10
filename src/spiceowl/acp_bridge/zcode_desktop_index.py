"""Best-effort registration of SpiceOwl's ZCode sessions in the ZCode desktop task index.

The ZCode desktop sidebar never reads the session database: it lists rows of
``<data dir>/v2/tasks-index.sqlite`` (table ``tasks``), and a row only exists for a
session the desktop created itself or observed through its own agent service. A
session created by this Connector's ``app-server`` child is stored in
``<data dir>/cli/db/db.sqlite`` like any other, yet stays invisible, and adding the
session folder as a project imports nothing.

This module writes the missing row the way the desktop's own task mirror does, so
SpiceOwl conversations appear under the session folder once that folder is a ZCode
project. Shape verified against the desktop shipped with runtime 0.18.4:

- the sidebar query (``listTaskMetas``) keeps rows whose ``workspace_key`` equals
  the project root, whose ``cli_created_at`` is set, whose ``provider`` is ``glm``
  and which are not deleted;
- ``handoff_pending`` bit 8 marks a row the desktop adopted into a project.

The index is an undocumented, app-private database, so every write is defensive:
the schema is checked once, each operation is one short transaction behind a busy
timeout, a row the user deleted in the desktop is left alone, and no failure ever
reaches the ACP turn. ``SPICEOWL_ZCODE_DESKTOP_INDEX=0`` disables the module.
"""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading

DISABLE_ENV = "SPICEOWL_ZCODE_DESKTOP_INDEX"
# The sidebar lists glm rows only, so the provider is written as glm whatever model ran.
LISTED_PROVIDER = "glm"
LOCAL_HOST_ID = "local"
# handoff_pending bits 1, 2 and 4 belong to the desktop's own hand-off bookkeeping.
_ADOPTED_BY_APP = 8
# The desktop's reconciliation overwrites any other title with the runtime's.
_TITLE_SOURCE = "custom"
_MAX_TITLE_CHARS = 80
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}$")
_REQUIRED_TASK_COLUMNS = frozenset({
    "workspace_key", "workspace_path", "workspace_identity", "task_id", "title", "task_status",
    "provider", "mode", "model", "created_at", "updated_at", "title_overridden", "meta_json",
    "searchable_text", "host_id", "root_path", "project_id", "handoff_pending", "cli_title",
    "cli_title_source", "cli_created_at", "cli_updated_at", "cli_last_outcome", "cli_deleted",
})
# Task status the desktop derives from the same outcomes; an interrupted turn still counts as finished.
_OUTCOME_STATUS = {"completed": "completed", "interrupted": "completed", "error": "error"}
# An unset switch leaves registration on.
_FALSY = {"0", "off", "false", "no"}

_INSERT_TASK = """
INSERT INTO tasks (workspace_key, workspace_path, workspace_identity, task_id, title, task_status,
                   provider, mode, model, created_at, updated_at, title_overridden, meta_json,
                   searchable_text, host_id, root_path, project_id, handoff_pending, cli_title,
                   cli_title_source, cli_created_at, cli_updated_at, cli_last_outcome, cli_deleted)
VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
"""
# Only activity and outcome follow later turns: a title, pin or archive the user changed in the desktop stays.
_REFRESH_TASK = """
UPDATE tasks SET updated_at = MAX(updated_at, ?), cli_updated_at = MAX(COALESCE(cli_updated_at, 0), ?),
                 cli_last_outcome = COALESCE(?, cli_last_outcome), task_status = COALESCE(?, task_status),
                 meta_json = ?
WHERE workspace_key = ? AND task_id = ?
"""


def desktop_index_path() -> Path:
    """Return the runtime's task index: ``$ZCODE_DATA_BASE_DIR/.zcode``, or the home directory when unset."""
    base = os.environ.get("ZCODE_DATA_BASE_DIR", "").strip()
    root = Path(base).expanduser() if base else Path.home()
    return root / ".zcode" / "v2" / "tasks-index.sqlite"


def desktop_index_enabled() -> bool:
    return os.environ.get(DISABLE_ENV, "").strip().lower() not in _FALSY


class ZcodeDesktopIndex:
    """Keeps one ``tasks`` row per SpiceOwl ZCode session in the desktop's task index."""

    def __init__(self, path: Path | str, *, timeout: float = 1.0, warn=None) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self._warn_hook = warn
        self._lock = threading.Lock()
        self._schema_checked = False
        self._unavailable: str | None = None  # why the index is left untouched, once known
        self._hinted_folders: set[str] = set()

    @classmethod
    def from_env(cls) -> ZcodeDesktopIndex | None:
        """Return an index for the data directory the runtime child uses, or ``None`` when there is nothing to register into."""
        if not desktop_index_enabled():
            return None
        try:
            path = desktop_index_path()
        except (OSError, RuntimeError):
            return None
        return cls(path) if path.is_file() else None

    def register(self, session: dict, *, outcome: str | None = None) -> str | None:
        """Insert or refresh the row of ``session``.

        ``session`` carries ``id``, ``cwd``, ``title``, ``mode``, ``model``,
        ``created_ms`` and ``now_ms``; ``outcome`` is ``completed``, ``interrupted``
        or ``error`` once a turn ended. Returns ``inserted``, ``updated`` or
        ``skipped``, or ``None`` when nothing was written. Never raises: an ACP
        turn must not depend on the desktop's index.
        """
        try:
            with self._lock:
                return self._register(session, outcome)
        except Exception as exc:  # noqa: BLE001 - best effort by contract
            self._warn(f"left untouched ({type(exc).__name__}: {exc})")
            return None

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _warn(self, message: str) -> None:
        if self._warn_hook is not None:
            self._warn_hook(message)
        else:
            sys.stderr.write(f"[zcode-acp] desktop task index {self.path}: {message}\n")

    def _connect(self) -> sqlite3.Connection | None:
        if self._unavailable is not None or not self.path.is_file():
            return None
        # mode=rw never creates a database, so a missing or moved index stays missing.
        con = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=self.timeout, isolation_level=None)
        if self._schema_checked:
            return con
        try:
            missing = sorted(_REQUIRED_TASK_COLUMNS - {row[1] for row in con.execute("PRAGMA table_info(tasks)")})
        except sqlite3.Error as exc:
            missing = [f"unreadable schema ({exc})"]
        con.close()
        if missing:
            self._unavailable = f"unexpected tasks schema, missing column(s) {', '.join(missing)}"
            self._warn(f"left untouched ({self._unavailable})")
            return None
        self._schema_checked = True
        return self._connect()

    def _register(self, session: dict, outcome: str | None) -> str | None:
        session_id = str(session.get("id") or "")
        cwd = str(session.get("cwd") or "")
        outcome = outcome if outcome in _OUTCOME_STATUS else None
        if not _SAFE_ID_RE.fullmatch(session_id) or not os.path.isabs(cwd):
            return None
        con = self._connect()
        if con is None:
            return None
        in_transaction = False
        try:
            with closing(con):
                con.execute("BEGIN IMMEDIATE")
                in_transaction = True
                existing = con.execute(
                    "SELECT deleted, COALESCE(cli_deleted, 0), meta_json FROM tasks WHERE workspace_key = ? AND task_id = ?",
                    (cwd, session_id),
                ).fetchone()
                status = _OUTCOME_STATUS[outcome] if outcome else None
                now_ms = int(session["now_ms"])
                if existing is None:
                    result = self._insert(con, session, session_id, cwd, outcome, status, now_ms)
                elif existing[0] or existing[1]:
                    result = "skipped"  # deleted in the desktop: the user's choice stands
                else:
                    con.execute(_REFRESH_TASK, (now_ms, now_ms, outcome, status, self._refreshed_meta(existing[2], now_ms, status), cwd, session_id))
                    result = "updated"
                con.execute("COMMIT")
                in_transaction = False
                return result
        finally:
            if in_transaction:
                con.execute("ROLLBACK")

    def _insert(
        self, con: sqlite3.Connection, session: dict, session_id: str, cwd: str, outcome: str | None, status: str | None, now_ms: int,
    ) -> str:
        created_ms = int(session["created_ms"])
        title = str(session.get("title") or "").strip()[:_MAX_TITLE_CHARS]
        mode = str(session.get("mode") or "build")
        model = session.get("model") or None
        meta = {
            "taskId": session_id,
            "traceId": f"zcode-{session_id}",
            "title": title,
            "titleOverridden": True,
            "workspacePath": cwd,
            "createdAt": created_ms,
            "updatedAt": now_ms,
            "mode": mode,
            **({"model": str(model)} if model else {}),
            "provider": LISTED_PROVIDER,
            **({"status": status} if status else {}),
            "target": None,
        }
        project_id = self._local_project_id(con, cwd)
        con.execute(_INSERT_TASK, (
            cwd, cwd, session_id, title, status, LISTED_PROVIDER, mode, model, created_ms, now_ms,
            json.dumps(meta, ensure_ascii=False), title, LOCAL_HOST_ID, cwd, project_id,
            _ADOPTED_BY_APP if project_id else 0, title, _TITLE_SOURCE, created_ms, now_ms, outcome,
        ))
        if project_id is None and cwd not in self._hinted_folders:
            self._hinted_folders.add(cwd)
            self._warn(f"session folder {cwd} is not a ZCode project yet; add it in ZCode to see SpiceOwl conversations there")
        return "inserted"

    @staticmethod
    def _local_project_id(con: sqlite3.Connection, cwd: str) -> str | None:
        """Return the local project whose root is ``cwd``, comparing paths the way the local filesystem does."""
        try:
            rows = con.execute(
                "SELECT r.root_path, p.project_id FROM project_roots r JOIN projects p ON p.project_id = r.project_id "
                "WHERE p.deleted = 0 AND p.host_id = ?",
                (LOCAL_HOST_ID,),
            ).fetchall()
        except sqlite3.Error:
            return None  # no project tables in this index: the row stays reachable by workspace only
        wanted = os.path.normcase(os.path.normpath(cwd))
        return next(
            (project_id for root_path, project_id in rows if isinstance(root_path, str) and os.path.normcase(os.path.normpath(root_path)) == wanted),
            None,
        )

    @staticmethod
    def _refreshed_meta(meta_json: object, now_ms: int, status: str | None) -> str:
        """Return the stored ``meta_json`` with activity and outcome brought up to date; anything unparsable is kept as is."""
        if not isinstance(meta_json, str):
            return "{}"
        try:
            meta = json.loads(meta_json)
        except ValueError:
            return meta_json
        if not isinstance(meta, dict):
            return meta_json
        meta["updatedAt"] = now_ms
        if status:
            meta["status"] = status
        return json.dumps(meta, ensure_ascii=False)
