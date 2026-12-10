"""Default host-side locations for experiment data."""
from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_documents_path


def data_root() -> Path:
    configured = os.environ.get("DROPLOGIC_DATA_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    try:
        documents = user_documents_path()
    except RuntimeError:
        documents = Path.cwd() / "Documents"
    return documents / "DropLogic"


def experiment_dir(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / run_id


def run_capture_dir(runs_dir: Path, run_id: str) -> Path:
    return experiment_dir(runs_dir, run_id) / "captures"


def run_log_dir(runs_dir: Path, run_id: str) -> Path:
    return experiment_dir(runs_dir, run_id) / "logs"
