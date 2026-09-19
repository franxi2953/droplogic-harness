"""Read complete capture artifacts independently of compact agent summaries."""
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=256)
def _read_manifest(path: str, mtime_ns: int, size: int) -> tuple:
    with Path(path).open(encoding="utf-8") as handle:
        payload = json.load(handle)
    captures = []
    if payload.get("path"):
        captures.append(payload)
    for droplet in payload.get("captures") or []:
        if not isinstance(droplet, dict):
            continue
        for capture in droplet.get("captures") or []:
            if isinstance(capture, dict) and capture.get("path"):
                captures.append({**capture, "droplet_id": droplet.get("droplet_id")})
    return tuple(captures)


def read_capture_manifest(path: str) -> tuple:
    if not path:
        return ()
    file = Path(path)
    stat = file.stat()
    return _read_manifest(str(file), stat.st_mtime_ns, stat.st_size)
