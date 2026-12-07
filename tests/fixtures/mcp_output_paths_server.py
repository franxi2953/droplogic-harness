"""Real stdio transport and DropLogic output routing, with no hardware access."""
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from droplogic.mcp.runtime import DropLogicMCPRuntime
from droplogic.output_paths import get_output_paths, output_path, runtime_state_path
from droplogic.utils.logging_config import setup_droplogic_logger

server = FastMCP("output-path-integration")
runtime = object.__new__(DropLogicMCPRuntime)
runtime._snapshots_dir_explicit = False


@server.tool()
def configure_run_output(captures: str, logs: str) -> dict:
    return runtime.configure_run_output(captures, logs)


@server.tool()
def capture_sample(label: str) -> dict:
    path = output_path("captures", label + ".txt", create_parent=True)
    path.write_text(label)
    setup_droplogic_logger("droplogic.output.integration", console_output=False).info(label)
    print(label, file=sys.stderr, flush=True)
    return {
        "paths": {key: str(value) for key, value in get_output_paths().items()},
        "capture": str(path),
        "recovery": runtime_state_path(Path.cwd() / "config.json"),
    }


if __name__ == "__main__":
    server.run(transport="stdio")
