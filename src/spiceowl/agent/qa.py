"""Read-only projections of saved Agent profiles and historical Q&A."""

from spiceowl.domain.common import require_id
from spiceowl.storage.sqlite import Store


def _text(value, limit=160):
    return value[:limit] if isinstance(value, str) else None


def agent_summary(record):
    raw = record.get("last_probe")
    probe = None
    if isinstance(raw, dict):
        probe = {key: _text(raw.get(key)) for key in ("transport", "authentication", "model", "provider", "inference_access", "observed_at")}
        if raw.get("error"):
            probe["error"] = {"code": "native_probe_incomplete", "message": "Native readiness check did not complete."}
    return {"agent_id": record["agent_id"], "label": record["label"], "model": record.get("model"),
            "backend": "codex_native", "synthetic": False, "last_probe": probe}


def question_summary(record):
    return {key: record.get(key) for key in ("qa_id", "agent_id", "question", "status", "created_at", "updated_at",
            "answer", "model", "provider", "native_thread_id", "native_turn_id", "usage", "error", "synthetic")}


class NativeRegistry:
    def __init__(self, directory):
        self.store = Store(directory)

    def inspect(self, agent_id):
        return self.store.get("agent_profile", require_id(agent_id, "agent ID"))

    def list(self):
        return [agent_summary(r) for r in self.store.list("agent_profile")]


class Questions:
    def __init__(self, store):
        self.store = store

    def list(self):
        return [question_summary(value) for value in self.store.list("qa")[:50]]

    def get(self, qa_id):
        return question_summary(self.store.get("qa", require_id(qa_id, "question ID")))
