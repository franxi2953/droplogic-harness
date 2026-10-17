"""Active long-term scratchpad and optional archived notes for Harness runs."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path
from typing import Any


MAX_MEMORY_NOTE_BYTES = 800
MAX_MEMORY_TOTAL_BYTES = 6_000
MAX_MEMORY_NOTES = 12
MAX_MEMORY_CHARS = 1_000
MEMORY_DIRECTORY = ".agent-memory"
NOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}\Z")

# Keep the active scratchpad and optional archived notes visibly separate in
# the public tool catalog. Legacy names remain accepted by the dispatcher for
# older MCP clients, but are not advertised to new model turns.
ACTIVE_MEMORY_TOOL = "long_term_memory_edit"
PERSISTENT_NOTE_TOOLS = {
    "list": "persistent_note_list",
    "read": "persistent_note_read",
    "write": "persistent_note_write",
    "delete": "persistent_note_delete",
}
LEGACY_TOOL_ALIASES = {
    "long_term_memory_list": PERSISTENT_NOTE_TOOLS["list"],
    "long_term_memory_read": PERSISTENT_NOTE_TOOLS["read"],
    "long_term_memory_write": PERSISTENT_NOTE_TOOLS["write"],
    "long_term_memory_delete": PERSISTENT_NOTE_TOOLS["delete"],
}


def canonical_tool_name(name: str) -> str:
    return LEGACY_TOOL_ALIASES.get(name, name)


def is_memory_tool(name: str) -> bool:
    return canonical_tool_name(name) in {ACTIVE_MEMORY_TOOL, *PERSISTENT_NOTE_TOOLS.values()}


def _revision(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LongTermMemoryStore:
    """Filesystem-backed memory with a deliberately small bounded footprint."""

    def __init__(self, runs_dir: Path):
        self.runs_dir = Path(runs_dir).expanduser().resolve()
        self.directory = self.runs_dir / MEMORY_DIRECTORY
        self._lock = threading.RLock()
        self.snapshot_path = self.directory / "memory.json"

    def _snapshot(self) -> tuple[str, dict[str, str]]:
        # Legacy files remain untouched as a backup. Once written, the atomic
        # snapshot is authoritative, including an explicitly empty memory.
        if self.snapshot_path.is_symlink():
            raise ValueError("Memory snapshot is not a regular file")
        self._note_paths()  # validate the memory directory before reading it
        if self.snapshot_path.exists():
            saved = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
            if saved.get("version") == 2:
                content = saved.get("content", "")
                notes = saved.get("notes", {})
                if not isinstance(content, str) or not isinstance(notes, dict):
                    raise ValueError("Invalid memory snapshot")
            elif saved.get("version") == 1 and isinstance(saved.get("notes"), dict):
                # Version 1 used the notes mapping for both the active block
                # and named notes. Migrate the special ``memory`` entry to the
                # active scratchpad while keeping the other notes cold.
                legacy = saved["notes"]
                content = legacy.get("memory", "") if isinstance(legacy.get("memory", ""), str) else ""
                notes = {name: text for name, text in legacy.items() if name != "memory"}
            else:
                raise ValueError("Unsupported memory snapshot")
            if any(not NOTE_NAME.fullmatch(name) or not isinstance(text, str) for name, text in notes.items()):
                raise ValueError("Invalid memory snapshot")
            return content, notes
        return "", {p.stem: p.read_text(encoding="utf-8") for p in self._note_paths()}

    @staticmethod
    def _context_revision(content: str) -> str:
        return _revision(content.encode("utf-8"))

    def _save_snapshot(self, content: str, notes: dict[str, str], *, enforce_context_limit: bool = True) -> None:
        if enforce_context_limit and len(content) > MAX_MEMORY_CHARS:
            raise ValueError(f"Long-term memory exceeds the {MAX_MEMORY_CHARS} character limit")
        # Reuse the Windows-safe atomic writer used for persistent run memory.
        from .context_transfer import atomic_json
        atomic_json(self.snapshot_path, {"version": 2, "content": content, "notes": notes})

    def edit(self, content: str, expected_revision: str) -> dict[str, Any]:
        """Replace the entire scratchpad, or clear it with an empty string."""
        if not isinstance(content, str):
            raise ValueError("Memory content must be text")
        with self._lock:
            _current, notes = self._snapshot()
            if expected_revision != self._context_revision(_current):
                raise ValueError("Memory changed; use the revision in the latest LONG_TERM_MEMORY block")
            self._save_snapshot(content, notes, enforce_context_limit=True)
            return {"ok": True, "scope": "all_dashboard_runs", "chars": len(content),
                    "revision": self._context_revision(content), "max_chars": MAX_MEMORY_CHARS}

    def status(self) -> dict[str, Any]:
        with self._lock:
            content, notes = self._snapshot()
            total_bytes = sum(len(text.encode("utf-8")) for text in notes.values())
            return {
                "available": True,
                "directory": MEMORY_DIRECTORY,
                "note_count": len(notes),
                "total_bytes": total_bytes,
                "max_notes": MAX_MEMORY_NOTES,
                "max_note_bytes": MAX_MEMORY_NOTE_BYTES,
                "max_total_bytes": MAX_MEMORY_TOTAL_BYTES,
                "max_chars": MAX_MEMORY_CHARS,
                "chars": len(content),
            }

    def list_notes(self) -> dict[str, Any]:
        with self._lock:
            notes = [
                {"name": name, "bytes": len(text.encode("utf-8"))}
                for name, text in sorted(self._snapshot()[1].items())
            ]
            return {"ok": True, "scope": "all_dashboard_runs", "notes": notes, **self._limits()}

    def read_note(self, name: str) -> dict[str, Any]:
        with self._lock:
            path = self._path(name)
            notes = self._snapshot()[1]
            if name not in notes:
                raise ValueError("Memory note does not exist")
            data = notes[name].encode("utf-8")
            return {
                "ok": True,
                "scope": "all_dashboard_runs",
                "name": path.stem,
                "content": data.decode("utf-8"),
                "revision": _revision(data),
                **self._limits(),
            }

    def write_note(self, name: str, content: str, expected_revision: str | None = None) -> dict[str, Any]:
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Memory note content must be a non-empty short text")
        note_content = content
        data = note_content.encode("utf-8")
        self._check_note_bytes(data)
        with self._lock:
            path = self._path(name)
            active_content, notes = self._snapshot()
            existing = notes[name].encode("utf-8") if name in notes else None
            if existing is not None:
                if not isinstance(expected_revision, str) or _revision(existing) != expected_revision:
                    raise ValueError("Memory note changed; read it again before updating")
            elif expected_revision not in (None, ""):
                raise ValueError("Memory note does not exist; omit expected_revision or send an empty string to create it")
            else:
                existing_count = len(notes)
                if existing_count >= MAX_MEMORY_NOTES:
                    raise ValueError("Long-term memory note limit reached")

            total = sum(len(text.encode("utf-8")) for key, text in notes.items() if key != name)
            if total + len(data) > MAX_MEMORY_TOTAL_BYTES:
                raise ValueError("Long-term memory total size limit reached")
            notes[name] = note_content
            self._save_snapshot(active_content, notes, enforce_context_limit=False)
            return {
                "ok": True,
                "scope": "all_dashboard_runs",
                "name": path.stem,
                "revision": _revision(data),
                "bytes": len(data),
                **self._limits(),
            }

    def delete_note(self, name: str, expected_revision: str) -> dict[str, Any]:
        with self._lock:
            path = self._path(name)
            content, notes = self._snapshot()
            if name not in notes:
                raise ValueError("Memory note does not exist")
            data = notes[name].encode("utf-8")
            if not isinstance(expected_revision, str) or _revision(data) != expected_revision:
                raise ValueError("Memory note changed; read it again before deleting")
            del notes[name]
            self._save_snapshot(content, notes, enforce_context_limit=False)
            return {"ok": True, "scope": "all_dashboard_runs", "name": path.stem, **self._limits()}

    def context_text(self) -> tuple[str, dict[str, Any]]:
        """Render the bounded memory block sent on every model turn."""
        with self._lock:
            content, notes = self._snapshot()
            revision = self._context_revision(content)
            sections = [
                "LONG_TERM_MEMORY (persistent across Harness runs; replaceable, not live state):",
                f"revision: {revision}; max_chars: {MAX_MEMORY_CHARS}",
                "Use long_term_memory_edit(content, expected_revision) to replace this entire memory; empty content clears it. Keep short durable facts; live state and user instructions take precedence.",
            ]
            sections.append(content if content else "(empty)")
            text = "\n\n".join(sections)
            return text, {
                "note_count": len(notes),
                "bytes": len(content.encode("utf-8")),
                "chars": len(content),
                "revision": revision,
                "legacy_over_budget": False,
                "sent_chars": len(text),
                **self._limits(),
            }

    def _note_paths(self) -> list[Path]:
        if not self.directory.exists():
            return []
        if self.directory.is_symlink() or not self.directory.is_dir():
            raise ValueError("Long-term memory directory is not a regular directory")
        return [
            path
            for path in sorted(self.directory.glob("*.md"))
            if not path.is_symlink() and path.is_file() and NOTE_NAME.fullmatch(path.stem)
        ]

    def _path(self, name: str) -> Path:
        if not isinstance(name, str) or not NOTE_NAME.fullmatch(name):
            raise ValueError("Memory note name must use letters, numbers, hyphens or underscores")
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        if self.directory.exists() and (self.directory.is_symlink() or not self.directory.is_dir()):
            raise ValueError("Long-term memory directory is not a regular directory")
        path = self.directory / f"{name}.md"
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("Memory note is not a regular file")
        return path

    @staticmethod
    def _check_note_bytes(data: bytes) -> None:
        if len(data) > MAX_MEMORY_NOTE_BYTES:
            raise ValueError(f"Memory note exceeds the {MAX_MEMORY_NOTE_BYTES} byte limit")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Memory note must be UTF-8 text") from exc

    @staticmethod
    def _limits() -> dict[str, int]:
        return {
            "max_notes": MAX_MEMORY_NOTES,
            "max_note_bytes": MAX_MEMORY_NOTE_BYTES,
            "max_total_bytes": MAX_MEMORY_TOTAL_BYTES,
            "max_chars": MAX_MEMORY_CHARS,
        }


def tools() -> list[dict[str, Any]]:
    name = {
        "type": "string",
        "description": "Short persistent-note key, such as calibration or ivt-calculation; no path or extension.",
    }
    content = {
        "type": "string",
        "description": "A few concise factual lines only. Store durable calculations, decisions, or constraints; never a plan, live state, transcript, or debug log.",
    }
    return [
        {
            "name": "long_term_memory_edit",
            "description": "Replace the complete LONG_TERM_MEMORY scratchpad shared by Harness runs (maximum 1000 characters). The current content and revision are already attached before CURRENT_STATE. Keep short durable facts, remove obsolete ones, or send empty content to clear. This edits the active scratchpad only; it does not edit persistent notes, instructions, HEAP evidence or hardware state.",
            "inputSchema": {"type": "object", "properties": {
                "content": {"type": "string", "maxLength": MAX_MEMORY_CHARS},
                "expected_revision": {"type": "string", "description": "revision from the latest LONG_TERM_MEMORY block"},
            }, "required": ["content", "expected_revision"], "additionalProperties": False},
        },
        {
            "name": PERSISTENT_NOTE_TOOLS["list"],
            "description": "List the tiny named persistent notes shared by all Harness runs. They are separate from LONG_TERM_MEMORY and are not attached automatically; do not call routinely.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": PERSISTENT_NOTE_TOOLS["read"],
            "description": "Read one named persistent note when a specific archived fact is needed. It is separate from LONG_TERM_MEMORY and is not attached automatically.",
            "inputSchema": {"type": "object", "properties": {"name": name}, "required": ["name"], "additionalProperties": False},
        },
        {
            "name": PERSISTENT_NOTE_TOOLS["write"],
            "description": "Write one very small named persistent note for future Harness runs. It is separate from LONG_TERM_MEMORY and is not attached automatically. Read an existing note before updating it.",
            "inputSchema": {"type": "object", "properties": {"name": name, "content": content, "expected_revision": {"type": "string"}}, "required": ["name", "content"], "additionalProperties": False},
        },
        {
            "name": PERSISTENT_NOTE_TOOLS["delete"],
            "description": "Delete one obsolete named persistent note after reading it and passing its revision. This does not edit LONG_TERM_MEMORY.",
            "inputSchema": {"type": "object", "properties": {"name": name, "expected_revision": {"type": "string"}}, "required": ["name", "expected_revision"], "additionalProperties": False},
        },
    ]


def execute(store: LongTermMemoryStore, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    tool = canonical_tool_name(tool)
    if tool == ACTIVE_MEMORY_TOOL:
        return store.edit(arguments.get("content"), arguments.get("expected_revision"))
    if tool == PERSISTENT_NOTE_TOOLS["list"]:
        return store.list_notes()
    if tool == PERSISTENT_NOTE_TOOLS["read"]:
        return store.read_note(arguments.get("name"))
    if tool == PERSISTENT_NOTE_TOOLS["write"]:
        return store.write_note(arguments.get("name"), arguments.get("content"), arguments.get("expected_revision"))
    if tool == PERSISTENT_NOTE_TOOLS["delete"]:
        return store.delete_note(arguments.get("name"), arguments.get("expected_revision"))
    raise ValueError("Unknown long-term memory tool")


def redact_event_payload(payload: Any) -> Any:
    """Keep note text out of the append-only run history."""
    if not isinstance(payload, dict) or "content" not in payload:
        return payload
    redacted = dict(payload)
    redacted["content"] = "[redacted from event log; use LONG_TERM_MEMORY or persistent_note_read]"
    return redacted
