# Installation and first steps

DropLogic Harness is the browser interface for the [DropLogic MCP server](https://github.com/franxi2953/DropLogic/tree/main). Use Python 3.13. Run both on the operating system that can access your hardware and its drivers.

## 1. Install [DropLogic](https://github.com/franxi2953/DropLogic/tree/main)

Clone the repositories side by side. If you already have them, use your existing checkouts.

```bash
git clone https://github.com/franxi2953/DropLogic.git DropLogic
git clone https://github.com/franxi2953/droplogic-harness.git droplogic-harness
cd droplogic-harness
```

Create and activate a Python environment:

**Linux / WSL (Bash)**

```bash
python3.13 -m venv .venv
source .venv/bin/activate
```

**Windows (PowerShell)**

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

In Fish, use `source .venv/bin/activate.fish` to activate it.

Install the [library and MCP dependencies](https://github.com/franxi2953/DropLogic/tree/main) in that environment:

```bash
python -m pip install -e "../DropLogic[agent]"
```

For physical hardware, follow the [runtime and driver installation guide](https://github.com/franxi2953/DropLogic/blob/main/docs/installation.en.md). Python package installation does not install device drivers.

## 2. Install the Harness

In the same terminal and environment:

```bash
python -m pip install -r requirements.txt
```

Copy `config.example.toml` to `config.toml` if you do not already have one. **Leave the MCP settings unchanged.** The defaults use this Python environment and the sibling [DropLogic checkout](https://github.com/franxi2953/DropLogic/tree/main).

## 3. Start

```bash
python backend/server.py --config config.toml
```

Open <http://127.0.0.1:8787>, then select **Laboratory → Start MCP**. Check **Runtime Status** before initializing or controlling hardware. See the [visual user guide](visual-user-guide.md) for the interface controls.

Keep the terminal open. **Ctrl+C** stops the Harness and its MCP process. Use the same command to start it again.

??? note "Additional note: custom MCP locations and configuration"

    The default checkout names are `DropLogic` and `droplogic`, next to the Harness folder. For another location, set `DROPLOGIC_REPO` to its absolute path before starting the Harness.

    The [MCP server](https://github.com/franxi2953/DropLogic/tree/main) reads `config.json` in that checkout by default. To select another hardware configuration, change the filename after `--config` in `[mcp].args` in your private `config.toml`. Use an absolute path if the file is outside that checkout. This is the hardware configuration, separate from the Harness TOML.

    To use another Python environment, set `[mcp].command` to its Python executable. For example:

    ```toml
    [mcp]
    command = "/path/to/another/environment/bin/python"
    args = ["-m", "droplogic.mcp.server", "--transport", "stdio", "--allow-real-hardware", "--config", "/path/to/hardware-config.json"]
    ```

    On Windows, a literal TOML string preserves backslashes: `command = 'C:\path\to\environment\Scripts\python.exe'`.

    The default MCP arguments allow real hardware. Check the hardware configuration before using its controls. WSL needs access to the device and Linux drivers; Windows-only drivers require Windows Python.

## Optional setup

- **Model access:** choose a model and provide its credentials. [Model selection](../getting-started/configuration.md#model-profiles).
- **Output folders and ports:** change them in your private `config.toml`. [Configuration](configuration.md) · [Output paths](output-paths.md).
- **Results Analysis:** configure `[researcher]`, make Docker available, then run `python scripts/start_researcher.py`. It starts the separate analysis service. [Results Analysis](../getting-started/results-analysis.md).
- **External MCP clients:** use `backend/mcp_proxy.py` instead of a simultaneous `server.py` process. [Configuration](configuration.md).
