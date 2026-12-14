<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/droplets-mark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/droplets-mark-light.svg">
    <img src="docs/assets/droplets-mark-light.svg" alt="DropLogic logo" width="120">
  </picture>
</p>

<h1 align="center">DropLogic Harness</h1>

<p align="center">
  <strong>A browser interface for the <a href="https://github.com/franxi2953/DropLogic/tree/main">DropLogic MCP server</a>.</strong>
</p>

<p align="center">
  <a href="https://franxi2953.github.io/droplogic-harness/"><img alt="Documentation" src="https://img.shields.io/badge/docs-guide-0969da?style=flat-square&amp;labelColor=111111"></a>
  <img alt="Version" src="https://img.shields.io/badge/version-v1.0.0-2da44e?style=flat-square&amp;labelColor=111111">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-d29922?style=flat-square&amp;labelColor=111111"></a>
  <img alt="Python 3.13" src="https://img.shields.io/badge/python-3.13-3776ab?style=flat-square&amp;labelColor=111111">
  <img alt="Platforms" src="https://img.shields.io/badge/os-Windows%20%7C%20Linux%20%7C%20WSL-0078d4?style=flat-square&amp;labelColor=111111">
</p>

<p align="center">
  <a href="https://www.occhipintigroup.com/"><img src="docs/assets/logos/occhipinti.png" alt="Occhipinti Group" width="160"></a>
  &nbsp;
  <a href="https://www.dimichelelab.org/"><img src="docs/assets/logos/dimichele.png" alt="Di Michele Lab" width="145"></a>
</p>

<p align="center">
  <a href="https://franxi2953.github.io/droplogic-harness/">Documentation</a>
  · <a href="docs/getting-started/installation.md">Installation</a>
  · <a href="docs/getting-started/visual-user-guide.md">Interface</a>
  · <a href="docs/model-context/visual-context.md">Context Construction</a>
  · <a href="docs/getting-started/results-analysis.md">Results Analysis</a>
</p>

DropLogic Harness is a local browser console for [DropLogic](https://github.com/franxi2953/DropLogic/tree/main) experiments. An operator can watch BoxMini state and live images, inspect MCP tool calls, and follow the timeline of a run. An optional model can use those tools through the same backend. Runs store events, configuration-dependent model context, captures and reports on the operator's machine.

## Install and start

Use Python 3.13. Clone the [DropLogic library](https://github.com/franxi2953/DropLogic/tree/main) next to this repository and activate a Python environment. From the Harness folder, install both:

```bash
python -m pip install -e "../DropLogic[agent]"
python -m pip install -r requirements.txt
```

Copy `config.example.toml` to `config.toml` if you do not already have one. The default MCP settings use this Python environment and the sibling [DropLogic checkout](https://github.com/franxi2953/DropLogic/tree/main); no path editing is needed.

```bash
python backend/server.py --config config.toml
```

Open <http://127.0.0.1:8787> and select **Laboratory → Start MCP**. Physical hardware also needs its [native runtime and drivers](https://github.com/franxi2953/DropLogic/blob/main/docs/installation.en.md). **Ctrl+C** stops the Harness and its MCP process.

[Installation and first steps](docs/getting-started/installation.md) covers environment creation, starting the interface and optional custom MCP settings.

## How the pieces fit together

| Component | Role |
| --- | --- |
| `frontend/` | Browser interface for control, conversation history, run artifacts and context inspection. The Python server serves the checked-in assets. |
| `backend/server.py` | HTTP on 8787, command WebSocket on 8788 and live scene/frame WebSocket on 8789 with the default configuration. |
| `backend/mcp_client.py` | Manages the stdio connection to the separate [DropLogic MCP](https://github.com/franxi2953/DropLogic/tree/main) process. Hardware control requires the [DropLogic library](https://github.com/franxi2953/DropLogic/tree/main), device configuration and drivers. |
| `backend/mcp_proxy.py` | Alternative entry point for an external MCP client that needs a recorded [DropLogic](https://github.com/franxi2953/DropLogic/tree/main) session. |
| `researcher/` | Optional Docker service for analysis of recorded results. It has its own configuration, model credentials and workspace. |

The run's `events.jsonl` records tool calls and results. The same run directory can also contain images, model requests and reports. Treat these as private experiment data. [Output paths](docs/getting-started/output-paths.md) · [Visual user guide](docs/getting-started/visual-user-guide.md)

## Guides

- Configure output directories, model profiles and optional services. [Configuration](docs/getting-started/configuration.md) · [Model selection](docs/getting-started/configuration.md#model-profiles)
- Navigate the timeline and conversations, or analyze a completed run in Docker. [Visual user guide](docs/getting-started/visual-user-guide.md) · [Results Analysis](docs/getting-started/results-analysis.md)
- Inspect how context is built, compacted and reused. [Context construction](docs/model-context/context-construction.md) · [Context compaction](docs/model-context/context-compaction.md) · [Prompt caching](docs/model-context/prompt-caching.md)

## Documentation site

The [documentation home](docs/index.md) links the setup, visual guides, model context and run analysis references. Preview the MkDocs Material site independently of the dashboard:

```bash
python3 -m venv .venv-docs
source .venv-docs/bin/activate
python -m pip install -r requirements-docs.txt
python -m mkdocs serve
```

Open <http://127.0.0.1:8000>. In Windows PowerShell, create the environment with `py -3.13 -m venv .venv-docs`, then use `.\.venv-docs\Scripts\python.exe` for the pip and MkDocs commands. Run `python -m mkdocs build --strict --site-dir /tmp/harness-docs-preview` for a static build outside the repository; on Windows, use `--site-dir "$env:TEMP/harness-docs-preview"`.

The **Documentation** GitHub Actions workflow runs only from **Run workflow**. Its default builds and checks the site without deploying. After configuring GitHub Pages to use **GitHub Actions**, a maintainer can explicitly select **Publish to GitHub Pages** in a manual run. Deployment uses the `github-pages` environment and its configured protection rules. No push or pull request triggers deployment.

Contributions use synthetic fixtures. Before sharing an issue, patch or release, check it for local paths, credentials and experiment data. [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

Released under the [MIT License](LICENSE).
