# Visual user guide

Start with the local dashboard, find an experiment, and inspect its records. When analysis is configured, use **Results Analysis** to ask Core Researcher about saved measurements and collect its figures, tables and reports. The English control labels below match the application.

The diagrams use invented experiment names and files. They are **illustrations, not screenshots or live controls**; clicking them only explains the interface. No private run data, credentials or camera images are included.

## 1. Open a local dashboard

The dashboard needs **Python 3.13**, a virtual environment and the packages in `requirements.txt` (`httpx`, `jsonschema`, `mcp`, `platformdirs`, `websockets`). The checked-in frontend is served directly: no Node build, Docker, model API key or hardware is needed for this first preview. Work from the repository root.

### WSL or Linux

In WSL, use a Linux terminal and a Linux virtual environment, even when the checkout is under `/mnt/c/`. Do not reuse a Windows `.venv` in WSL (or the reverse).

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n config.example.toml config.toml
```

If `venv` is missing, install the venv package for that Python interpreter. Before launching, make the preview configuration changes below.

### Windows PowerShell

Use the Python launcher with Python 3.13 installed. Activation is optional when you address the interpreter explicitly:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path config.toml)) { Copy-Item config.example.toml config.toml }
```

### Choose a scratch output folder, then start

Edit the **existing** tables in your private `config.toml`; do not append duplicate TOML tables. Keep root-level `host = "127.0.0.1"` and `port = 8787` before the tables. For this preview:

| Existing table | Setting | Purpose |
| --- | --- | --- |
| `[paths]` | `root = '~/DropLogic-preview'` on Linux/WSL, or `root = 'C:\Users\YOUR_NAME\DropLogic-preview'` on Windows | Use an empty user-owned folder outside the checkout. Replace `YOUR_NAME`. |
| `[researcher]` | `enabled = false` | Avoid the optional analysis service. |
| `[speech]` | `enabled = false` | Avoid optional speech model loading. |
| `[protocol_webhook]` | `enabled = false` | Keep external notifications off. |

Keep model credentials empty and MCP stopped. If reusing an existing configuration, inspect any explicit `[paths.harness]` and `[paths.droplogic]` overrides: changing `root` does not replace them. Without an override, output goes to the system Documents folder under `DropLogic`. Starting the dashboard creates a local run and logs even in this preview.

WSL/Linux, with the environment activated:

```bash
python backend/server.py --config config.toml
```

Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe backend\server.py --config config.toml
```

Open **<http://127.0.0.1:8787>** in your browser (the Windows browser can normally reach the WSL service at localhost). The default command and live WebSocket ports are **8788** and **8789**. If a port is already occupied, choose three free consecutive ports by changing the root-level `port`, then open that HTTP port. Stop this foreground preview with **Ctrl+C** in its terminal.

An empty **Streamer** saying **No streamer frame yet** and an empty **Matrix** are expected without a live source. Browse menus and saved records; leave **Start MCP**, **Initialize BoxMini**, calibration, **Call Tool** and agent **Send** unused for a preview without hardware or inference.

For installation variants and the external DropLogic library, see [Installation and first run](installation.md). The direct server commands above do not launch Docker. The separate Windows launcher **`.\start.ps1 -Open`** uses `py -3.13` (not automatically this virtual environment), attempts to start Researcher, and then serves Harness. Install dependencies into that selected interpreter if using the launcher. It preserves a healthy running Harness; **`-Restart`** explicitly stops Harness and its MCP process, while **`-Proxy`** starts the stdio proxy and its MCP integration. These are operational choices, not preview prerequisites.

## 2. Find your way around

Use the numbered controls in this local diagram with a mouse or **Tab**, then **Enter** or **Space**. Its two view buttons switch between the control and analysis layouts. Explanations also appear in the tables below.

<iframe class="dl-diagram" src="../../user-guide-assets/interface-map.html" title="Illustrated Harness tour with keyboard-accessible explanations" width="100%" height="704" loading="lazy"></iframe>

[Open the illustrated interface tour in its own page](../user-guide-assets/interface-map.html).

### Main Control: records, live views and conversation

| Where to click | What you will find |
| --- | --- |
| **Runs** in the top bar | The run drawer. Click an experiment entry to view its history. **New Run** creates a run; its optional name comes from **Experiment name**. **Show** filters **All runs**, **Human runs** or **AI tests**. **Delete Selected** deletes selected records; it is not a close button. |
| **Main Control** | **Streamer**, **Matrix**, the plan timeline and **Conversation**. Stored history can be viewed while another run remains active. **Active run** returns to that run; **Make active** changes the active run. Treat activation as an operational change. |
| **Streamer → Histogram** | Display levels with **Auto once**, **Auto live**, **Reset**, **Black** and **White**. **Overlay** controls the electrode overlay. The download icon is labelled **Download raw camera frame**; the display adjustment does not turn it into a processed export. |
| **Matrix → Droplets** | **Droplet lineage**, searchable by **Find a name or ID**. Select a droplet for metadata, then **View in Matrix** to locate it. Wheel zooms; background drag pans the family graph. The matrix download icon is labelled **Download matrix snapshot**. |
| Plan timeline → **Time** / **Frames** | Switch the horizontal scale. Wheel zooms, Shift+wheel pans, and dragging scrubs history. **Go Live** returns to the current executing frame. **Stop Recording** controls timeline recording; it is not a hardware emergency stop. |
| **Conversation → Jump to beginning** / **Jump to latest** | Navigate the recorded conversation. **Copy Output** copies output. The message box, **Send**, **Queue**, **Stop** and goal controls belong to the control agent, which can use experiment tools. |
| **Tools → Controls & Shortcuts** | The in-app gesture reference. Review it before using matrix gestures: Shift+click can move the stage, and plan editing is different from passive inspection. |
| **Tools → Settings** | Configuration editor with **Reload** and **Save & apply**. Changes are stored in the main configuration; inspect the settings before applying them. |
| **Laboratory** | **Cartridge Calibration**, **Start MCP**, **Stop MCP**, **Runtime Status**. MCP/hardware work requires the external DropLogic installation, correct drivers and reviewed device configuration. |
| **Tools → Advanced Tools** | **Status**, **Tool Call** and **Call Tool**, **Agent Result**, and **Timeline**. Tool calls can change experiment or device state. |

Matrix movement has an explicit distinction: a drag/release can show **Confirm move** and **Cancel**, with Enter to confirm and Escape/Delete to cancel. Confirmation requests a SIPP plan. **Plan Executor → Play** runs planned frames; its **Pause**, restart and **Trim Tail** controls affect execution or the saved plan. Do not equate a plan preview with a completed physical movement. See [Harness navigation](harness-navigation.md) for gesture details.

### Inspect a control-agent model call

Open **Tools → Context Analysis**. **AI Context Per Call**, **Last Context Breakdown** and **Tool Call History** explain the control agent's recorded calls. Select a call on the context chart to open **Context round**, then choose **Context stack**, **Inspector** or **Raw JSON**. **Copy context** copies that recorded context. This view describes the Harness control agent; it is not a promise to expose every internal turn of the native Researcher CLI. See [Model context contract](../model-context/model-context-contract.md) for the recorded context format.

## 3. Analyze a recorded experiment

**Results Analysis** is the UI for **Core Researcher**. It runs analysis in a detached Linux Docker container. The host backend forwards requests, observes task completion and serves artifacts; model-generated shell commands execute inside the container.

### Enable analysis when you need it

Use Docker with Linux containers (Docker Desktop on Windows, or a working Docker engine on Linux/WSL). Enable `[researcher]`, choose permitted access modes, and configure a supported `[[ai.profiles]]` entry and credentials in the private configuration. Only **`responses`** profiles for the official Codex CLI and **`anthropic_messages`** profiles for the official Claude Code CLI appear here. A model available to the control agent through a different protocol does not automatically work in Researcher. Custom gateways must support the selected native CLI protocol, streaming and tool calls.

On Windows, `.\start.ps1 -Open` starts the optional service as described above. On WSL/Linux, from the activated repository environment, run `python scripts/start_researcher.py`, then start the dashboard normally. This helper reads the default `config.toml`; it has no `--config` option. Its first run builds the image and downloads dependencies. The image includes scientific Python packages, Matplotlib, ReportLab, PDF utilities and the native CLIs; they do not need to be installed in the dashboard environment. See [Results Analysis](../runs-and-analysis/results-analysis.md) for the full configuration.

### Click through the workspace

1. Open **Runs** and select the saved experiment, then click **Results Analysis** in the top bar. Check the **Experiment / …** identifier and **Researcher online** status.
2. In the left **Files & results** pane, select **Source → This experiment** to inspect acquisition records. The available source labels come from the backend; captures appear when configured or referenced by this experiment. Click a folder or file. **↑** goes to the parent folder.
3. In the right **Research agent** pane, choose an **Analysis session**, or use **+** (accessible name **New analysis session**) to create a separate conversation for this experiment.
4. Choose **Model for next message** and **Permissions**. **Read files only** is appropriate for questions about existing files. Generating scripts, derived tables or figures requires **Full container**. These choices are recorded when the message is submitted, so changing them does not alter an accepted task. Selectors may be disabled while requests are pending.
5. Enter a concrete request in **Analyze these results…**, then click **Send** or press **Ctrl+Enter**. For example: “Inspect completeness of the saved measurements. Identify missing captures and separate measured temperatures from targets. Cite source files; do not infer missing measurements.” This is a real model request when used in the application.
6. Watch the task row: **Working**, **Queued**, or **Latest request · …**. During a running task **Send** becomes **Steer**, and **Queue** appears. **Steer** interrupts the current CLI turn and resumes with the new instruction; **Queue** leaves the current turn running and appends the request. **Cancel** on a task asks it to stop. Partial files may remain after interruption.
7. Click **Session outputs** for this conversation's `artifacts/`, or **All sessions** to browse analysis sessions. Select a file for the central **PREVIEW**, then **↓ Download** for the original. PDF, figures and text/data have different previews; a large text preview can be truncated. **↻ Refresh** updates the file and session view. HTML is displayed as source rather than executed.

To keep an analysis objective, write it in the message box and click the goal's **Set**. This stores the goal without starting inference. **Pause** changes to **Resume**; **Complete** marks the goal completed; **Clear** removes it. An active goal is supplied on each turn, while a paused goal is context only. These controls concern the analysis session, separately from the control-agent goal.

Closing the browser or Harness does not stop detached Docker jobs. A terminal result needs a successful native completion event, a nonempty final response and a successful exit; visible text alone does not establish success. The backend records the result against the originating run and copies finished artifacts into its `analysis/<session-id>/artifacts/` directory. A notification can take you back to the originating experiment. Restarting the container interrupts running jobs and preserves the queue; it does not replay uncertain commands.

## 4. Understand the boundary before choosing permissions

![Illustrated Researcher boundary: the browser talks to Harness; Harness initiates authenticated requests to Docker; sources are read-only and analysis outputs are writable.](../user-guide-assets/researcher-boundary.svg)

[Open the boundary diagram](../user-guide-assets/researcher-boundary.svg). The paths and IDs shown are synthetic. The following table gives its complete text equivalent.

| Location | Role and access |
| --- | --- |
| Browser → Harness | Browser uses the normal Harness HTTP/WebSocket interface, normally ports 8787–8789. It receives public model metadata, not the service token or resolved credentials. |
| Harness → Researcher | Harness initiates authenticated HTTP requests to `127.0.0.1:8790` by default. Researcher does not call back into Harness, open its MCP connection or control BoxMini through this bridge. |
| `/sources/dashboard/<run-id>` | Read-only mount of the Harness run records. Includes run notes, logs and saved measurements. |
| `/sources/captures`, `/sources/<id>` | Read-only legacy captures (when configured) and explicitly configured additional result folders. Unified layouts can keep captures within the run instead. |
| `/runs/<session-id>/workspace/` | Writable analysis scripts and intermediate work in full mode. |
| `/runs/<session-id>/artifacts/` | Writable deliverables in full mode. `/runs` is a host bind mount shared across analysis sessions, not a private per-session sandbox. |
| `/runs/<session-id>/.harness/` and `/runs/.researcher.sqlite3` | Native session state and persistent conversation/task records. Preserve continuity across restarts. |
| `/config/config.toml` | Read-only generated AI configuration with resolved profiles/keys and a local token. Credentials exist in the container; this is not secret isolation from agent code. |

The writable runs directory must not overlap a source directory. The private control directory must sit outside all data mounts; drive roots, the current home and the repository root are rejected as mount roots. The host home, complete repository, device configuration and Docker socket are not automatically mounted.

**Read files only** uses each CLI's native restrictions: Claude exposes Read/Glob/Grep without a shell; Codex uses its read-only sandbox and can run read-only shell commands. The UI's brief “shell execution … disabled” hint does not capture this provider difference. **Full container** enables native permission bypass, including shell, Python and file edits in the container and shared analysis folders. It cannot make the original source mounts writable. The server's `researcher.permissions` allow-list limits the available choices.

Network access remains enabled for provider requests and package installation. Docker separates mounted files; it is not isolation from the laboratory network. Session directories are organizational, and full mode can affect other analysis sessions. Source mounts are live, not immutable snapshots: preserve an acquisition archive and provenance for reproducible conclusions. Old Windows paths in logs are metadata; locate their corresponding files under `/sources` inside the container.

## 5. What Core Researcher receives and produces

Core Researcher analyzes saved measurements, distinguishes observations from interpretations, and produces reproducible outputs. The BoxMini operator handles physical execution. Analysis must not fabricate missing captures, substitute target values for measurements, or treat a successful tool trace as a scientific result.

Its stable instructions come from `researcher/context/core_researcher/manifest.json`. `researcher/guidelines.py` concatenates these **four attachments in manifest order**, on new and resumed turns:

1. `core_researcher_context.md`: role, source hierarchy, analysis workflow and runtime-data rules.
2. `figure_style.md`: Matplotlib figure contract.
3. `scientific_reporting.md`: report structure, output layout and final checks.
4. `palette.json`: shared condition colours.

The entrypoint README also describes attaching relevant experiment material after this base. The service itself loads exactly the four manifest attachments. Run-specific facts are separate: before every task it writes **`workspace/researcher_request.json`**, containing task/session/run IDs, permissions, paths, request mode, goal and an optional previous-conversation path. The context instructs the agent to read it; the user message is passed unchanged. Updating the versioned context takes effect after an idle image rebuild/restart, without rewriting existing reports.

`researcher/service.py` owns the persistent FIFO and task/session state. `researcher/harness.py` supervises the official CLI subprocess, translates exposed native events and remembers its session ID. Tool execution, retries and compaction belong to that native harness: this is not the control agent's custom context loop. Changing model, endpoint, profile settings or permissions creates a fresh native session, with prior prompts/final responses/statuses available in `previous-conversation.json`. This portable history does not convert hidden reasoning or the full native tool transcript between providers.

For a requested report package, expect the following beneath **Session outputs** (routine questions need only their requested outputs):

```text
artifacts/
  inputs/       supplied protocols; input_manifest.json
  report/       results_summary.md; scientific_report.pdf when requested
  figures/      PDF and SVG figures; PNG previews
  tables/       conditions, composition, QC and exclusions
  data/         analysis-ready CSV/Parquet; machine-readable summaries
  technical/    code, environment, provenance and report_checks.json
```

Ask for explicit endpoints, condition/replicate identity, units, quality checks and provenance. Review completeness and exclusions before interpreting comparisons. A requested PDF uses ReportLab, has a dedicated cover page, and must be rendered and inspected together with key figures; Matplotlib generates data figures. The required style for scientific reports is separate from this guide's black-on-white serif illustrations. Check that the promised files actually exist, links resolve, measurements are traceable, and limitations remain visible.

## 6. If something is missing

| Symptom | Next check |
| --- | --- |
| Browser cannot connect | Read the server terminal, confirm the HTTP port and loopback address, and check all three consecutive ports. Confirm the process is still running. |
| Empty live panels | Expected in a dashboard-only preview. For a real experiment, review MCP and device setup with the operator before starting hardware. |
| **Researcher offline** | For a preview, this is expected. For analysis, check `[researcher].enabled`, Docker's Linux daemon and `scripts/start_researcher.py` output. Starting the dashboard directly does not start that service. |
| **Send** disabled | Select an experiment and a configured supported model, enter a nonempty prompt, and check Researcher status. A service request already in progress can temporarily disable controls. |
| File absent in the container | Check selected experiment/source and configured mounts. A path in an old log is not automatically a mount; check `/sources` and its provenance. |
| Reply exists but no report | Check the terminal task status, **Session outputs**, requested permissions and requested deliverables. Text from a failed/interrupted turn is not a completed report. |

Implementation references used for this guide: `frontend/index.html`, `frontend/app.js`, `frontend/js/results-analysis.js`, `frontend/js/droplet-lineage.js`, `backend/researcher.py`, `scripts/start_researcher.py`, `start.ps1`, `researcher/service.py`, `researcher/harness.py`, `researcher/guidelines.py` and `researcher/context/core_researcher/`. For more detail, see [Results Analysis](../runs-and-analysis/results-analysis.md), [Configuration](configuration.md), [Output paths](output-paths.md) and [Run reports](../runs-and-analysis/reporting.md).
