"""Small persistent memory shared by Dashboard runs."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any


MAX_MEMORY_NOTE_BYTES = 800
MAX_MEMORY_TOTAL_BYTES = 6_000
MAX_MEMORY_NOTES = 12
MEMORY_DIRECTORY = ".agent-memory"
NOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}\Z")


def _revision(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LongTermMemoryStore:
    """Filesystem-backed memory with a deliberately small bounded footprint."""

    def __init__(self, runs_dir: Path):
        self.runs_dir = Path(runs_dir).expanduser().resolve()
        self.directory = self.runs_dir / MEMORY_DIRECTORY
        self._lock = threading.RLock()

    def status(self) -> dict[str, Any]:
        with self._lock:
            notes = self._note_paths()
            total_bytes = sum(path.stat().st_size for path in notes)
            return {
                "available": True,
                "directory": MEMORY_DIRECTORY,
                "note_count": len(notes),
                "total_bytes": total_bytes,
                "max_notes": MAX_MEMORY_NOTES,
                "max_note_bytes": MAX_MEMORY_NOTE_BYTES,
                "max_total_bytes": MAX_MEMORY_TOTAL_BYTES,
            }

    def list_notes(self) -> dict[str, Any]:
        with self._lock:
            notes = [
                {"name": path.stem, "bytes": path.stat().st_size}
                for path in self._note_paths()
            ]
            return {"ok": True, "scope": "all_dashboard_runs", "notes": notes, **self._limits()}

    def read_note(self, name: str) -> dict[str, Any]:
        with self._lock:
            path = self._path(name)
            if not path.is_file():
                raise ValueError("Memory note does not exist")
            data = path.read_bytes()
            self._check_note_bytes(data)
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
        data = content.encode("utf-8")
        self._check_note_bytes(data)
        with self._lock:
            path = self._path(name)
            existing = path.read_bytes() if path.exists() else None
            if existing is not None:
                if not isinstance(expected_revision, str) or _revision(existing) != expected_revision:
                    raise ValueError("Memory note changed; read it again before updating")
            elif expected_revision not in (None, ""):
                raise ValueError("Memory note does not exist; omit expected_revision or send an empty string to create it")
            else:
                existing_count = len(self._note_paths())
                if existing_count >= MAX_MEMORY_NOTES:
                    raise ValueError("Long-term memory note limit reached")

            total = sum(item.stat().st_size for item in self._note_paths() if item != path)
            if total + len(data) > MAX_MEMORY_TOTAL_BYTES:
                raise ValueError("Long-term memory total size limit reached")
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=self.directory, prefix=".memory-", suffix=".tmp", delete=False
                ) as handle:
                    temporary = Path(handle.name)
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                temporary.replace(path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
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
            if not path.is_file():
                raise ValueError("Memory note does not exist")
            data = path.read_bytes()
            if not isinstance(expected_revision, str) or _revision(data) != expected_revision:
                raise ValueError("Memory note changed; read it again before deleting")
            path.unlink()
            return {"ok": True, "scope": "all_dashboard_runs", "name": path.stem, **self._limits()}

    def context_text(self) -> tuple[str, dict[str, Any]]:
        """Render the bounded memory block sent on every model turn."""
        with self._lock:
            sections = [
                "LONG_TERM_MEMORY (persistent across Dashboard runs; concise facts only):",
                "Budget: at most 12 notes, 800 bytes per note, 6,000 bytes total (roughly 3,000 tokens under the Dashboard's conservative estimate). Use this only for durable, high-value information that is expensive to recover, such as a confirmed calculation or operator decision. Do not store plans, live state, routine observations, transcripts, or debug logs. Keep each note to a few factual lines and verify live state before hardware actions.",
            ]
            notes = []
            for path in self._note_paths():
                data = path.read_bytes()
                self._check_note_bytes(data)
                content = data.decode("utf-8").strip()
                notes.append(f"### {path.stem}\n{content}")
            if notes:
                sections.append("\n\n".join(notes))
            else:
                sections.append("No long-term memory notes are currently stored.")
            text = "\n\n".join(sections)
            return text, {
                "note_count": len(notes),
                "bytes": sum(path.stat().st_size for path in self._note_paths()),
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
        }


def tools() -> list[dict[str, Any]]:
    name = {
        "type": "string",
        "description": "Short memory key, such as calibration or ivt-calculation; no path or extension.",
    }
    content = {
        "type": "string",
        "description": "A few concise factual lines only. Store durable calculations, decisions, or constraints; never a plan, live state, transcript, or debug log.",
    }
    return [
        {
            "name": "long_term_memory_list",
            "description": "List the tiny persistent memory notes shared by all Dashboard runs. Do not call routinely; the bounded memory block is already included in context.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "long_term_memory_read",
            "description": "Read one persistent memory note before editing or when a specific durable fact is needed.",
            "inputSchema": {"type": "object", "properties": {"name": name}, "required": ["name"], "additionalProperties": False},
        },
        {
            "name": "long_term_memory_write",
            "description": "Write one very small durable fact for future Dashboard runs. Use sparingly, keep it to a few factual lines, and read an existing note before updating it.",
            "inputSchema": {"type": "object", "properties": {"name": name, "content": content, "expected_revision": {"type": "string"}}, "required": ["name", "content"], "additionalProperties": False},
        },
        {
            "name": "long_term_memory_delete",
            "description": "Delete one obsolete persistent memory note after reading it and passing its revision.",
            "inputSchema": {"type": "object", "properties": {"name": name, "expected_revision": {"type": "string"}}, "required": ["name", "expected_revision"], "additionalProperties": False},
        },
    ]


def execute(store: LongTermMemoryStore, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if tool == "long_term_memory_list":
        return store.list_notes()
    if tool == "long_term_memory_read":
        return store.read_note(arguments.get("name"))
    if tool == "long_term_memory_write":
        return store.write_note(arguments.get("name"), arguments.get("content"), arguments.get("expected_revision"))
    if tool == "long_term_memory_delete":
        return store.delete_note(arguments.get("name"), arguments.get("expected_revision"))
    raise ValueError("Unknown long-term memory tool")


def redact_event_payload(payload: Any) -> Any:
    """Keep note text out of the append-only run history."""
    if not isinstance(payload, dict) or "content" not in payload:
        return payload
    redacted = dict(payload)
    redacted["content"] = "[redacted from event log; use long_term_memory_read]"
    return redacted
