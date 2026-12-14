from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from .tool_origin import TOOL_EVENTS, tool_provenance

TEMPERATURE_HISTORY_FILENAME = "temperature_history.json"
TEMPERATURE_HISTORY_MAX_BYTES = 50 * 1024 * 1024
TEMPERATURE_HISTORY_TARGET_BYTES = 46 * 1024 * 1024
TEMPERATURE_HISTORY_DISPLAY_MAX_SAMPLES = 60000
_RUN_SUMMARY_CACHE: dict[str, tuple[tuple[int, int, int, int], dict[str, Any]]] = {}
_RUN_LIST_CACHE: dict[tuple[str, ...], dict[str, Any]] = {}


def _is_windows_sharing_lock(exc: OSError) -> bool:
    return os.name == "nt" and getattr(exc, "winerror", None) in {5, 32}


def reversed_run_lines(path: Path):
    """Read newest JSONL records first with bounded I/O and Windows sharing retries.

    Capture the file length on opening: appended data belongs to live events,
    and must not produce a moving boundary while loading this window.
    """
    delays = (0.02, 0.05, 0.1, 0.2)
    for attempt in range(len(delays) + 1):
        try:
            stream = path.open("rb")
            break
        except OSError as exc:
            if not _is_windows_sharing_lock(exc) or attempt == len(delays):
                raise
            time.sleep(delays[attempt])
    with stream:
        stream.seek(0, 2)
        remaining = stream.tell()
        suffix = b""
        while remaining:
            size = min(65536, remaining)
            remaining -= size
            stream.seek(remaining)
            lines = (stream.read(size) + suffix).split(b"\n")
            suffix = lines[0]
            for line in reversed(lines[1:]):
                if line.strip():
                    yield line
        if suffix.strip():
            yield suffix


def read_run_text(path: Path) -> str:
    """Read a run log despite a brief Windows sharing lock from another process."""
    delays = (0.02, 0.05, 0.1, 0.2)
    for attempt in range(len(delays) + 1):
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            if not _is_windows_sharing_lock(exc) or attempt == len(delays):
                raise
            time.sleep(delays[attempt])


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RunRecorder:
    def __init__(self, runs_dir: Path, run_id: str | None = None, remember_active: bool = True, *, name: str | None = None, metadata: dict[str, Any] | None = None):
        self.runs_dir = runs_dir
        self.catalog_roots = (runs_dir,)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id or self.new_run_id(name)
        self.run_dir = self.runs_dir / self.run_id
        if run_id:
            self._assert_safe_run_path(self.run_dir)
            if not self.run_dir.exists():
                raise FileNotFoundError(f"Run does not exist: {run_id}")
        else:
            self.run_dir.mkdir(parents=True, exist_ok=False)
        self.events_path = self.run_dir / "events.jsonl"
        self.run_path = self.run_dir / "run.json"
        self.temperature_history_path = self.run_dir / TEMPERATURE_HISTORY_FILENAME
        self._temperature_history_cache: dict[str, Any] | None = None
        self._last_temperature_history_sample: dict[str, Any] | None = None
        if not run_id:
            self.write_run_metadata(name or "BoxMini experiment", metadata=metadata)
        if remember_active:
            self.remember_active_run(self.run_id)

    @staticmethod
    def new_run_id(name: str | None = None) -> str:
        try:
            from droplogic.output_paths import create_run_id
        except ImportError:
            # Allow the console to start before installing/upgrading DropLogic.
            pass
        else:
            return create_run_id(name or "BoxMini experiment")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        ascii_name = unicodedata.normalize("NFKD", name or "BoxMini experiment").encode("ascii", "ignore").decode()
        slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:48].rstrip("-") or "experiment"
        return f"{stamp}_{slug}_{uuid.uuid4().hex[:8]}"

    def write_run_metadata(self, name: str = "", *, metadata: dict[str, Any] | None = None) -> None:
        payload = {
            "run_id": self.run_id,
            "name": name[:150],
            "created_at": utc_now(),
            "events_path": str(self.events_path),
        }
        if isinstance(metadata, dict):
            payload.update({key: value for key, value in metadata.items() if key not in {"run_id", "created_at", "events_path"}})
        self.run_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def read_metadata(self, run_dir: Path | None = None) -> dict[str, Any]:
        path = (run_dir or self.run_dir) / "run.json"
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    @classmethod
    def open_latest_or_create(cls, runs_dir: Path) -> "RunRecorder":
        runs_dir.mkdir(parents=True, exist_ok=True)
        remembered = cls.remembered_run_id(runs_dir)
        if remembered and cls._looks_like_run_dir(runs_dir / remembered):
            return cls(runs_dir, run_id=remembered)
        latest = cls.latest_run_id(runs_dir)
        if latest:
            return cls(runs_dir, run_id=latest)
        return cls(runs_dir)

    @staticmethod
    def remembered_run_id(runs_dir: Path) -> str | None:
        path = runs_dir / ".last_run"
        if not path.exists():
            return None
        run_id = path.read_text(encoding="utf-8").strip()
        return run_id or None

    def remember_active_run(self, run_id: str) -> None:
        (self.runs_dir / ".last_run").write_text(run_id, encoding="utf-8")

    @staticmethod
    def latest_run_id(runs_dir: Path) -> str | None:
        candidates = []
        for run_dir in runs_dir.iterdir() if runs_dir.exists() else []:
            if not RunRecorder._looks_like_run_dir(run_dir):
                continue
            events_path = run_dir / "events.jsonl"
            run_path = run_dir / "run.json"
            newest = max(
                [
                    run_dir.stat().st_mtime,
                    events_path.stat().st_mtime if events_path.exists() else 0,
                    run_path.stat().st_mtime if run_path.exists() else 0,
                ]
            )
            candidates.append((newest, run_dir.name))
        if not candidates:
            return None
        return max(candidates)[1]

    def write_metadata(self, metadata: dict[str, Any], run_dir: Path | None = None) -> None:
        path = (run_dir or self.run_dir) / "run.json"
        path.write_text(json.dumps(metadata, indent=2, ensure_ascii=True), encoding="utf-8")

    def append(self, event_type: str, **fields: Any) -> dict[str, Any]:
        if event_type in TOOL_EVENTS:
            fields["provenance"] = tool_provenance({"type": event_type, **fields})
        event = {
            "ts": utc_now(),
            "t": time.time(),
            "type": event_type,
            **fields,
        }
        with self.events_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=True, default=str) + "\n")
        return event

    def append_temperature_sample(self, sample: dict[str, Any]) -> dict[str, Any]:
        normalized = normalize_temperature_sample(sample)
        if not normalized:
            return {"ok": False, "reason": "invalid_temperature_sample"}
        if (
            self._last_temperature_history_sample
            and temperature_sample_key(self._last_temperature_history_sample) == temperature_sample_key(normalized)
        ):
            return {"ok": True, "skipped": "duplicate"}
        if not self.temperature_history_path.exists():
            self._write_temperature_history_with_limit(self._new_temperature_history([normalized]))
        else:
            try:
                append_temperature_sample_to_file(self.temperature_history_path, normalized)
            except Exception:
                history = self.read_temperature_history()
                history["samples"] = [*(history.get("samples") or []), normalized]
                self._write_temperature_history_with_limit(history)
        self._last_temperature_history_sample = normalized
        self._temperature_history_cache = None
        if self.temperature_history_path.stat().st_size > TEMPERATURE_HISTORY_MAX_BYTES:
            history = self.read_temperature_history()
            self._write_temperature_history_with_limit(history)
        return {"ok": True, "path": str(self.temperature_history_path), "sample": normalized}

    def read_temperature_history(
        self,
        run_id: str | None = None,
        max_samples: int | None = None,
    ) -> dict[str, Any]:
        if run_id and run_id != self.run_id:
            run_dir = self.locate_run_dir(run_id)
            self._assert_safe_run_path(run_dir)
            path = run_dir / TEMPERATURE_HISTORY_FILENAME
            history = read_temperature_history_file(path, run_id)
        elif self._temperature_history_cache is not None:
            history = self._temperature_history_cache
        else:
            history = read_temperature_history_file(self.temperature_history_path, self.run_id)
            self._temperature_history_cache = history

        samples = list(history.get("samples") or [])
        stored_count = len(samples)
        if max_samples is not None and stored_count > max_samples:
            samples = simplify_temperature_samples(samples, max_samples)
        result = dict(history)
        result["samples"] = samples
        result["stored_sample_count"] = stored_count
        result["sample_count"] = len(samples)
        result["downsampled"] = len(samples) < stored_count
        result["path"] = TEMPERATURE_HISTORY_FILENAME
        return result

    def ensure_temperature_history_from_events(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        history = self.read_temperature_history()
        if history.get("samples"):
            return history
        samples = temperature_samples_from_events(events)
        if samples:
            self._write_temperature_history_with_limit(self._new_temperature_history(samples))
        return self.read_temperature_history()

    def _write_temperature_history_with_limit(self, history: dict[str, Any]) -> None:
        samples = compact_temperature_history_samples(history.get("samples") or [])
        history["samples"] = samples
        history.setdefault("schema_version", 1)
        history.setdefault("run_id", self.run_id)
        history.setdefault("created_at", utc_now())
        history["updated_at"] = utc_now()
        history["max_bytes"] = TEMPERATURE_HISTORY_MAX_BYTES
        encoded = encode_json_bytes(history)
        if len(encoded) > TEMPERATURE_HISTORY_MAX_BYTES:
            target_count = target_temperature_sample_count(samples, len(encoded))
            samples = simplify_temperature_samples(samples, target_count)
            history["samples"] = samples
            history["compacted_at"] = utc_now()
            history["compaction"] = {
                "reason": "max_bytes",
                "max_bytes": TEMPERATURE_HISTORY_MAX_BYTES,
                "target_bytes": TEMPERATURE_HISTORY_TARGET_BYTES,
            }
            encoded = encode_json_bytes(history)
            while len(encoded) > TEMPERATURE_HISTORY_MAX_BYTES and len(samples) > 1000:
                samples = simplify_temperature_samples(samples, max(1000, int(len(samples) * 0.75)))
                history["samples"] = samples
                encoded = encode_json_bytes(history)

        tmp_path = self.temperature_history_path.with_suffix(".tmp")
        tmp_path.write_bytes(encoded)
        tmp_path.replace(self.temperature_history_path)
        self._temperature_history_cache = history

    def _new_temperature_history(self, samples: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "run_id": self.run_id,
            "created_at": utc_now(),
            "updated_at": utc_now(),
            "max_bytes": TEMPERATURE_HISTORY_MAX_BYTES,
            "samples": samples,
        }

    def recent_events(self, limit: int = 80) -> list[dict[str, Any]]:
        if not self.events_path.exists():
            return []
        lines = self.events_path.read_text(encoding="utf-8").splitlines()
        events = []
        for line in lines[-limit:]:
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return events

    def events_for_run(self, run_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        run_dir = self.locate_run_dir(run_id)
        self._assert_safe_run_path(run_dir)
        events_path = run_dir / "events.jsonl"
        if not events_path.exists():
            return []
        lines = read_run_text(events_path).splitlines()
        if limit is not None:
            lines = lines[-limit:]
        events = []
        for line in lines:
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return events

    def timeline_photo_events_for_run(self, run_id: str) -> list[dict[str, Any]]:
        run_dir = self.locate_run_dir(run_id)
        self._assert_safe_run_path(run_dir)
        events_path = run_dir / "events.jsonl"
        if not events_path.exists():
            return []
        photos = []
        for line in read_run_text(events_path).splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") != "melting_curve_capture_photo":
                continue
            capture = event.get("capture")
            if not isinstance(capture, dict):
                continue
            photos.append({
                "type": "melting_curve_capture_photo",
                "t": event.get("t"),
                "ts": event.get("ts"),
                "tool": event.get("tool"),
                "capture": {key: capture.get(key) for key in (
                    "path", "absolute_path", "mime_type", "source", "channel", "droplet_id",
                ) if capture.get(key) is not None},
            })
        return photos

    def event_window_for_run(
        self,
        run_id: str,
        *,
        before_t: float | None = None,
        limit: int = 350,
        omit_types: set[str] | None = None,
        fast_tail: bool = False,
        include_initial_prompt: bool = False,
    ) -> dict[str, Any]:
        run_dir = self.locate_run_dir(run_id)
        self._assert_safe_run_path(run_dir)
        events_path = run_dir / "events.jsonl"
        if not events_path.exists():
            return {
                "events": [],
                "meta": {
                    "run_id": run_id,
                    "loaded_event_count": 0,
                    "total_event_count": 0,
                    "has_more": False,
                    "oldest_t": None,
                },
            }

        if fast_tail:
            safe_limit = max(1, min(2000, int(limit or 350)))
            events = []
            for line in reversed_run_lines(events_path):
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if not isinstance(event, dict) or event.get("type") in (omit_types or set()):
                    continue
                if before_t is not None:
                    try:
                        if float(event.get("t")) >= before_t:
                            continue
                    except (TypeError, ValueError):
                        continue
                events.append(event)
                if len(events) > safe_limit:
                    break
            has_more = len(events) > safe_limit
            events = list(reversed(events[:safe_limit]))
            return {"events": events, "meta": {
                "run_id": run_id, "loaded_event_count": len(events),
                "total_event_count": None, "has_more": has_more,
                "oldest_t": events[0].get("t") if events else None,
                "oldest_ts": events[0].get("ts") if events else None,
                "oldest_index": None,
            }}

        omit = set(omit_types or set())
        parsed: list[tuple[int, dict[str, Any]]] = []
        for index, line in enumerate(read_run_text(events_path).splitlines()):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") in omit:
                continue
            parsed.append((index, event))

        eligible: list[tuple[int, dict[str, Any]]] = []
        for index, event in parsed:
            event_time = event.get("t")
            if before_t is not None:
                try:
                    if float(event_time) >= float(before_t):
                        continue
                except (TypeError, ValueError):
                    continue
            eligible.append((index, event))

        safe_limit = max(1, min(2000, int(limit or 350)))
        window = eligible[-safe_limit:]
        if include_initial_prompt and window:
            initial = next(
                (
                    item
                    for item in parsed
                    if item[1].get("type") in {"agent_prompt", "agent_steer"}
                ),
                None,
            )
            if initial is None:
                initial = next(
                    (item for item in parsed if item[1].get("type") == "goal_set"),
                    None,
                )
            if initial is not None and initial[0] < window[0][0]:
                window = [initial, *window]
        events = [event for _, event in window]
        oldest_index = window[0][0] if window else None
        return {
            "events": events,
            "meta": {
                "run_id": run_id,
                "loaded_event_count": len(events),
                "total_event_count": len(parsed),
                "has_more": oldest_index is not None and any(index < oldest_index for index, _ in eligible),
                "oldest_t": events[0].get("t") if events else None,
                "oldest_ts": events[0].get("ts") if events else None,
                "oldest_index": oldest_index,
            },
        }

    def context_checkpoint_path(self, run_id: str | None = None) -> Path:
        run_dir = self.locate_run_dir(run_id or self.run_id)
        self._assert_safe_run_path(run_dir)
        return run_dir / "context_checkpoint.json"

    def read_context_checkpoint(self, run_id: str | None = None) -> dict[str, Any] | None:
        path = self.context_checkpoint_path(run_id)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
        return payload if isinstance(payload, dict) else None

    def write_context_checkpoint(self, checkpoint: dict[str, Any], run_id: str | None = None) -> None:
        path = self.context_checkpoint_path(run_id)
        path.write_text(json.dumps(checkpoint, indent=2, ensure_ascii=True, default=str), encoding="utf-8")

    def list_runs(self, *, cached: bool = False) -> list[dict[str, Any]]:
        if not cached:
            return self._scan_runs()
        # Status requests share a short-lived catalog. Only one worker may
        # refresh it; concurrent clients use the last completed snapshot.
        # Do not resolve roots here: Windows path resolution itself can block.
        key = tuple(str(root) for root in self.catalog_roots)
        entry = _RUN_LIST_CACHE.setdefault(key, {"rows": [], "updated": 0.0,
                                                  "lock": threading.Lock()})
        def snapshot():
            return [{**row, "active": row["run_id"] == self.run_id} for row in entry["rows"]]
        if time.monotonic() - entry["updated"] < 5.0:
            return snapshot()
        if not entry["lock"].acquire(blocking=False):
            return snapshot()
        try:
            if time.monotonic() - entry["updated"] >= 5.0:
                entry["rows"] = self._scan_runs()
                entry["updated"] = time.monotonic()
            return snapshot()
        finally:
            entry["lock"].release()

    def _scan_runs(self) -> list[dict[str, Any]]:
        runs = []
        directories = {path.name: path for root in reversed(self.catalog_roots)
                       if root.is_dir() for path in root.iterdir() if self._looks_like_run_dir(path)}
        for run_dir in sorted(directories.values(), key=lambda p: p.name, reverse=True):
            if not self._looks_like_run_dir(run_dir):
                continue
            try:
                runs.append(self.run_summary(run_dir))
            except Exception:
                continue
        return runs

    @staticmethod
    def _looks_like_run_dir(run_dir: Path) -> bool:
        """Recognize experiment directories without treating shared support data as runs."""
        if not run_dir.is_dir() or run_dir.name.startswith("."):
            return False
        return (run_dir / "run.json").is_file() or (run_dir / "events.jsonl").is_file()

    def run_summary(self, run_dir: Path) -> dict[str, Any]:
        run_id = run_dir.name
        events_path = run_dir / "events.jsonl"
        run_path = run_dir / "run.json"
        events_stat = events_path.stat() if events_path.exists() else None
        run_stat = run_path.stat() if run_path.exists() else None
        signature = (
            events_stat.st_mtime_ns if events_stat else 0,
            events_stat.st_size if events_stat else 0,
            run_stat.st_mtime_ns if run_stat else 0,
            run_stat.st_size if run_stat else 0,
        )
        cache_key = str(run_dir.resolve())
        cached = _RUN_SUMMARY_CACHE.get(cache_key)
        if cached and cached[0] == signature:
            return {**cached[1], "active": run_id == self.run_id}
        metadata = self.read_metadata(run_dir)
        event_count = 0
        last_event_at = metadata.get("created_at")
        preview = ""
        if events_path.exists():
            for line in read_run_text(events_path).splitlines():
                event_count += 1
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                last_event_at = event.get("ts") or last_event_at
                if event.get("type") == "agent_prompt":
                    preview = str(event.get("prompt") or "")
                elif event.get("type") == "agent_response":
                    preview = str(event.get("text") or event.get("error") or "")
        preview = clean_preview(preview)
        summary = {
            "run_id": run_id,
            "name": str(metadata.get("name") or ""),
            "active": run_id == self.run_id,
            "created_at": metadata.get("created_at"),
            "event_count": event_count,
            "last_event_at": last_event_at,
            "preview": preview,
            "run_type": str(metadata.get("run_type") or "experiment"),
            "tags": list(metadata.get("tags") or []),
            "ai_eval": metadata.get("ai_eval") if isinstance(metadata.get("ai_eval"), dict) else None,
        }
        _RUN_SUMMARY_CACHE[cache_key] = (signature, summary)
        return summary

    def delete_run(self, run_id: str, *, allow_active: bool = False) -> None:
        run_dir = self.locate_run_dir(run_id)
        self._assert_safe_run_path(run_dir)
        if run_id == self.run_id and not allow_active:
            raise ValueError("Cannot delete the active run.")
        if run_dir.exists():
            shutil.rmtree(run_dir)

    def delete_runs(self, run_ids: list[str], *, allow_active: bool = False) -> None:
        for run_id in run_ids:
            self.delete_run(run_id, allow_active=allow_active)

    def rename_run(self, run_id: str, name: str) -> None:
        run_dir = self.locate_run_dir(run_id)
        self._assert_safe_run_path(run_dir)
        if not run_dir.exists():
            raise FileNotFoundError(f"Run does not exist: {run_id}")
        metadata = self.read_metadata(run_dir)
        metadata.setdefault("run_id", run_id)
        metadata.setdefault("created_at", utc_now())
        metadata.setdefault("events_path", str(run_dir / "events.jsonl"))
        metadata["name"] = name.strip()
        self.write_metadata(metadata, run_dir)

    def open_run(self, run_id: str, remember_active: bool = True) -> "RunRecorder":
        recorder = RunRecorder(self.locate_run_dir(run_id).parent, run_id=run_id, remember_active=remember_active)
        recorder.catalog_roots = self.catalog_roots
        return recorder

    def locate_run_dir(self, run_id: str) -> Path:
        if not run_id or Path(run_id).name != run_id or run_id in {".", ".."}:
            raise ValueError("Invalid run path.")
        for root in self.catalog_roots:
            path = root / run_id
            self._assert_safe_run_path(path)
            if self._looks_like_run_dir(path):
                return path
        path = self.runs_dir / run_id
        self._assert_safe_run_path(path)
        return path

    def _assert_safe_run_path(self, path: Path) -> None:
        resolved = path.resolve()
        if not any(resolved == root.resolve() or root.resolve() in resolved.parents for root in self.catalog_roots):
            raise ValueError("Invalid run path.")


def count_lines(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for _ in path.open("r", encoding="utf-8"))


def clean_preview(value: str) -> str:
    return str(value or "").strip()


def read_temperature_history_file(path: Path, run_id: str) -> dict[str, Any]:
    if not path.exists():
        return {
            "schema_version": 1,
            "run_id": run_id,
            "created_at": utc_now(),
            "updated_at": None,
            "max_bytes": TEMPERATURE_HISTORY_MAX_BYTES,
            "samples": [],
        }
    payload: Any = {}
    # A legacy writer edited this file in place, so a reader could briefly see
    # the JSON between its closing bracket and the appended sample. Retry the
    # short transient instead of treating the history as empty.
    delays = (0.02, 0.05, 0.1, 0.2)
    for attempt in range(len(delays) + 1):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            break
        except (OSError, json.JSONDecodeError):
            if attempt == len(delays):
                break
            time.sleep(delays[attempt])
    if not isinstance(payload, dict):
        payload = {}
    samples = compact_temperature_history_samples(payload.get("samples") or [])
    return {
        "schema_version": int(payload.get("schema_version") or 1),
        "run_id": str(payload.get("run_id") or run_id),
        "created_at": payload.get("created_at") or utc_now(),
        "updated_at": payload.get("updated_at"),
        "compacted_at": payload.get("compacted_at"),
        "compaction": payload.get("compaction") if isinstance(payload.get("compaction"), dict) else None,
        "max_bytes": int(payload.get("max_bytes") or TEMPERATURE_HISTORY_MAX_BYTES),
        "samples": samples,
    }


def append_temperature_sample_to_file(path: Path, sample: dict[str, Any]) -> None:
    # Write a complete replacement so readers always observe either the old
    # valid document or the new valid document, never a partially appended one.
    delays = (0.02, 0.05, 0.1, 0.2)
    for attempt in range(len(delays) + 1):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Temperature history JSON must be an object.")
            samples = payload.get("samples")
            if not isinstance(samples, list):
                raise ValueError("Temperature history JSON has no samples array.")
            samples.append(sample)
            payload["updated_at"] = utc_now()
            encoded = json.dumps(payload, ensure_ascii=True, indent=2, default=str).encode("utf-8")
            tmp_path = path.with_suffix(".tmp")
            tmp_path.write_bytes(encoded)
            tmp_path.replace(path)
            return
        except (OSError, json.JSONDecodeError):
            if attempt == len(delays):
                raise
            time.sleep(delays[attempt])


def find_last_byte(path: Path, target: bytes) -> int | None:
    chunk_size = 4096
    with path.open("rb") as handle:
        handle.seek(0, 2)
        position = handle.tell()
        while position > 0:
            read_size = min(chunk_size, position)
            position -= read_size
            handle.seek(position)
            chunk = handle.read(read_size)
            index = chunk.rfind(target)
            if index >= 0:
                return position + index
    return None


def previous_non_whitespace_byte(path: Path, index: int) -> int | None:
    if index <= 0:
        return None
    with path.open("rb") as handle:
        position = index - 1
        while position >= 0:
            handle.seek(position)
            byte = handle.read(1)
            if byte not in {b" ", b"\n", b"\r", b"\t"}:
                return position
            position -= 1
    return None


def read_one_byte(path: Path, index: int) -> bytes:
    with path.open("rb") as handle:
        handle.seek(index)
        return handle.read(1)


def temperature_samples_from_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = canonical_routine_target_samples(events)
    for event in events or []:
        event_time = event_time_seconds(event)
        if event_time is None:
            continue
        for root in event_payload_roots(event):
            direct = direct_temperature_sample(root, event, event_time)
            if direct:
                samples.append(direct)
            samples.extend(generic_temperature_sample_list(root, event, event_time))
            samples.extend(routine_temperature_samples(root, event, event_time))
    return compact_temperature_history_samples(samples)


def canonical_routine_target_samples(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return one observed setpoint transition for each routine step.

    Background observers emit many snapshots for the same active step and a
    terminal status can repeat every completed result. Treating each copy as a
    new setpoint makes a monotonic melting curve appear to move backwards.
    """
    selected: dict[tuple[str, int], tuple[int, dict[str, Any]]] = {}

    def consider(
        event: dict[str, Any],
        root: dict[str, Any],
        step: dict[str, Any],
        fallback_index: int,
        observed_at: float,
        priority: int,
    ) -> None:
        target = first_number(
            step.get("target_c"),
            step.get("target_temperature"),
            step.get("target"),
            get_path(step, "set_result.actual_value"),
        )
        if not is_valid_temperature_target(target):
            return
        index_value = first_number(step.get("index"), fallback_index)
        if index_value is None:
            return
        step_index = int(index_value)
        routine_id = str(
            root.get("routine_id")
            or event.get("routine_id")
            or event.get("operation_id")
            or f"{event.get('tool') or event.get('source') or 'temperature_routine'}:{event.get('run_id') or ''}"
        )
        sample = {
            "t": observed_at,
            "target_c": target,
            "source": "temperature_routine",
            "ts": event.get("ts"),
            "routine_id": routine_id,
            "step_index": step_index,
        }
        key = (routine_id, step_index)
        previous = selected.get(key)
        if previous is None or priority > previous[0] or (
            priority == previous[0] and observed_at < float(previous[1]["t"])
        ):
            selected[key] = (priority, sample)

    for event in events or []:
        event_time = event_time_seconds(event)
        if event_time is None:
            continue
        for root in event_payload_roots(event):
            if not isinstance(root, dict):
                continue
            active_step = root.get("active_step")
            if isinstance(active_step, dict):
                elapsed = first_number(
                    get_path(root, "last_sample.elapsed_seconds"),
                    get_path(root, "last_sample.elapsed"),
                    0,
                ) or 0
                consider(
                    event,
                    root,
                    active_step,
                    int(first_number(root.get("current_step_index"), 0) or 0),
                    event_time - max(0.0, elapsed),
                    3,
                )

            results = root.get("results")
            if not isinstance(results, list):
                continue
            started_at = first_number(root.get("started_at"), get_path(root, "routine.started_at"))
            cursor = started_at
            for index, result in enumerate(results):
                if not isinstance(result, dict):
                    continue
                step_samples = result.get("samples") if isinstance(result.get("samples"), list) else []
                max_elapsed = max_temperature_sample_elapsed(step_samples)
                observed_at = cursor if cursor is not None else event_time - max_elapsed
                consider(event, root, result, index, observed_at, 2 if cursor is not None else 1)
                if cursor is not None:
                    hold = first_number(result.get("hold_seconds"), result.get("duration_seconds"), 0) or 0
                    cursor += max(max_elapsed, hold)

    return [item[1] for item in sorted(selected.values(), key=lambda item: float(item[1]["t"]))]


def routine_temperature_samples(root: Any, event: dict[str, Any], event_time: float) -> list[dict[str, Any]]:
    if not isinstance(root, dict):
        return []
    samples: list[dict[str, Any]] = []
    started_at = first_number(get_path(root, "started_at"), get_path(root, "routine.started_at"))
    results = get_path(root, "results")
    cursor = started_at if started_at is not None else None
    if isinstance(results, list):
        for index, result in enumerate(results):
            if not isinstance(result, dict):
                continue
            step_samples = result.get("samples") if isinstance(result.get("samples"), list) else []
            max_elapsed = max_temperature_sample_elapsed(step_samples)
            step_start = cursor if cursor is not None else event_time - max_elapsed
            target = first_number(
                result.get("target_c"),
                result.get("target_temperature"),
                result.get("target"),
                get_path(result, "set_result.actual_value"),
            )
            for step_sample in step_samples:
                if not isinstance(step_sample, dict):
                    continue
                measured = first_number(
                    step_sample.get("temperature_c"),
                    step_sample.get("temperature"),
                    step_sample.get("current_temperature"),
                    step_sample.get("current"),
                    step_sample.get("value"),
                )
                if not is_valid_temperature(measured):
                    continue
                elapsed = first_number(step_sample.get("elapsed_seconds"), step_sample.get("elapsed"), step_sample.get("time_seconds"))
                samples.append({
                    "t": step_start + elapsed if elapsed is not None else event_time,
                    "measured_c": measured,
                    "source": "temperature_routine",
                    "ts": event.get("ts"),
                })
            if cursor is not None:
                hold = first_number(result.get("hold_seconds"), result.get("duration_seconds"), 0) or 0
                cursor += max(max_elapsed, hold)

    active_step = get_path(root, "active_step")
    last_sample = get_path(root, "last_sample")
    if isinstance(active_step, dict):
        target = first_number(active_step.get("target_c"), active_step.get("target_temperature"), active_step.get("target"))
        elapsed = first_number(get_path(root, "last_sample.elapsed_seconds"), get_path(root, "last_sample.elapsed"), 0) or 0
        if isinstance(last_sample, dict):
            measured = first_number(
                last_sample.get("temperature_c"),
                last_sample.get("temperature"),
                last_sample.get("current_temperature"),
                last_sample.get("current"),
                last_sample.get("value"),
            )
            if is_valid_temperature(measured):
                samples.append({
                    "t": event_time,
                    "measured_c": measured,
                    "source": "temperature_routine",
                    "ts": event.get("ts"),
                })
    return samples


def generic_temperature_sample_list(root: Any, event: dict[str, Any], event_time: float) -> list[dict[str, Any]]:
    if not isinstance(root, dict):
        return []
    raw_samples = root.get("samples") or root.get("temperature_samples")
    if not isinstance(raw_samples, list) or not raw_samples:
        return []
    elapsed_values = [
        elapsed
        for sample in raw_samples
        if isinstance(sample, dict)
        for elapsed in [first_number(sample.get("elapsed_seconds"), sample.get("elapsed"), sample.get("time_seconds"))]
        if elapsed is not None
    ]
    start_time = event_time - max(elapsed_values) if elapsed_values else event_time
    samples: list[dict[str, Any]] = []
    for sample in raw_samples:
        if not isinstance(sample, dict):
            continue
        measured = first_number(
            sample.get("temperature_c"),
            sample.get("temperature"),
            sample.get("current_temperature"),
            sample.get("current"),
            sample.get("value"),
        )
        if not is_valid_temperature(measured):
            continue
        elapsed = first_number(sample.get("elapsed_seconds"), sample.get("elapsed"), sample.get("time_seconds"))
        samples.append({
            "t": start_time + elapsed if elapsed is not None else event_time,
            "measured_c": measured,
            "source": "event_samples",
            "ts": event.get("ts"),
        })
    return samples


def direct_temperature_sample(root: Any, event: dict[str, Any], event_time: float) -> dict[str, Any] | None:
    if not isinstance(root, dict):
        return None
    measured = first_number(
        get_path(root, "temperature.current"),
        get_path(root, "temperature.current_c"),
        get_path(root, "temperature.value"),
        get_path(root, "temperature.temperature"),
        get_path(root, "temperature.current_temperature"),
        root.get("current_temperature"),
        root.get("measured_temperature"),
        root.get("temperature_c"),
        root.get("measured_c"),
        root.get("current_c"),
        root.get("current"),
    )
    target = first_number(
        get_path(root, "temperature.target"),
        get_path(root, "temperature.tarjet"),
        get_path(root, "temperature.target_c"),
        get_path(root, "temperature.tarjet_c"),
        get_path(root, "temperature.target_temperature"),
        get_path(root, "temperature.tarjet_temperature"),
        get_path(root, "temperature.setpoint"),
        get_path(root, "temperature.setpoint_c"),
        root.get("target_c"),
        root.get("tarjet_c"),
        root.get("target_temperature"),
        root.get("tarjet_temperature"),
        root.get("target"),
        root.get("tarjet"),
        root.get("setpoint"),
    )
    if not is_valid_temperature(measured) and not is_valid_temperature_target(target):
        return None
    sample: dict[str, Any] = {
        "t": event_time,
        "source": str(root.get("source") or event.get("tool") or event.get("type") or "event"),
        "ts": event.get("ts"),
    }
    if is_valid_temperature(measured):
        sample["measured_c"] = measured
    if target is not None:
        sample["target_c"] = target
    return sample


def max_temperature_sample_elapsed(samples: Any) -> float:
    if not isinstance(samples, list):
        return 0.0
    values = [
        elapsed
        for sample in samples
        if isinstance(sample, dict)
        for elapsed in [first_number(sample.get("elapsed_seconds"), sample.get("elapsed"), sample.get("time_seconds"))]
        if elapsed is not None
    ]
    return max(values) if values else 0.0


def event_payload_roots(event: dict[str, Any]) -> list[Any]:
    roots: list[Any] = []

    def push(value: Any) -> None:
        if isinstance(value, dict):
            roots.append(value)

    push(event)
    push(event.get("arguments"))
    push(event.get("state"))
    result = event.get("result")
    push(result)
    push(get_path(result, "structuredContent"))
    push(get_path(result, "structuredContent.result"))
    push(get_path(result, "result"))
    content = result.get("content") if isinstance(result, dict) else None
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            push(part.get("structuredContent"))
            parsed = parse_json_maybe(part.get("text"))
            push(parsed)
    return roots


def event_time_seconds(event: dict[str, Any]) -> float | None:
    value = number_or_none(event.get("t"))
    if value is not None:
        return value
    text = event.get("ts")
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse_json_maybe(text: Any) -> Any:
    if not isinstance(text, str):
        return None
    value = text.strip()
    if not value or value[0] not in "[{" or len(value) > 200000:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def get_path(root: Any, path: str) -> Any:
    current = root
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def normalize_temperature_sample(sample: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(sample, dict):
        return None
    t = number_or_none(sample.get("t"))
    if t is None:
        return None
    measured = first_number(
        sample.get("measured_c"),
        sample.get("temperature_c"),
        sample.get("current_c"),
        sample.get("current"),
    )
    target = first_number(
        sample.get("target_c"),
        sample.get("tarjet_c"),
        sample.get("target_temperature"),
        sample.get("tarjet_temperature"),
    )
    if not is_valid_temperature(measured) and not is_valid_temperature_target(target):
        return None
    normalized: dict[str, Any] = {"t": round(t, 3)}
    if sample.get("ts"):
        normalized["ts"] = str(sample.get("ts"))
    if is_valid_temperature(measured):
        normalized["measured_c"] = round(float(measured), 4)
    if is_valid_temperature_target(target):
        normalized["target_c"] = round(float(target), 4)
    source = str(sample.get("source") or "").strip()
    if source:
        normalized["source"] = source[:64]
    state_updated_at = str(sample.get("state_updated_at") or "").strip()
    if state_updated_at:
        normalized["state_updated_at"] = state_updated_at
    routine_id = str(sample.get("routine_id") or "").strip()
    if routine_id:
        normalized["routine_id"] = routine_id[:160]
    step_index = number_or_none(sample.get("step_index"))
    if step_index is not None:
        normalized["step_index"] = int(step_index)
    return normalized


def compact_temperature_history_samples(samples: list[Any]) -> list[dict[str, Any]]:
    normalized = [item for item in (normalize_temperature_sample(sample) for sample in samples) if item]
    normalized.sort(key=lambda item: float(item["t"]))
    compacted: list[dict[str, Any]] = []
    last_key: tuple[int, str, str] | None = None
    for sample in normalized:
        measured = sample.get("measured_c")
        target = sample.get("target_c")
        key = (
            int(round(float(sample["t"]) * 1000)),
            "" if measured is None else f"{float(measured):.4f}",
            "" if target is None else f"{float(target):.4f}",
        )
        if key == last_key:
            continue
        last_key = key
        compacted.append(sample)
    return compacted


def simplify_temperature_samples(samples: list[dict[str, Any]], max_samples: int) -> list[dict[str, Any]]:
    compacted = compact_temperature_history_samples(samples)
    max_samples = max(10, int(max_samples))
    if len(compacted) <= max_samples:
        return compacted

    keep_recent = min(2500, max(200, max_samples // 8))
    recent = compacted[-keep_recent:]
    older = compacted[:-keep_recent]
    target_changes = temperature_target_change_samples(older)
    target_keys = {temperature_sample_key(sample) for sample in target_changes}
    available = max(100, max_samples - len(recent) - len(target_changes))
    bucket_count = max(1, available // 3)
    measured = bucket_extrema_samples(
        [sample for sample in older if temperature_sample_key(sample) not in target_keys],
        bucket_count,
    )
    merged = compact_temperature_history_samples([*target_changes, *measured, *recent])
    if len(merged) <= max_samples:
        return merged
    return compact_temperature_history_samples([merged[0], *evenly_spaced_samples(merged[1:-1], max_samples - 2), merged[-1]])


def temperature_target_change_samples(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    last: float | None = None
    for sample in samples:
        target = number_or_none(sample.get("target_c"))
        if not is_valid_temperature_target(target):
            continue
        if last is None or abs(target - last) > 0.02:
            changes.append(sample)
            last = target
    return changes


def bucket_extrema_samples(samples: list[dict[str, Any]], bucket_count: int) -> list[dict[str, Any]]:
    if not samples or bucket_count <= 0:
        return []
    if len(samples) <= bucket_count * 3:
        return samples
    start = float(samples[0]["t"])
    end = float(samples[-1]["t"])
    duration = max(0.001, end - start)
    buckets: list[list[dict[str, Any]]] = [[] for _ in range(bucket_count)]
    for sample in samples:
        index = min(bucket_count - 1, int(((float(sample["t"]) - start) / duration) * bucket_count))
        buckets[index].append(sample)
    result: list[dict[str, Any]] = []
    for bucket in buckets:
        if not bucket:
            continue
        measured = [sample for sample in bucket if number_or_none(sample.get("measured_c")) is not None]
        if not measured:
            result.append(bucket[0])
            continue
        choices = [
            measured[0],
            min(measured, key=lambda item: float(item.get("measured_c"))),
            max(measured, key=lambda item: float(item.get("measured_c"))),
            measured[-1],
        ]
        result.extend(compact_temperature_history_samples(choices))
    return result


def evenly_spaced_samples(samples: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    if count <= 0:
        return []
    if len(samples) <= count:
        return samples
    if count == 1:
        return [samples[len(samples) // 2]]
    last = len(samples) - 1
    return [samples[round(index * last / (count - 1))] for index in range(count)]


def target_temperature_sample_count(samples: list[dict[str, Any]], encoded_size: int) -> int:
    if not samples or encoded_size <= 0:
        return 1000
    bytes_per_sample = max(1.0, encoded_size / max(1, len(samples)))
    return max(1000, int(TEMPERATURE_HISTORY_TARGET_BYTES / bytes_per_sample))


def temperature_sample_key(sample: dict[str, Any]) -> tuple[int, str, str]:
    measured = sample.get("measured_c")
    target = sample.get("target_c")
    return (
        int(round(float(sample.get("t") or 0) * 1000)),
        "" if measured is None else f"{float(measured):.4f}",
        "" if target is None else f"{float(target):.4f}",
    )


def encode_json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), default=str).encode("utf-8")


def first_number(*values: Any) -> float | None:
    for value in values:
        number = number_or_none(value)
        if number is not None:
            return number
    return None


def number_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    return number


def is_valid_temperature(value: Any) -> bool:
    number = number_or_none(value)
    if number is None:
        return False
    if is_missing_temperature_sentinel(number):
        return False
    return -50 < number < 180


def is_valid_temperature_target(value: Any) -> bool:
    number = number_or_none(value)
    if number is None:
        return False
    if is_missing_temperature_sentinel(number):
        return False
    return -50 < number < 180


def is_missing_temperature_sentinel(value: Any) -> bool:
    number = number_or_none(value)
    if number is None:
        return False
    return abs(number) < 1e-9 or abs(number + 1) < 1e-9
