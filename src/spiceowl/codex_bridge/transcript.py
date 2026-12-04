"""Durable per-thread conversation transcript archive for Codex and ACP bridges.

Unlike the rolling bridge event journal (which is capped at MAX_EVENTS and shares
budget with streaming deltas and UI workspace patches), this archive persists
clean, redacted user/assistant/tool transcript items per thread so long analog
design sessions remain fully browsable with paginated on-demand loading.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import threading

from .._platform import atomic_replace, fsync_dir

MAX_TRANSCRIPT_ITEMS = 4000
MAX_TRANSCRIPT_FILES = 120
MAX_MESSAGE_TEXT_CHARS = 24000
MAX_TOOL_TEXT_CHARS = 6000
MAX_TITLE_CHARS = 80
SCHEMA_VERSION = "spiceowl.thread-transcript.v1"

_SECRET_KEYS = {
    "authorization",
    "credentials",
    "password",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "id_token",
    "token",
    "secret",
}
_SAFE_THREAD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}$")
_CTX_BLOCK_RE = re.compile(
    r"\[(?:AInalog|ChipDock)\s*工作台上下文\][\s\S]*?\[/(?:AInalog|ChipDock)\s*工作台上下文\]\s*"
    r"|\[(?:AInalog|ChipDock)\s*工作台上下文\][^\n]*(?:\n|$)\s*"
    r"|\[SPICEOWL_CTX\][\s\S]*?\[/SPICEOWL_CTX\]\s*"
    r"|\[SpiceOwl System Guidance\][\s\S]*?\[/SpiceOwl System Guidance\]\s*"
    r"|\[续接历史对话[^\n]*\](?:\n- [^\n]*)*\s*",
    re.MULTILINE,
)
_GENERIC_TOOL_NAMES = {"", "工具调用", "dynamicToolCall"}


def _redact_text(text: str) -> str:
    val = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [redacted]", text)
    val = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}", "[redacted]", val)
    return val


def _redact_obj(value):
    if isinstance(value, dict):
        return {
            str(k): "[redacted]" if str(k).lower() in _SECRET_KEYS else _redact_obj(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_obj(v) for v in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


def _parse_ts_ms(raw_ts) -> int:
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        return int(raw_ts * 1000) if raw_ts < 1e12 else int(raw_ts)
    if isinstance(raw_ts, str) and raw_ts.strip():
        try:
            iso = raw_ts.strip().replace("Z", "+00:00")
            return int(datetime.fromisoformat(iso).timestamp() * 1000)
        except ValueError:
            pass
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def strip_context_blocks(text: str) -> str:
    cleaned = _CTX_BLOCK_RE.sub("", str(text or "")).strip()
    return cleaned


def derive_thread_title(text: str, fallback: str = "历史对话") -> str:
    clean = strip_context_blocks(text)
    if not clean:
        return fallback
    first_line = next((ln.strip() for ln in clean.splitlines() if ln.strip()), "")
    if not first_line:
        return fallback
    if len(first_line) > MAX_TITLE_CHARS:
        return first_line[: MAX_TITLE_CHARS - 1].rstrip() + "…"
    return first_line


def format_tool_display_name(raw_name, payload=None) -> str:
    clean = str(raw_name or "").strip()
    base = "" if clean in _GENERIC_TOOL_NAMES else clean
    if isinstance(payload, dict):
        args = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
        op = str(payload.get("operation") or args.get("operation") or "").strip()
        if base and op and "·" not in base:
            return f"{base} · {op}"
        cmd = payload.get("command")
        if base == "commandExecution" and isinstance(cmd, str) and cmd.strip():
            short = re.sub(r"^/bin/(?:ba|z)?sh\s+-lc\s+", "", cmd.strip()).strip("'\"")
            if short:
                return f"Shell · {short[:44]}{'…' if len(short) > 48 else ''}"
    return base or "工具调用"


def _compact_tool_payload(payload) -> str:
    if isinstance(payload, str):
        return _redact_text(payload)[:MAX_TOOL_TEXT_CHARS]
    try:
        rendered = json.dumps(_redact_obj(payload), ensure_ascii=False, indent=2, default=str)
    except Exception:
        rendered = str(payload)
    return rendered[:MAX_TOOL_TEXT_CHARS]


def _normalize_item(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    item_id = raw.get("id")
    role = raw.get("role")
    if not isinstance(item_id, str) or not item_id or role not in ("user", "assistant", "tool"):
        return None
    limit = MAX_TOOL_TEXT_CHARS if role == "tool" else MAX_MESSAGE_TEXT_CHARS
    text = _redact_text(str(raw.get("text") or ""))[:limit]
    out = {
        "id": item_id[:256],
        "role": role,
        "text": text,
        "name": str(raw.get("name") or "")[:160],
        "status": str(raw.get("status") or "completed")[:32],
    }
    for num_key in ("startedAt", "completedAt", "durationMs"):
        val = raw.get(num_key)
        if isinstance(val, (int, float)) and val >= 0:
            if num_key == "durationMs" or val > 0:
                out[num_key] = int(val)
    return out


def _apply_event_to_record(record: dict, ev: dict, runtime_state: dict) -> bool:
    """Fold one bridge SSE event into a thread transcript record. Returns True if disk flush is warranted."""
    if not isinstance(ev, dict):
        return False
    method = ev.get("method")
    if not isinstance(method, str):
        return False
    params = ev.get("params") if isinstance(ev.get("params"), dict) else {}
    turn_id = ev.get("turn_id") or params.get("turnId") or params.get("turn_id") or "t"
    ts_ms = _parse_ts_ms(ev.get("timestamp"))
    items: list[dict] = record["items"]
    index: dict[str, dict] = runtime_state["index"]

    def upsert(item_id: str, role: str, patch: dict) -> dict:
        row = index.get(item_id)
        if row is None:
            row = {"id": item_id, "role": role, "text": "", "name": "", "status": "completed"}
            items.append(row)
            index[item_id] = row
        if role == "tool" and patch.get("name") and row.get("name") and row["name"] not in _GENERIC_TOOL_NAMES:
            new_name = patch["name"]
            if new_name in _GENERIC_TOOL_NAMES or (" · " in row["name"] and " · " not in new_name and row["name"].startswith(new_name)):
                patch = {k: v for k, v in patch.items() if k != "name"}
        for k, v in patch.items():
            if v is not None:
                row[k] = v
        limit = MAX_TOOL_TEXT_CHARS if role == "tool" else MAX_MESSAGE_TEXT_CHARS
        if isinstance(row.get("text"), str) and len(row["text"]) > limit:
            row["text"] = row["text"][:limit]
        record["updated_at"] = max(int(record.get("updated_at") or 0), ts_ms)
        if len(items) > MAX_TRANSCRIPT_ITEMS:
            dropped = items[:-MAX_TRANSCRIPT_ITEMS]
            del items[:-MAX_TRANSCRIPT_ITEMS]
            for d in dropped:
                if index.get(d["id"]) is d:
                    index.pop(d["id"], None)
        return row

    if method == "turn/started":
        runtime_state["turn_started_at"] = ts_ms
        runtime_state["last_assistant_id"] = None
        return False

    if method == "bridge/user_message" and isinstance(params.get("text"), str):
        req_key = ev.get("request_key") or params.get("request_key") or ev.get("id")
        item_id = f"user:{req_key}"
        clean_text = _redact_text(params["text"])[:MAX_MESSAGE_TEXT_CHARS]
        upsert(item_id, "user", {"text": clean_text, "status": "completed"})
        if not record.get("title") or record["title"] == "历史对话":
            record["title"] = derive_thread_title(clean_text, fallback=record.get("title") or "历史对话")
        return True

    if method == "item/agentMessage/delta" and isinstance(params.get("delta"), str):
        item_id = str(params.get("itemId") or f"assistant:{turn_id}")
        runtime_state["last_assistant_id"] = item_id
        prev = index.get(item_id)
        started_at = (prev.get("startedAt") if prev else None) or runtime_state.get("turn_started_at") or ts_ms
        prev_text = prev.get("text", "") if prev else ""
        upsert(
            item_id,
            "assistant",
            {
                "text": _redact_text(prev_text + params["delta"])[:MAX_MESSAGE_TEXT_CHARS],
                "status": "running",
                "startedAt": started_at,
            },
        )
        return False

    if method in ("item/started", "item/completed"):
        item = params.get("item") if isinstance(params.get("item"), dict) else {}
        complete = method == "item/completed"
        itype = item.get("type")
        if itype == "agentMessage":
            item_id = str(item.get("id") or f"assistant:{turn_id}")
            runtime_state["last_assistant_id"] = item_id
            prev = index.get(item_id)
            started_at = (prev.get("startedAt") if prev else None) or runtime_state.get("turn_started_at") or ts_ms
            text_val = item.get("text") if isinstance(item.get("text"), str) else (prev.get("text", "") if prev else "")
            patch = {
                "text": _redact_text(text_val)[:MAX_MESSAGE_TEXT_CHARS],
                "status": "completed" if complete else "running",
                "startedAt": started_at,
            }
            if complete:
                patch["completedAt"] = ts_ms
                patch["durationMs"] = max(0, ts_ms - int(started_at))
            upsert(item_id, "assistant", patch)
            return complete
        if item.get("id") and itype != "userMessage":
            item_id = str(item["id"])
            raw_name = "编辑电路/源码文件" if itype == "fileChange" else (item.get("tool") or item.get("name") or itype or "工具调用")
            display_name = format_tool_display_name(raw_name, item)
            prev = index.get(item_id)
            if isinstance(item.get("output"), str):
                next_text = _redact_text(item["output"])[:MAX_TOOL_TEXT_CHARS]
            elif complete and prev and len(prev.get("text") or "") > 2 and not item.get("output"):
                next_text = prev["text"]
            else:
                payload = item.get("changes")
                if payload is None:
                    payload = item.get("arguments")
                if payload is None:
                    payload = item.get("command")
                if payload is None:
                    payload = item
                next_text = _compact_tool_payload(payload)
            if complete:
                failed = (
                    item.get("status") == "failed"
                    or (isinstance(item.get("exitCode"), int) and item["exitCode"] != 0)
                    or (prev is not None and prev.get("status") == "failed")
                )
                next_status = "failed" if failed else "completed"
            else:
                next_status = "running"
            upsert(item_id, "tool", {"name": display_name, "text": next_text, "status": next_status})
            return complete
        return False

    if method == "tool/result":
        item_id = str(params.get("call_id") or f"tool:{ev.get('id')}")
        display_name = format_tool_display_name(params.get("tool") or "工具调用", params.get("result"))
        next_text = _compact_tool_payload(params.get("result") if params.get("result") is not None else {})
        next_status = "completed" if params.get("success") is True else "failed"
        upsert(item_id, "tool", {"name": display_name, "text": next_text, "status": next_status})
        return True

    if method in ("turn/completed", "bridge/interrupted"):
        target = None
        last_id = runtime_state.get("last_assistant_id")
        if last_id and last_id in index and index[last_id].get("role") == "assistant":
            target = index[last_id]
        else:
            for row in reversed(items):
                if row.get("role") == "assistant":
                    target = row
                    break
        if target is not None:
            turn_info = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            dur = turn_info.get("durationMs")
            turn_start = runtime_state.get("turn_started_at") or target.get("startedAt") or ts_ms
            target["status"] = "completed" if method == "turn/completed" else target.get("status") or "completed"
            target["startedAt"] = int(turn_start)
            target["completedAt"] = ts_ms
            target["durationMs"] = int(dur) if isinstance(dur, (int, float)) and dur >= 0 else max(0, ts_ms - int(turn_start))
        runtime_state["turn_started_at"] = None
        runtime_state["last_assistant_id"] = None
        record["updated_at"] = max(int(record.get("updated_at") or 0), ts_ms)
        return True

    return False


def reconstruct_items_from_events(events: list[dict], thread_id: str, backend: str = "codex") -> dict:
    """Build a normalized thread transcript record from a bridge's rolling event list."""
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    record = {
        "schema": SCHEMA_VERSION,
        "thread_id": thread_id,
        "backend": backend or "codex",
        "title": "",
        "created_at": now_ms,
        "updated_at": now_ms,
        "items": [],
    }
    state = {"index": {}, "turn_started_at": None, "last_assistant_id": None}
    first_ts = None
    for ev in events or ():
        if not isinstance(ev, dict):
            continue
        params = ev.get("params") if isinstance(ev.get("params"), dict) else {}
        ev_tid = ev.get("thread_id") or params.get("threadId") or params.get("thread_id")
        if ev_tid != thread_id:
            continue
        ts_ms = _parse_ts_ms(ev.get("timestamp"))
        if first_ts is None:
            first_ts = ts_ms
        _apply_event_to_record(record, ev, state)
    if first_ts is not None:
        record["created_at"] = first_ts
    return record


class TranscriptArchive:
    """Thread-safe durable per-thread transcript storage with cursor/ID pagination."""

    def __init__(self, directory: Path | str, *, persist: bool = True) -> None:
        self.base_dir = Path(directory).expanduser().absolute()
        self.transcripts_dir = self.base_dir / "transcripts"
        self.persist = bool(persist)
        self._lock = threading.RLock()
        self._records: dict[str, dict] = {}
        self._states: dict[str, dict] = {}

    def _safe_path(self, thread_id: str) -> Path | None:
        if not isinstance(thread_id, str) or not _SAFE_THREAD_RE.fullmatch(thread_id):
            return None
        safe_name = thread_id.replace(":", "_") + ".json"
        candidate = (self.transcripts_dir / safe_name).resolve()
        if candidate.parent != self.transcripts_dir.resolve():
            return None
        return candidate

    def _load_record_locked(self, thread_id: str) -> dict | None:
        if thread_id in self._records:
            return self._records[thread_id]
        if not self.persist:
            return None
        path = self._safe_path(thread_id)
        if path is None or not path.is_file() or path.is_symlink():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or raw.get("thread_id") != thread_id:
            return None
        clean_items = []
        idx = {}
        for row in (raw.get("items") or [])[-MAX_TRANSCRIPT_ITEMS:]:
            norm = _normalize_item(row)
            if norm is not None:
                clean_items.append(norm)
                idx[norm["id"]] = norm
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        rec = {
            "schema": SCHEMA_VERSION,
            "thread_id": thread_id,
            "backend": str(raw.get("backend") or "codex")[:64],
            "title": str(raw.get("title") or "")[:MAX_TITLE_CHARS],
            "created_at": int(raw.get("created_at") or now_ms),
            "updated_at": int(raw.get("updated_at") or now_ms),
            "items": clean_items,
        }
        self._records[thread_id] = rec
        self._states[thread_id] = {"index": idx, "turn_started_at": None, "last_assistant_id": None}
        return rec

    def _ensure_record_locked(self, thread_id: str, backend: str = "codex") -> tuple[dict, dict]:
        rec = self._load_record_locked(thread_id)
        if rec is None:
            now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            rec = {
                "schema": SCHEMA_VERSION,
                "thread_id": thread_id,
                "backend": str(backend or "codex")[:64],
                "title": "",
                "created_at": now_ms,
                "updated_at": now_ms,
                "items": [],
            }
            self._records[thread_id] = rec
            self._states[thread_id] = {"index": {}, "turn_started_at": None, "last_assistant_id": None}
        elif backend and not rec.get("backend"):
            rec["backend"] = str(backend)[:64]
        return rec, self._states[thread_id]

    def _flush_locked(self, thread_id: str) -> None:
        if not self.persist:
            return
        rec = self._records.get(thread_id)
        if rec is None:
            return
        path = self._safe_path(thread_id)
        if path is None:
            return
        try:
            self.transcripts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            payload = json.dumps(rec, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
            fd, temp = tempfile.mkstemp(prefix=".tr-", dir=self.transcripts_dir)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                try:
                    os.chmod(temp, 0o600)
                except OSError:
                    pass
                atomic_replace(temp, path)
                fsync_dir(self.transcripts_dir)
            finally:
                if os.path.exists(temp):
                    try:
                        os.unlink(temp)
                    except OSError:
                        pass
            self._prune_old_files_locked()
        except OSError:
            # Never fail an active AI turn because of optional transcript archival I/O.
            pass

    def _prune_old_files_locked(self) -> None:
        if not self.transcripts_dir.is_dir():
            return
        try:
            files = [p for p in self.transcripts_dir.iterdir() if p.is_file() and p.suffix == ".json" and not p.is_symlink()]
        except OSError:
            return
        if len(files) <= MAX_TRANSCRIPT_FILES:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for victim in files[: len(files) - MAX_TRANSCRIPT_FILES]:
            try:
                victim.unlink()
            except OSError:
                pass

    def record_event(self, event: dict, *, backend: str = "codex") -> None:
        """Ingest one live bridge event into the per-thread transcript archive."""
        if not isinstance(event, dict):
            return
        params = event.get("params") if isinstance(event.get("params"), dict) else {}
        thread_id = event.get("thread_id") or params.get("threadId") or params.get("thread_id")
        if not isinstance(thread_id, str) or not _SAFE_THREAD_RE.fullmatch(thread_id):
            return
        with self._lock:
            rec, state = self._ensure_record_locked(thread_id, backend=backend)
            should_flush = _apply_event_to_record(rec, event, state)
            if should_flush:
                self._flush_locked(thread_id)

    def read_page(
        self,
        thread_id: str,
        *,
        before: int | None = None,
        before_id: str | None = None,
        limit: int = 60,
        fallback_events: list[dict] | None = None,
        fallback_backend: str = "codex",
    ) -> dict:
        """Read a bounded page of transcript items for one thread, older-first within the page."""
        if not isinstance(thread_id, str) or not _SAFE_THREAD_RE.fullmatch(thread_id):
            raise ValueError("Invalid thread_id.")
        if not isinstance(limit, int) or not 0 <= limit <= 200:
            raise ValueError("limit must be an integer between 0 and 200.")
        if before is not None and (not isinstance(before, int) or before < 0):
            raise ValueError("before must be a non-negative integer.")
        if before_id is not None and (not isinstance(before_id, str) or not 1 <= len(before_id) <= 256):
            raise ValueError("before_id must be a bounded non-empty string.")

        with self._lock:
            rec = self._load_record_locked(thread_id)
            if (rec is None or not rec.get("items")) and fallback_events:
                rebuilt = reconstruct_items_from_events(fallback_events, thread_id, backend=fallback_backend)
                if rebuilt["items"]:
                    rec = rebuilt

            if rec is None:
                return {
                    "schema": "spiceowl.codex-history.v1",
                    "thread_id": thread_id,
                    "title": "",
                    "backend": fallback_backend or "codex",
                    "created_at": 0,
                    "updated_at": 0,
                    "total": 0,
                    "message_count": 0,
                    "start_index": 0,
                    "end_index": 0,
                    "has_more": False,
                    "next_before": 0,
                    "anchor_found": False,
                    "items": [],
                }

            items = rec["items"]
            total = len(items)
            anchor_found = False

            if before_id is not None:
                found_idx = next((i for i, row in enumerate(items) if row.get("id") == before_id), None)
                if found_idx is not None:
                    end_index = found_idx
                    anchor_found = True
                elif before is not None:
                    end_index = max(0, min(before, total))
                else:
                    # Anchor not found in archived transcript: do not lie about older items existing
                    end_index = 0
            elif before is not None:
                end_index = max(0, min(before, total))
            else:
                end_index = total

            start_index = max(0, end_index - limit) if limit > 0 else end_index
            page_items = copy.deepcopy(items[start_index:end_index]) if limit > 0 else []
            has_more = start_index > 0
            msg_count = sum(1 for row in items if row.get("role") != "tool")

            return {
                "schema": "spiceowl.codex-history.v1",
                "thread_id": thread_id,
                "title": rec.get("title") or "",
                "backend": rec.get("backend") or fallback_backend or "codex",
                "created_at": int(rec.get("created_at") or 0),
                "updated_at": int(rec.get("updated_at") or 0),
                "total": total,
                "message_count": msg_count,
                "start_index": start_index,
                "end_index": end_index,
                "has_more": has_more,
                "next_before": start_index if has_more else 0,
                "anchor_found": anchor_found,
                "items": page_items,
            }

    def list_threads(
        self,
        *,
        limit: int = 50,
        fallback_events: list[dict] | None = None,
        fallback_backend: str = "codex",
    ) -> list[dict]:
        """List archived threads newest-first with item and message counts."""
        if not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer between 1 and 200.")
        summaries: dict[str, dict] = {}
        with self._lock:
            if self.persist and self.transcripts_dir.is_dir():
                for path in self.transcripts_dir.iterdir():
                    if not path.is_file() or path.suffix != ".json" or path.is_symlink():
                        continue
                    try:
                        raw = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    tid = raw.get("thread_id")
                    if not isinstance(tid, str) or not _SAFE_THREAD_RE.fullmatch(tid):
                        continue
                    items = raw.get("items") if isinstance(raw.get("items"), list) else []
                    summaries[tid] = {
                        "id": tid,
                        "title": str(raw.get("title") or "")[:MAX_TITLE_CHARS] or "历史对话",
                        "backend": str(raw.get("backend") or "codex")[:64],
                        "total": len(items),
                        "message_count": sum(1 for row in items if isinstance(row, dict) and row.get("role") != "tool"),
                        "created_at": int(raw.get("created_at") or 0),
                        "updated_at": int(raw.get("updated_at") or 0),
                    }
            for tid, rec in self._records.items():
                items = rec.get("items") or []
                summaries[tid] = {
                    "id": tid,
                    "title": rec.get("title") or "历史对话",
                    "backend": rec.get("backend") or "codex",
                    "total": len(items),
                    "message_count": sum(1 for row in items if row.get("role") != "tool"),
                    "created_at": int(rec.get("created_at") or 0),
                    "updated_at": int(rec.get("updated_at") or 0),
                }
            if fallback_events:
                seen_tids = []
                for ev in fallback_events:
                    if not isinstance(ev, dict):
                        continue
                    params = ev.get("params") if isinstance(ev.get("params"), dict) else {}
                    tid = ev.get("thread_id") or params.get("threadId") or params.get("thread_id")
                    if isinstance(tid, str) and _SAFE_THREAD_RE.fullmatch(tid) and tid not in summaries and tid not in seen_tids:
                        seen_tids.append(tid)
                for tid in seen_tids:
                    rebuilt = reconstruct_items_from_events(fallback_events, tid, backend=fallback_backend)
                    items = rebuilt.get("items") or []
                    if items:
                        summaries[tid] = {
                            "id": tid,
                            "title": rebuilt.get("title") or "历史对话",
                            "backend": rebuilt.get("backend") or fallback_backend or "codex",
                            "total": len(items),
                            "message_count": sum(1 for row in items if row.get("role") != "tool"),
                            "created_at": int(rebuilt.get("created_at") or 0),
                            "updated_at": int(rebuilt.get("updated_at") or 0),
                        }
        ordered = sorted(summaries.values(), key=lambda row: row.get("updated_at") or 0, reverse=True)
        return ordered[:limit]
