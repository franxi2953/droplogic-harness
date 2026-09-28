"""Default host-side locations for experiment data."""
from __future__ import annotations

import os
from pathlib import Path


def data_root() -> Path:
    configured = os.environ.get("DROPLOGIC_DATA_ROOT")
    return Path(configured).expanduser().resolve() if configured else Path.home() / "Documents" / "DropLogic"


def experiment_dir(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / run_id


def run_capture_dir(runs_dir: Path, run_id: str) -> Path:
    return experiment_dir(runs_dir, run_id) / "captures"


def run_log_dir(runs_dir: Path, run_id: str) -> Path:
    return experiment_dir(runs_dir, run_id) / "logs"
