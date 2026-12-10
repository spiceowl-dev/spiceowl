"""Tests for registering SpiceOwl's ZCode sessions in the ZCode desktop task index.

The fake index copies the desktop's ``tasks-index.sqlite`` schema column for column
(runtime 0.18.4), so these tests pin the real shape instead of a stand-in. No test
may touch a developer's real index: every test points ``ZCODE_DATA_BASE_DIR`` at
its own temporary directory.
"""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from spiceowl.acp_bridge.zcode_desktop_index import (
    DISABLE_ENV,
    ZcodeDesktopIndex,
    desktop_index_path,
)

# Column-for-column copy of the desktop's tables; the untouched columns stay so the schema check cannot pass by accident.
FAKE_PROJECT_DDL = """
CREATE TABLE hosts ( host_id TEXT PRIMARY KEY, kind TEXT NOT NULL, target_json TEXT, membership_id TEXT, position INTEGER NOT NULL DEFAULT 0, last_connection_status TEXT, last_connection_error TEXT, last_opened_at INTEGER);
CREATE TABLE projects ( project_id TEXT PRIMARY KEY, host_id TEXT NOT NULL REFERENCES hosts(host_id) ON DELETE CASCADE, name TEXT NOT NULL, name_overridden INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL, pinned INTEGER NOT NULL DEFAULT 0, pinned_at INTEGER, deleted INTEGER NOT NULL DEFAULT 0, deleted_at INTEGER, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
CREATE TABLE project_roots ( project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE, root_path TEXT NOT NULL, position INTEGER NOT NULL, is_primary INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(project_id,root_path));
"""
FAKE_TASKS_DDL = """
CREATE TABLE tasks ( workspace_key TEXT NOT NULL, workspace_path TEXT NOT NULL, workspace_identity TEXT, task_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', task_status TEXT, provider TEXT, mode TEXT NOT NULL DEFAULT 'build', model TEXT, migration_source TEXT, forked_from_task_id TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, unread_at INTEGER, last_unread_at INTEGER NOT NULL DEFAULT 0, pinned INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0, title_overridden INTEGER NOT NULL DEFAULT 0, meta_json TEXT NOT NULL DEFAULT '{}', searchable_text TEXT NOT NULL DEFAULT '', cron_automation_id TEXT, off_peak_task_id TEXT, host_id TEXT, root_path TEXT, project_id TEXT, execution_directories TEXT, sort_order INTEGER, cli_title TEXT, handoff_pending INTEGER NOT NULL DEFAULT 0, cli_title_source TEXT, cli_created_at INTEGER, cli_updated_at INTEGER, cli_last_outcome TEXT, cli_deleted INTEGER, worktree_root TEXT, unarchived_at INTEGER, PRIMARY KEY (workspace_key, task_id) );
CREATE UNIQUE INDEX idx_tasks_host_task ON tasks(host_id,task_id);
CREATE INDEX idx_tasks_project ON tasks(project_id,archived,cli_updated_at DESC) WHERE deleted=0;
"""


def write_fake_desktop_index(path: Path, projects: dict[str, str] | None = None, *, tasks_ddl: str = FAKE_TASKS_DDL) -> Path:
    """Create an index at ``path`` with one local project per ``{root path: project id}``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, isolation_level=None)) as con:
        con.execute("PRAGMA journal_mode = WAL")  # the desktop keeps its index in WAL mode
        con.executescript(FAKE_PROJECT_DDL + tasks_ddl)
        for position, (root, project_id) in enumerate((projects or {}).items()):
            con.execute(
                "INSERT INTO projects (project_id, host_id, name, position, created_at, updated_at) VALUES (?, ?, ?, ?, 1, 1)",
                (project_id, "local", Path(root).name, position),
            )
            con.execute("INSERT INTO project_roots (project_id, root_path, position, is_primary) VALUES (?, ?, 0, 1)", (project_id, root))
    return path


def desktop_listed_task_ids(path: Path, workspace: str) -> list[str]:
    """Return what the desktop sidebar (``listTaskMetas``) lists for one workspace."""
    with closing(sqlite3.connect(path)) as con:
        rows = con.execute(
            "SELECT task_id FROM tasks WHERE workspace_key = ? AND cli_created_at IS NOT NULL"
            " AND deleted = 0 AND coalesce(cli_deleted, 0) = 0 AND provider = 'glm' ORDER BY cli_updated_at DESC",
            (workspace,),
        ).fetchall()
    return [row[0] for row in rows]


def task_row(path: Path, session_id: str) -> dict:
    with closing(sqlite3.connect(path)) as con:
        con.row_factory = sqlite3.Row
        row = con.execute("SELECT * FROM tasks WHERE task_id = ?", (session_id,)).fetchone()
    return dict(row) if row is not None else {}


class ZcodeDesktopIndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data_dir = self.root / "zcode-data"
        self.index = write_fake_desktop_index(self.data_dir / ".zcode" / "v2" / "tasks-index.sqlite", {str(self.root): "proj_work"})
        self.workspace = str(self.root)
        self.warnings: list[str] = []
        env = patch.dict(os.environ, {"ZCODE_DATA_BASE_DIR": str(self.data_dir), DISABLE_ENV: ""})
        env.start()
        self.addCleanup(env.stop)

    def desktop(self, path: Path | None = None, **kwargs) -> ZcodeDesktopIndex:
        return ZcodeDesktopIndex(path or self.index, warn=self.warnings.append, **kwargs)

    def session(self, session_id: str = "sess_abc123", **overrides) -> dict:
        return {"id": session_id, "cwd": self.workspace, "title": "仿真这个电路", "mode": "build", "model": "vendor/model", "created_ms": 1_000, "now_ms": 2_000, **overrides}

    def test_from_env_targets_the_runtime_data_dir_and_honours_the_switch(self):
        self.assertEqual(desktop_index_path(), self.index)
        self.assertEqual(ZcodeDesktopIndex.from_env().path, self.index)
        with patch.dict(os.environ):  # the switch is optional: an unset variable keeps registration on
            os.environ.pop(DISABLE_ENV, None)
            self.assertIsNotNone(ZcodeDesktopIndex.from_env())

        with patch.dict(os.environ, {DISABLE_ENV: "0"}):
            self.assertIsNone(ZcodeDesktopIndex.from_env())
        with patch.dict(os.environ, {"ZCODE_DATA_BASE_DIR": ""}):
            self.assertEqual(desktop_index_path(), Path.home() / ".zcode" / "v2" / "tasks-index.sqlite")

    def test_a_missing_index_stays_missing(self):
        empty = self.root / "empty-data"
        with patch.dict(os.environ, {"ZCODE_DATA_BASE_DIR": str(empty)}):
            self.assertIsNone(ZcodeDesktopIndex.from_env())
        missing = empty / ".zcode" / "v2" / "tasks-index.sqlite"
        self.assertIsNone(self.desktop(missing).register(self.session()))
        self.assertFalse(missing.exists())
        self.assertEqual(self.warnings, [])

    def test_register_inserts_a_row_the_desktop_sidebar_lists(self):
        self.assertEqual(self.desktop().register(self.session()), "inserted")

        self.assertEqual(desktop_listed_task_ids(self.index, self.workspace), ["sess_abc123"])
        row = task_row(self.index, "sess_abc123")
        self.assertEqual(row["workspace_key"], self.workspace)
        self.assertEqual(row["workspace_path"], self.workspace)
        self.assertEqual(row["host_id"], "local")
        self.assertEqual(row["root_path"], self.workspace)
        self.assertEqual(row["project_id"], "proj_work")
        self.assertEqual(row["handoff_pending"], 8)
        self.assertEqual(row["title"], "仿真这个电路")
        self.assertEqual(row["cli_title"], "仿真这个电路")
        self.assertEqual(row["cli_title_source"], "custom")
        self.assertEqual(row["title_overridden"], 1)
        self.assertEqual(row["provider"], "glm")
        self.assertEqual(row["model"], "vendor/model")
        self.assertEqual(row["mode"], "build")
        self.assertEqual((row["created_at"], row["updated_at"]), (1_000, 2_000))
        self.assertEqual((row["cli_created_at"], row["cli_updated_at"]), (1_000, 2_000))
        self.assertIsNone(row["task_status"])
        self.assertIsNone(row["cli_last_outcome"])
        self.assertEqual((row["deleted"], row["cli_deleted"], row["pinned"], row["archived"]), (0, 0, 0, 0))
        meta = json.loads(row["meta_json"])
        self.assertEqual(meta["taskId"], "sess_abc123")
        self.assertEqual(meta["workspacePath"], self.workspace)
        self.assertEqual((meta["mode"], meta["model"], meta["provider"]), ("build", "vendor/model", "glm"))
        self.assertNotIn("status", meta)
        self.assertEqual(self.warnings, [])

    def test_later_turns_refresh_activity_and_outcome_only(self):
        for outcome, expected in (("completed", ("completed", "completed")), ("interrupted", ("interrupted", "completed")), ("error", ("error", "error"))):
            with self.subTest(outcome=outcome):
                session_id = f"sess_{outcome}"
                self.assertEqual(self.desktop().register(self.session(session_id)), "inserted")
                self.assertEqual(self.desktop().register(self.session(session_id, now_ms=5_000), outcome=outcome), "updated")
                row = task_row(self.index, session_id)
                self.assertEqual((row["updated_at"], row["cli_updated_at"]), (5_000, 5_000))
                self.assertEqual((row["cli_last_outcome"], row["task_status"]), expected)
                meta = json.loads(row["meta_json"])
                self.assertEqual((meta["updatedAt"], meta["status"]), (5_000, expected[1]))
                self.assertEqual((row["title"], row["model"], row["mode"]), ("仿真这个电路", "vendor/model", "build"))
        self.assertEqual(self.desktop().register(self.session("sess_abc123")), "inserted")
        self.assertEqual(self.desktop().register(self.session("sess_abc123", now_ms=500), outcome="completed"), "updated")  # a clock that jumps back never rewinds activity
        self.assertEqual(task_row(self.index, "sess_abc123")["cli_updated_at"], 2_000)

    def test_refresh_keeps_what_the_user_changed_in_the_desktop(self):
        desktop = self.desktop()
        desktop.register(self.session())
        with closing(sqlite3.connect(self.index, isolation_level=None)) as con:
            con.execute(
                "UPDATE tasks SET title = ?, cli_title = ?, pinned = 1, archived = 1, mode = ?, model = ? WHERE task_id = ?",
                ("用户改名", "用户改名", "plan", "vendor/other", "sess_abc123"),
            )

        self.assertEqual(desktop.register(self.session(now_ms=9_000), outcome="completed"), "updated")
        row = task_row(self.index, "sess_abc123")
        self.assertEqual((row["title"], row["cli_title"]), ("用户改名", "用户改名"))
        self.assertEqual((row["pinned"], row["archived"]), (1, 1))
        self.assertEqual((row["mode"], row["model"]), ("plan", "vendor/other"))
        self.assertEqual((row["cli_updated_at"], row["task_status"]), (9_000, "completed"))

    def test_a_task_deleted_in_the_desktop_stays_deleted(self):
        desktop = self.desktop()
        desktop.register(self.session())
        with closing(sqlite3.connect(self.index, isolation_level=None)) as con:
            con.execute("UPDATE tasks SET deleted = 1, cli_deleted = 1 WHERE task_id = ?", ("sess_abc123",))

        self.assertEqual(desktop.register(self.session(now_ms=9_000), outcome="completed"), "skipped")
        row = task_row(self.index, "sess_abc123")
        self.assertEqual((row["deleted"], row["cli_deleted"], row["cli_updated_at"]), (1, 1, 2_000))
        self.assertEqual(desktop_listed_task_ids(self.index, self.workspace), [])
        self.assertEqual(self.warnings, [])

    def test_without_a_matching_project_the_row_is_still_filed_under_its_folder(self):
        other = self.root / "elsewhere"
        index = write_fake_desktop_index(self.root / "no-project" / "tasks-index.sqlite", {str(other): "proj_other"})

        desktop = self.desktop(index)
        self.assertEqual(desktop.register(self.session()), "inserted")
        self.assertEqual(desktop.register(self.session("sess_second", now_ms=3_000)), "inserted")
        row = task_row(index, "sess_abc123")
        self.assertIsNone(row["project_id"])
        self.assertEqual(row["handoff_pending"], 0)
        self.assertEqual(desktop_listed_task_ids(index, self.workspace), ["sess_second", "sess_abc123"])
        self.assertEqual(len(self.warnings), 1)  # one hint per folder, not per turn
        self.assertIn("not a ZCode project", self.warnings[0])
        self.assertIn(self.workspace, self.warnings[0])

    def test_an_index_without_project_tables_still_takes_the_row(self):
        index = write_fake_desktop_index(self.root / "bare" / "tasks-index.sqlite")
        with closing(sqlite3.connect(index, isolation_level=None)) as con:
            con.execute("DROP TABLE project_roots")
            con.execute("DROP TABLE projects")

        self.assertEqual(self.desktop(index).register(self.session()), "inserted")
        self.assertEqual(desktop_listed_task_ids(index, self.workspace), ["sess_abc123"])

    def test_project_root_matching_ignores_path_spelling(self):
        spellings = [self.workspace + os.sep]
        if os.name == "nt":
            spellings.append(self.workspace.upper())
        for position, root in enumerate(spellings):
            with self.subTest(root=root):
                index = write_fake_desktop_index(self.root / f"spelled{position}" / "tasks-index.sqlite", {root: "proj_work"})
                self.assertEqual(self.desktop(index).register(self.session()), "inserted")
                # The project is matched leniently; the row keeps the spelling the runtime was given.
                row = task_row(index, "sess_abc123")
                self.assertEqual((row["project_id"], row["handoff_pending"], row["workspace_key"]), ("proj_work", 8, self.workspace))

    def test_a_different_schema_is_reported_once_and_left_alone(self):
        index = write_fake_desktop_index(self.root / "old" / "tasks-index.sqlite", tasks_ddl="CREATE TABLE tasks ( workspace_key TEXT NOT NULL, task_id TEXT NOT NULL, PRIMARY KEY (workspace_key, task_id) );")
        desktop = self.desktop(index)

        self.assertIsNone(desktop.register(self.session()))
        self.assertIsNone(desktop.register(self.session()))
        self.assertEqual(task_row(index, "sess_abc123"), {})
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("unexpected tasks schema", self.warnings[0])
        self.assertIn("cli_created_at", self.warnings[0])

    def test_a_locked_index_is_reported_not_raised(self):
        with closing(sqlite3.connect(self.index, isolation_level=None)) as holder:
            holder.execute("BEGIN EXCLUSIVE")
            started = time.monotonic()
            self.assertIsNone(self.desktop(timeout=0.2).register(self.session()))
            self.assertLess(time.monotonic() - started, 5.0)
            holder.execute("ROLLBACK")
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("locked", self.warnings[0])
        self.assertEqual(task_row(self.index, "sess_abc123"), {})
        self.assertEqual(self.desktop(timeout=0.2).register(self.session()), "inserted")  # the next turn is unaffected

    def test_unsafe_ids_and_relative_folders_are_ignored(self):
        desktop = self.desktop()
        self.assertIsNone(desktop.register(self.session("../escape")))
        self.assertIsNone(desktop.register(self.session(cwd="relative/folder")))
        self.assertEqual(task_row(self.index, "../escape"), {})
        self.assertEqual(self.warnings, [])

    def test_a_task_already_filed_under_another_folder_is_not_duplicated(self):
        desktop = self.desktop()
        desktop.register(self.session())
        other = self.root / "second-folder"
        other.mkdir()

        self.assertIsNone(desktop.register(self.session(cwd=str(other))))
        with closing(sqlite3.connect(self.index)) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM tasks WHERE task_id = ?", ("sess_abc123",)).fetchone()[0], 1)
        self.assertEqual(task_row(self.index, "sess_abc123")["workspace_key"], self.workspace)
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("left untouched", self.warnings[0])


if __name__ == "__main__":
    unittest.main()
