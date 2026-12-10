"""Resolve the launcher's active-run log directory without starting hardware."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import load_config
from backend.recorder import RunRecorder


def main():
    config = load_config()
    if config.unified_output:
        recorder = RunRecorder.open_latest_or_create(Path(config.runs_dir))
        directory = recorder.run_dir / "logs"
    else:
        directory = Path(config.logs_dir or config.runs_dir)
    print(directory.resolve())


if __name__ == "__main__":
    main()
