# Installation and first run

The dashboard can run on its own with Python 3.13. Its HTTP server serves the checked-in frontend, so previewing it does not require a JavaScript build, Docker, an API key or a BoxMini. Run commands from the repository root.

## WSL and Linux

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n config.example.toml config.toml
```

If Python cannot create the virtual environment, install the venv component for that Python interpreter.

## Windows PowerShell

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path config.toml)) { Copy-Item config.example.toml config.toml }
```

## First local run

Keep the listener on `127.0.0.1` and the model credentials empty. In a new installation, the default output root is the system Documents folder under `DropLogic`. If you want a disposable preview, point the existing `[paths]` table's `root` setting at an empty user-owned directory outside this repository. Set `enabled = false` in the existing `[researcher]`, `[speech]` and `[protocol_webhook]` tables for a dashboard-only session.

On WSL or Linux, start the server using the activated environment.

```bash
python backend/server.py --config config.toml
```

On Windows, use the virtual environment's interpreter.

```powershell
.\.venv\Scripts\python.exe backend\server.py --config config.toml
```

Open <http://127.0.0.1:8787> in the host browser. A fresh run should appear, with MCP stopped. Leave **Start MCP**, model chat and calibration unused during this preview. An independent HTTP check from another terminal is `curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8787/` (in PowerShell, use `(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8787/).StatusCode`). Expect 200. The main and live WebSocket listeners use the next two ports. If any port is occupied by another service, set the root-level `port` in the TOML to the first of three free consecutive ports and open that address. Stop the foreground server with Ctrl+C.

## Optional integrations

- **DropLogic MCP.** Obtain the matching DropLogic source and its required device drivers for the operating system that controls the hardware. A typical layout places `DropLogic/` next to `droplogic-harness/`. Install the library into the MCP interpreter, for example `python -m pip install -e "../DropLogic[agent]"`. Set `DROPLOGIC_REPO` when using another location. Review the private `[mcp]` command, arguments, working directory and device configuration before starting it. Use the platform that has the device drivers for a live experiment.
- **Stdio proxy.** Configure an external MCP client to run the virtual environment's Python with the absolute path to `backend/mcp_proxy.py` and `--config` followed by the absolute path to your private configuration. The proxy runs the dashboard listeners and starts DropLogic MCP. Stop the standalone dashboard before using those same ports.
- **Results Analysis.** The optional service requires Docker with Linux containers and a supported model profile for inference. On Windows `.\start.ps1 -Open` uses the **py -3.13** interpreter and attempts to start the researcher before serving the dashboard. For that launcher, install dependencies into the interpreter selected by `py -3.13`. The direct server command above works with an isolated virtual environment. [Results Analysis](../runs-and-analysis/results-analysis.md)
