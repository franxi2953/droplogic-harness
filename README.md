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

Open <http://127.0.0.1:8787>. You can explore the interface with MCP stopped and the provider credentials empty. The dashboard writes a local run when it starts. Press Ctrl+C in the terminal to stop it. The installation guide includes PowerShell commands, instructions for choosing a scratch data directory and the optional DropLogic and Docker integrations. [Installation and first run](docs/getting-started/installation.md)

## How the pieces fit together

| Component | Role |
| --- | --- |
| `frontend/` | Browser interface for control, conversation history, run artifacts and context inspection. The Python server serves the checked-in assets. |
| `backend/server.py` | HTTP on 8787, command WebSocket on 8788 and live scene/frame WebSocket on 8789 with the default configuration. |
| `backend/mcp_client.py` | Manages the stdio connection to the separate DropLogic MCP process. Hardware control requires the DropLogic library, device configuration and drivers. |
| `backend/mcp_proxy.py` | Alternative entry point for an external MCP client that needs a recorded DropLogic session. |
| `researcher/` | Optional Docker service for analysis of recorded results. It has its own configuration, model credentials and workspace. |

The run's `events.jsonl` records tool calls and results. The same run directory can also contain images, model requests and reports. Treat these as private experiment data. [Output paths](docs/getting-started/output-paths.md) · [Run reports](docs/runs-and-analysis/reporting.md)

## Guides

- Configure output directories, model profiles and optional services. [Configuration](docs/getting-started/configuration.md) · [Model selection](docs/providers-and-caching/provider-model-selection.md)
- Navigate the timeline and conversations, or analyze a completed run in Docker. [Navigation](docs/getting-started/harness-navigation.md) · [Results Analysis](docs/runs-and-analysis/results-analysis.md)
- Inspect how model context is built, budgeted and transferred. [Context contract](docs/model-context/model-context-contract.md) · [Context budget](docs/model-context/model-context-budget.md) · [Model handoff](docs/model-context/context-import-and-model-handoff.md)

## Documentation site

The [documentation home](docs/index.md) links the setup, visual guides, model context and run analysis references. Preview the MkDocs Material site independently of the dashboard:

```bash
python3 -m venv .venv-docs
source .venv-docs/bin/activate
python -m pip install -r requirements-docs.txt
python -m mkdocs serve
```

Open <http://127.0.0.1:8000>. In Windows PowerShell, create the environment with `py -3.13 -m venv .venv-docs`, then use `.\.venv-docs\Scripts\python.exe` for the pip and MkDocs commands. Run `python scripts/check_documentation.py --build --site-dir /tmp/harness-docs-preview` to check source coverage, build strictly and audit local links, anchors and assets; on Windows, use `--site-dir "$env:TEMP/harness-docs-preview"`.

Reader documentation lives once under `docs/`, in folders matching the site navigation. See [documentation maintenance](docs/maintenance/documentation.md) for adding pages, checking external Markdown and distinguishing runtime instructions.

The **Documentation** GitHub Actions workflow runs only from **Run workflow**. Its default builds and checks the site without deploying. After configuring GitHub Pages to use **GitHub Actions**, a maintainer can explicitly select **Publish to GitHub Pages** in a manual run. Deployment uses the `github-pages` environment and its configured protection rules. No push or pull request triggers deployment.

Contributions use synthetic fixtures. Before sharing an issue, patch or release, check it for local paths, credentials and experiment data. [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Preparing a release](docs/maintenance/publication.md)

Released under the [MIT License](LICENSE).
