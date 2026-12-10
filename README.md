<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/droplets-mark-dark.svg">
    <img src="docs/assets/droplets-mark-light.svg" alt="DropLogic" width="100">
  </picture>
</p>

# DropLogic Harness

DropLogic Harness is a local browser console for DropLogic experiments. An operator can watch BoxMini state and live images, inspect MCP tool calls, and follow the timeline of a run. An optional model can use those tools through the same backend. Runs store events, configuration-dependent model context, captures and reports on the operator's machine.

## Open the dashboard

From a fresh checkout, create a Python 3.13 virtual environment. On WSL or Linux, run the following in the repository root.

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n config.example.toml config.toml
python backend/server.py --config config.toml
```

Open <http://127.0.0.1:8787>. You can explore the interface with MCP stopped and the provider credentials empty. The dashboard writes a local run when it starts. Press Ctrl+C in the terminal to stop it. The installation guide includes PowerShell commands, instructions for choosing a scratch data directory and the optional DropLogic and Docker integrations. [Installation and first run](docs/installation.md)

## How the pieces fit together

| Component | Role |
| --- | --- |
| `frontend/` | Browser interface for control, conversation history, run artifacts and context inspection. The Python server serves the checked-in assets. |
| `backend/server.py` | HTTP on 8787, command WebSocket on 8788 and live scene/frame WebSocket on 8789 with the default configuration. |
| `backend/mcp_client.py` | Manages the stdio connection to the separate DropLogic MCP process. Hardware control requires the DropLogic library, device configuration and drivers. |
| `backend/mcp_proxy.py` | Alternative entry point for an external MCP client that needs a recorded DropLogic session. |
| `researcher/` | Optional Docker service for analysis of recorded results. It has its own configuration, model credentials and workspace. |

The run's `events.jsonl` records tool calls and results. The same run directory can also contain images, model requests and reports. Treat these as private experiment data. [Output paths](docs/output-paths.md) · [Run reports](docs/reporting.md)

## Guides

- Configure output directories, model profiles and optional services. [Configuration](docs/configuration.md) · [Model selection](docs/provider-model-selection.md)
- Navigate the timeline and conversations, or analyze a completed run in Docker. [Navigation](docs/harness-navigation.md) · [Results Analysis](docs/results-analysis.md)
- Inspect how model context is built, budgeted and transferred. [Context contract](docs/model-context-contract.md) · [Context budget](docs/model-context-budget.md) · [Model handoff](docs/context-import-and-model-handoff.md)

Contributions use synthetic fixtures. Before sharing an issue, patch or release, check it for local paths, credentials and experiment data. [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Preparing a release](docs/publication.md)

Released under the [MIT License](LICENSE).
