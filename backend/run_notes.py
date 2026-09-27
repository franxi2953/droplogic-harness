"""Small, run-scoped Markdown notes shared with Results Analysis."""

import hashlib
import os
from pathlib import Path
import re
import tempfile


MAX_NOTE_BYTES = 64 * 1024
MAX_NOTES = 50
NOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


def tools():
    name = {"type": "string", "description": "Short note name, such as concentrations or protocol_changes; no path or extension."}
    return [
        {"name": "run_note_list", "description": "List Markdown notes for this Dashboard run. The Docker analysis agent can read them at /sources/dashboard/<run_id>/notes/.",
         "inputSchema": {"type": "object", "properties": {}}},
        {"name": "run_note_read", "description": "Read a note and its revision before editing it.",
         "inputSchema": {"type": "object", "properties": {"name": name}, "required": ["name"]}},
        {"name": "run_note_write", "description": "Exceptional handoff note, not routine logging. Use only when the user asks or essential information cannot be recovered from the saved run request, tools, and events. Keep it to a few factual lines; never use as a plan, progress diary, or debug log. Read an existing note before updating it.",
         "inputSchema": {"type": "object", "properties": {"name": name, "content": {"type": "string", "description": "Complete concise Markdown note; a few factual lines, with units and planned/actual status where relevant."},
                                                   "expected_revision": {"type": "string", "description": "For a new note, omit or use an empty string. To update an existing note, use the exact revision from run_note_read."}},
                         "required": ["name", "content"]}},
    ]


def _directory(run_dir: Path) -> Path:
    root = Path(run_dir).resolve(strict=True)
    directory = root / "notes"
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise ValueError("Run notes directory is not a regular directory")
    return directory


def _path(run_dir: Path, name: str) -> Path:
    if not isinstance(name, str) or not NOTE_NAME.fullmatch(name):
        raise ValueError("Note name must use letters, numbers, hyphens or underscores")
    path = _directory(run_dir) / f"{name}.md"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Note is not a regular file")
    return path


def _revision(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def execute(run_dir: Path, run_id: str, tool: str, arguments: dict) -> dict:
    directory = _directory(run_dir)
    if tool == "run_note_list":
        notes = []
        if directory.exists():
            for path in sorted(directory.glob("*.md")):
                if path.is_symlink() or not NOTE_NAME.fullmatch(path.stem):
                    continue
                notes.append({"name": path.stem, "bytes": path.stat().st_size})
        return {"ok": True, "run_id": run_id, "notes": notes}

    path = _path(run_dir, arguments.get("name"))
    if tool == "run_note_read":
        if not path.is_file():
            raise ValueError("Note does not exist")
        if path.stat().st_size > MAX_NOTE_BYTES:
            raise ValueError("Note exceeds the size limit")
        data = path.read_bytes()
        return {"ok": True, "name": path.stem, "content": data.decode("utf-8"), "revision": _revision(data)}

    if tool != "run_note_write":
        raise ValueError("Unknown run note tool")
    content = arguments.get("content")
    if not isinstance(content, str):
        raise ValueError("Note content must be text")
    data = content.encode("utf-8")
    if len(data) > MAX_NOTE_BYTES:
        raise ValueError("Note exceeds the 64 KiB size limit")
    expected = arguments.get("expected_revision")
    if path.exists():
        if not isinstance(expected, str) or _revision(path.read_bytes()) != expected:
            raise ValueError("Note changed; read it again before updating")
    elif expected not in (None, ""):
        raise ValueError("Note does not exist; omit expected_revision or send an empty string to create it")
    else:
        existing = sum(1 for item in directory.glob("*.md") if item.is_file()) if directory.exists() else 0
        if existing >= MAX_NOTES:
            raise ValueError("Run note limit reached")
    directory.mkdir(exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".note-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {"ok": True, "name": path.stem, "revision": _revision(data),
            "path": f"notes/{path.name}", "researcher_path": f"/sources/dashboard/{run_id}/notes/{path.name}"}
