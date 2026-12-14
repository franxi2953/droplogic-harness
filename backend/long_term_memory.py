"""Active long-term scratchpad and optional archived notes for one Harness run."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path
from typing import Any

from .context_stack import token_estimate

MAX_MEMORY_NOTE_BYTES = 800
MAX_MEMORY_TOTAL_BYTES = 6_000
MAX_MEMORY_NOTES = 12
# The memory is an uncached tail. This generous character cap guards the
# input size; the active budget is the token estimate.
MAX_MEMORY_TOKENS = 1_000
MAX_MEMORY_CHARS = 100_000
MEMORY_TRUNCATION_WARNING = "WARNING: memory truncated to budget."
MEMORY_DIRECTORY = ".agent-memory"
NOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}\Z")

# Keep the active scratchpad as the only memory tool in the public catalog.
# Named notes remain cold and are still isolated inside the current run.
ACTIVE_MEMORY_TOOL = "long_term_memory_edit"


def is_memory_tool(name: str) -> bool:
    return name == ACTIVE_MEMORY_TOOL


def _revision(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LongTermMemoryStore:
    """Filesystem-backed memory isolated to one Harness session/run."""

    def __init__(self, session_dir: Path):
        # The caller passes the run directory, not the shared runs root. This
        # keeps a new session from inheriting durable facts written by another
        # protocol or operator.
        self.session_dir = Path(session_dir).expanduser().resolve()
        # Compatibility for callers that used the old constructor attribute;
        # this now points to the current session directory, never the shared
        # runs root.
        self.runs_dir = self.session_dir
        self.directory = self.session_dir / MEMORY_DIRECTORY
        self._lock = threading.RLock()
        self.snapshot_path = self.directory / "memory.json"

    def _snapshot(self) -> tuple[str, dict[str, str], bool]:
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
                truncated = bool(saved.get("truncated", False))
                if not isinstance(content, str) or not isinstance(notes, dict):
                    raise ValueError("Invalid memory snapshot")
            elif saved.get("version") == 1 and isinstance(saved.get("notes"), dict):
                # Version 1 used the notes mapping for both the active block
                # and named notes. Migrate the special ``memory`` entry to the
                # active scratchpad while keeping the other notes cold.
                legacy = saved["notes"]
                content = legacy.get("memory", "") if isinstance(legacy.get("memory", ""), str) else ""
                notes = {name: text for name, text in legacy.items() if name != "memory"}
                truncated = False
            else:
                raise ValueError("Unsupported memory snapshot")
            if any(not NOTE_NAME.fullmatch(name) or not isinstance(text, str) for name, text in notes.items()):
                raise ValueError("Invalid memory snapshot")
            return content, notes, truncated
        return "", {p.stem: p.read_text(encoding="utf-8") for p in self._note_paths()}, False

    @staticmethod
    def _context_revision(content: str) -> str:
        return _revision(content.encode("utf-8"))

    def _save_snapshot(self, content: str, notes: dict[str, str], *, truncated: bool = False) -> None:
        # Reuse the Windows-safe atomic writer used for persistent run memory.
        from .context_transfer import atomic_json
        atomic_json(self.snapshot_path, {"version": 2, "content": content, "notes": notes, "truncated": truncated})

    @staticmethod
    def _fit_content(content: str) -> tuple[str, bool]:
        candidate = content[:MAX_MEMORY_CHARS]
        if token_estimate(candidate) <= MAX_MEMORY_TOKENS and len(candidate) == len(content):
            return candidate, False
        low, high = 0, len(candidate)
        while low < high:
            middle = (low + high + 1) // 2
            if token_estimate(candidate[:middle]) <= MAX_MEMORY_TOKENS:
                low = middle
            else:
                high = middle - 1
        return candidate[:low].rstrip(), True

    def edit(self, content: str, expected_revision: str) -> dict[str, Any]:
        """Replace the entire scratchpad, or clear it with an empty string."""
        if not isinstance(content, str):
            raise ValueError("Memory content must be text")
        with self._lock:
            _current, notes, _was_truncated = self._snapshot()
            if expected_revision != self._context_revision(_current):
                raise ValueError("Memory changed; use the revision in the latest LONG_TERM_MEMORY block")
            stored_content, truncated = self._fit_content(content)
            self._save_snapshot(stored_content, notes, truncated=truncated)
            return {"ok": True, "scope": "current_harness_session", "chars": len(stored_content),
                    "tokens_estimate": token_estimate(stored_content), "max_tokens": MAX_MEMORY_TOKENS,
                    "truncated": truncated, "revision": self._context_revision(stored_content), "max_chars": MAX_MEMORY_CHARS}

    def status(self) -> dict[str, Any]:
        with self._lock:
            content, notes, truncated = self._snapshot()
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
                "max_tokens": MAX_MEMORY_TOKENS,
                "chars": len(content),
                "tokens_estimate": token_estimate(content),
                "truncated": truncated,
            }

    def list_notes(self) -> dict[str, Any]:
        with self._lock:
            notes = [
                {"name": name, "bytes": len(text.encode("utf-8"))}
                for name, text in sorted(self._snapshot()[1].items())
            ]
            return {"ok": True, "scope": "current_harness_session", "notes": notes, **self._limits()}

    def read_note(self, name: str) -> dict[str, Any]:
        with self._lock:
            path = self._path(name)
            notes = self._snapshot()[1]
            if name not in notes:
                raise ValueError("Memory note does not exist")
            data = notes[name].encode("utf-8")
            return {
                "ok": True,
                "scope": "current_harness_session",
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
            active_content, notes, active_truncated = self._snapshot()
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
            self._save_snapshot(active_content, notes, truncated=active_truncated)
            return {
                "ok": True,
                "scope": "current_harness_session",
                "name": path.stem,
                "revision": _revision(data),
                "bytes": len(data),
                **self._limits(),
            }

    def delete_note(self, name: str, expected_revision: str) -> dict[str, Any]:
        with self._lock:
            path = self._path(name)
            content, notes, truncated = self._snapshot()
            if name not in notes:
                raise ValueError("Memory note does not exist")
            data = notes[name].encode("utf-8")
            if not isinstance(expected_revision, str) or _revision(data) != expected_revision:
                raise ValueError("Memory note changed; read it again before deleting")
            del notes[name]
            self._save_snapshot(content, notes, truncated=truncated)
            return {"ok": True, "scope": "current_harness_session", "name": path.stem, **self._limits()}

    def context_text(self) -> tuple[str, dict[str, Any]]:
        """Render the bounded memory block sent on every model turn."""
        with self._lock:
            content, notes, truncated = self._snapshot()
            revision = self._context_revision(content)
            sections = [
                "LONG_TERM_MEMORY:",
                f"revision:{revision}; max_tokens:{MAX_MEMORY_TOKENS}",
                "Keep only concise important facts; delete obsolete facts. Live state and user instructions win.",
            ]
            sections.append(content if content else "(empty)")
            if truncated:
                sections.append(MEMORY_TRUNCATION_WARNING)
            text = "\n\n".join(sections)
            return text, {
                "note_count": len(notes),
                "bytes": len(content.encode("utf-8")),
                "chars": len(content),
                "tokens_estimate": token_estimate(content),
                "truncated": truncated,
                "warning_chars": len(MEMORY_TRUNCATION_WARNING) if truncated else 0,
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
        self.session_dir.mkdir(parents=True, exist_ok=True)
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
            "max_tokens": MAX_MEMORY_TOKENS,
        }


def tools() -> list[dict[str, Any]]:
    return [
        {
            "name": "long_term_memory_edit",
            "description": "Replace the current session's LONG_TERM_MEMORY scratchpad (budget: 1000 estimated tokens). Oversized content is truncated and a temporary warning is attached to the next context. The current content and revision are attached before CURRENT_STATE. Keep it concise, remove obsolete facts, or send empty content to clear. This edits the current session only.",
            "inputSchema": {"type": "object", "properties": {
                "content": {"type": "string"},
                "expected_revision": {"type": "string", "description": "revision from the latest LONG_TERM_MEMORY block"},
            }, "required": ["content", "expected_revision"], "additionalProperties": False},
        },
    ]


def execute(store: LongTermMemoryStore, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if tool == ACTIVE_MEMORY_TOOL:
        return store.edit(arguments.get("content"), arguments.get("expected_revision"))
    raise ValueError("Unknown shared-memory tool; named persistent notes are disabled")


def redact_event_payload(payload: Any) -> Any:
    """Keep note text out of the append-only run history."""
    if not isinstance(payload, dict) or "content" not in payload:
        return payload
    redacted = dict(payload)
    redacted["content"] = "[redacted from event log; use the latest LONG_TERM_MEMORY block]"
    return redacted
