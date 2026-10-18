"""One bounded editable scratchpad; handoff notes belong to individual runs."""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any


MAX_MEMORY_CHARS = 1_000
MEMORY_DIRECTORY = ".agent-memory"

# Keep the active scratchpad as the only shared-memory tool in the public
# catalog. Named shared notes were removed because they could contaminate a
# later run even though they were not attached automatically.
ACTIVE_MEMORY_TOOL = "long_term_memory_edit"


def is_memory_tool(name: str) -> bool:
    return name == ACTIVE_MEMORY_TOOL


def _revision(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LongTermMemoryStore:
    """Filesystem-backed memory with a deliberately small bounded footprint."""

    def __init__(self, runs_dir: Path):
        self.runs_dir = Path(runs_dir).expanduser().resolve()
        self.directory = self.runs_dir / MEMORY_DIRECTORY
        self._lock = threading.RLock()
        self.snapshot_path = self.directory / "memory.json"

    def _snapshot(self) -> str:
        self._validate_directory()
        if self.snapshot_path.is_symlink() or (self.snapshot_path.exists() and not self.snapshot_path.is_file()):
            raise ValueError("Memory snapshot is not a regular file")
        if not self.snapshot_path.exists():
            return ""
        saved = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
        if saved.get("version") == 2:
            content = saved.get("content", "")
        elif saved.get("version") == 1 and isinstance(saved.get("notes"), dict):
            # Only the old active scratchpad can migrate. Named shared notes
            # are never read, exposed, or promoted into the agent's memory.
            content = saved["notes"].get("memory", "")
        else:
            raise ValueError("Unsupported memory snapshot")
        if not isinstance(content, str):
            raise ValueError("Invalid memory snapshot")
        return content

    @staticmethod
    def _context_revision(content: str) -> str:
        return _revision(content.encode("utf-8"))

    def _save_snapshot(self, content: str) -> None:
        if len(content) > MAX_MEMORY_CHARS:
            raise ValueError(f"Long-term memory exceeds the {MAX_MEMORY_CHARS} character limit")
        self._validate_directory()
        from .context_transfer import atomic_json
        atomic_json(self.snapshot_path, {"version": 2, "content": content})

    def edit(self, content: str, expected_revision: str) -> dict[str, Any]:
        """Replace the entire scratchpad, or clear it with an empty string."""
        if not isinstance(content, str):
            raise ValueError("Memory content must be text")
        with self._lock:
            _current = self._snapshot()
            if expected_revision != self._context_revision(_current):
                raise ValueError("Memory changed; use the revision in the latest LONG_TERM_MEMORY block")
            self._save_snapshot(content)
            return {"ok": True, "scope": "all_dashboard_runs", "chars": len(content),
                    "revision": self._context_revision(content), "max_chars": MAX_MEMORY_CHARS}

    def status(self) -> dict[str, Any]:
        with self._lock:
            content = self._snapshot()
            return {"available": True, "directory": MEMORY_DIRECTORY,
                    "max_chars": MAX_MEMORY_CHARS, "chars": len(content)}

    def context_text(self) -> tuple[str, dict[str, Any]]:
        """Render the bounded memory block sent on every model turn."""
        with self._lock:
            content = self._snapshot()
            revision = self._context_revision(content)
            sections = [
                "LONG_TERM_MEMORY (persistent across Harness runs; replaceable, not live state):",
                f"revision: {revision}; max_chars: {MAX_MEMORY_CHARS}",
                "Use long_term_memory_edit(content, expected_revision) to replace this entire memory; empty content clears it. Keep short durable facts; live state and user instructions take precedence.",
            ]
            sections.append(content if content else "(empty)")
            text = "\n\n".join(sections)
            return text, {
                "bytes": len(content.encode("utf-8")),
                "chars": len(content),
                "revision": revision,
                "legacy_over_budget": False,
                "sent_chars": len(text),
                "max_chars": MAX_MEMORY_CHARS,
            }

    def _validate_directory(self) -> None:
        if self.directory.is_symlink() or (self.directory.exists() and not self.directory.is_dir()):
            raise ValueError("Long-term memory directory is not a regular directory")


def tools() -> list[dict[str, Any]]:
    return [
        {
            "name": "long_term_memory_edit",
            "description": "Replace the complete LONG_TERM_MEMORY scratchpad shared by Harness runs (maximum 1000 characters). The current content and revision are already attached before CURRENT_STATE. Keep short durable facts, remove obsolete ones, or send empty content to clear. This edits the active scratchpad only; it does not edit run-local handoff notes, instructions, HEAP evidence or hardware state.",
            "inputSchema": {"type": "object", "properties": {
                "content": {"type": "string", "maxLength": MAX_MEMORY_CHARS},
                "expected_revision": {"type": "string", "description": "revision from the latest LONG_TERM_MEMORY block"},
            }, "required": ["content", "expected_revision"], "additionalProperties": False},
        },
    ]


def execute(store: LongTermMemoryStore, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if tool == ACTIVE_MEMORY_TOOL:
        return store.edit(arguments.get("content"), arguments.get("expected_revision"))
    raise ValueError("Unknown shared-memory tool; named persistent notes are disabled")


def redact_event_payload(payload: Any) -> Any:
    """Keep scratchpad text out of the append-only run history."""
    if not isinstance(payload, dict) or "content" not in payload:
        return payload
    redacted = dict(payload)
    redacted["content"] = "[redacted from event log; use the latest LONG_TERM_MEMORY block]"
    return redacted
