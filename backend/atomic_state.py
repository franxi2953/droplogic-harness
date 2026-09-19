"""Small atomic state writes resilient to transient Windows sharing locks."""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path


def write_atomic_text(path: Path, text: str) -> None:
    # Never share a .tmp filename between writers. Close before replace: an
    # open source handle can itself prevent replacement on Windows.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f"{path.name}.", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        delays = (0.02, 0.05, 0.1, 0.2)
        for attempt in range(len(delays) + 1):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                # AV/indexers/readers can briefly deny delete-sharing. Keep
                # the previous JSON intact; never unlink it as a workaround.
                if attempt == len(delays):
                    raise
                time.sleep(delays[attempt])
    finally:
        if temporary is not None and temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                # Preserve the original error if Windows also locks cleanup.
                pass
