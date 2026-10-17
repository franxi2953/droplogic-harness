<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/droplets-mark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/droplets-mark-light.svg">
    <img src="docs/assets/droplets-mark-light.svg" alt="DropLogic logo" width="120">
  </picture>
</p>

<h1 align="center">DropLogic Harness</h1>

<p align="center">
  <strong>A local AI control surface for DropLogic MCP runs and BoxMini experiments.</strong>
</p>

<p align="center">
  <img alt="Status" src="https://img.shields.io/badge/status-experimental-ff9f0a?style=flat-square&amp;labelColor=111111">
  <img alt="Python" src="https://img.shields.io/badge/python-3.13-3776ab?style=flat-square&amp;labelColor=111111">
  <img alt="Frontend" src="https://img.shields.io/badge/frontend-vanilla%20JS-64d2ff?style=flat-square&amp;labelColor=111111">
  <img alt="MCP" src="https://img.shields.io/badge/MCP-stdio%20proxy-30d158?style=flat-square&amp;labelColor=111111">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-d29922?style=flat-square&amp;labelColor=111111"></a>
</p>

DropLogic Harness is a browser-based companion for live DropLogic sessions. It owns one local MCP server process, renders the BoxMini streamer and matrix visualizers headlessly, records every tool call into append-only run logs, and can route an OpenAI-compatible agent through the same tools the normal MCP workflow uses.

It is intentionally separate from the `droplogic` Python package: DropLogic remains the hardware/control library; Harness is the operator-facing lab console.

## What It Provides

- **Results Analysis**: a run-scoped research workspace with files, figures/PDF previews, persistent scientific conversations, model/permission selection, and a Python agent isolated in Docker. `start.ps1` starts the container; see [setup and architecture](docs/results-analysis.md).

- **Main Control**: large live streamer with source, overlay, histogram, and display-level controls; matrix visualizer; temperature chart; and BoxMini state panels with per-priority command queues.
- **Agent Chat**: a Codex/OpenAI-compatible control loop with thinking summaries, tool calls, retries, cancellation, copy buttons, and run history.
- **Local Audio Input**: browser microphone capture sent to a local speech-to-text model before text is placed into the agent prompt.
- **Context Analysis**: per-request token charts, context breakdown histograms, compaction events, retry diagnostics, and tool-output size badges. The **Save full context** control is enabled by default; each model round is stored as a JSON artifact and can be previewed from the chart or opened in full by clicking its point.
- **Run Records**: append-only `events.jsonl` histories, model-context JSON artifacts, visualizer frames, and persistent context checkpoints.
- **MCP Proxy Mode**: agents can keep using the DropLogic MCP tool surface while Harness observes, records, and displays the same session.

## Quick Start

Place this repository next to DropLogic:

```text
GitHub/
  DropLogic/
  droplogic-harness/
```

Then launch the local Harness:

```powershell
cd C:\Users\example\Documents\GitHub\droplogic-harness
.\start.ps1 -Open
```

The browser UI runs at:

```text
http://127.0.0.1:8787
```

The main WebSocket API runs on `8788`. Live frame and scene updates use a dedicated WebSocket on `8789` so matrix and streamer rendering can keep moving while the main socket is busy with agent or tool traffic.

By default the Harness does not load real hardware until you press **Start MCP** and explicitly call tools such as `load_system`.

## MCP Proxy Mode

To let another agent use the normal DropLogic tools while Harness records and displays the run, point that agent's MCP entry at the proxy:

```json
{
  "mcpServers": {
    "droplogic": {
      "command": "py",
      "args": [
        "-3.13",
        "C:\\Users\\example\\Documents\\GitHub\\droplogic-harness\\backend\\mcp_proxy.py"
      ]
    }
  }
}
```

The proxy starts the real DropLogic MCP server as a child process, forwards tool discovery and tool calls, records calls/results into `runs/`, and serves the Harness UI.

## Headless Visualizers

When Harness starts DropLogic MCP it sets:

```text
DROPLOGIC_COCKPIT_MODE=1
DROPLOGIC_VISUALIZER_HEADLESS=1
DROPLOGIC_MCP_CONTEXT_DIR=<this repo>\context\boxmini
```

The `COCKPIT_*` names are kept for compatibility with the current DropLogic MCP integration. In practice this is Harness mode: OpenCV windows stay headless, and the browser renders frames through `visualizer_frame`.

Harness contributes only the extra `harness-mode.md` context (with `cockpit-mode.md` retained as a compatibility alias). Base agent guidance and cartridge geometry, including `cartridge.default.json`, live in the DropLogic MCP context folder:

```text
DropLogic/droplogic/mcp/context/boxmini/
```

Live polling is split by cadence so state refreshes, matrix scene snapshots, and streamer frames do not block each other. By default, the state loop is slower than the visual loops:

```json
{
  "live_frame_interval_seconds": 0.33,
  "live_scene_interval_seconds": 0.05,
  "live_streamer_interval_seconds": 0.12,
  "live_state_interval_seconds": 1.0
}
```

Large live matrix scenes are compacted before broadcast. When a plan timeline is heavy, Harness sends sampled compact frames around the first frames, final frames, and current execution focus; the full run record remains on disk.

Live frame and scene payloads carry harness sequence metadata. The browser keeps the newest payload per channel, resets freshness on live WebSocket reconnect, and ignores older matrix scenes from stale sessions. Backend scene-file fallback also rejects stale `dashboard_scene.json` snapshots after the greater of 10 seconds or six live poll intervals.

The Streamer state card switches between microscope and camera sources. The streamer panel can toggle the electrode overlay and apply persistent, browser-local black/white display levels manually, once from the current histogram, or continuously with **Auto live**. Level adjustments affect only the browser display; **Download** still saves the raw camera frame. When a direct stream is available, Harness requests snapshot frames only while histogram or level processing needs them.

The BoxMini state grid also shows pending commands from compact `runtime_status` data, split into `CRITICAL`, `HIGH`, `MEDIUM`, and `LOW` queues.

## Cartridge Calibration

**Cartridge Calibration** starts MCP, opens a full-resolution streamer view, and provides two modes. **Focus** records the matrix origin, row endpoint, and column endpoint in the DropLogic config selected by `DROPLOGIC_CONFIG` (or the default DropLogic `config.json`) and applies the resulting mapping to the running system. **Injection Holes** creates, renames, selects, and deletes cartridge input holes; captures each selected region's start and end from the current calibrated stage position; and edits its side, role, and notes.

Saving injection holes writes `cartridge.default.json` in the first matching pinned BoxMini context root, normally `DropLogic/droplogic/mcp/context/boxmini/`. Focus calibration must be valid before stage positions can be converted to electrode coordinates for hole capture.

## Settings

Open **Tools → Settings** to edit models, APIs, output folders, voice options
and the protocol webhook. Keys and secrets are masked with show/hide controls.
Save applies supported settings immediately without restarting MCP; the panel
reports any listener, launch or Docker mount changes that need a later explicit
start. Existing runs keep their original files. Everything is saved in the
primary private configuration; separate API files have been removed.

## AI Provider

Copy [`config.example.toml`](config.example.toml) to private `config.toml`.
It contains output paths first, shared AI settings, credentials, model profiles,
hardware MCP settings and optional voice input. See
[configuration](docs/configuration.md) and [output folders](docs/output-paths.md).

`[ai]` contains shared settings. `active_profile` selects a profile by its
`id`; the model URL and model-specific options belong only to that profile.
Each `[[ai.profiles]]` starts another profile. Inline
`chat_template_kwargs = { enable_thinking = true }` belongs to the profile
containing that line.

When no `COCKPIT_CONFIG` is supplied, Harness uses `config.toml`, then an
existing legacy `config.local.json`, then `config.example.toml`.
Only the primary `config.toml` is read; separate API/key files are no longer supported.
The primary `config.toml` is self-contained; API credentials and model endpoints stay in that file.

The filesystem MCP integration has been removed. Output folders, artifact
downloads and the constrained [run report generator](docs/reporting.md)
remain available.

Profiles may use different RKAPI wire formats. Codex-style profiles can use `wire_api: "responses"`; Claude profiles currently use `wire_api: "anthropic_messages"` so Harness can read returned `thinking`, `text`, and `tool_use` blocks.

### DGX local gateway

For a DGX deployment, put a single OpenAI-compatible gateway in front of the
resident model servers. The Harness then has one URL and one active profile;
the gateway owns backend URLs and model aliases. A LiteLLM configuration
template is provided at
[`deploy/dgx/litellm.config.example.yaml`](deploy/dgx/litellm.config.example.yaml).
After starting the single Qwen3.6 vLLM/SGLang server on port 8000, launch the
gateway on the DGX with:

```bash
python -m pip install 'litellm[proxy]'
litellm --config deploy/dgx/litellm.config.example.yaml --host 0.0.0.0 --port 4000
```

Keep port 4000 on the lab network or behind SSH/VPN; do not expose an
unauthenticated gateway to the public internet. The template leaves
authentication disabled for a private localhost deployment. To enable it,
uncomment `general_settings.master_key`, set `DGX_GATEWAY_KEY`, and put the
same value in `api_keys.dgx`.

The Harness accepts the standard `tool_calls` shape and normalizes local
reasoning fields (`reasoning_content`, `reasoning`, and `thinking`) into the
same `agent_thinking` events used by Codex and Claude. When a model returns a
reasoning channel, it is replayed in the next assistant message so Qwen/gpt-oss
can continue a tool-use turn without losing its reasoning state.

Configure the DGX gateway as a `[[ai.profiles]]` entry in the private primary `config.toml`; credentials belong in `[ai.api_keys]`. The Settings panel can create and test this profile.

`max_context_tokens` is harness-wide (130,000 by default): it applies equally to DGX, GPT-5.6,
and Claude profiles. The Harness estimates the complete serialized request
(instructions, guides, tools, state and history), compacts before sending when
needed, and conservatively recalibrates its estimate from each provider's
returned input-token usage.

For a local vLLM server with no authentication, keep the `EMPTY` placeholder
shown above; the Harness requires a non-empty key so the provider is
considered configured.

NVIDIA publishes a DGX Spark vLLM command for this NVFP4 checkpoint. The
important compatibility flags are `--quantization modelopt`, `--kv-cache-dtype
fp8`, `--reasoning-parser qwen3`, `--tool-call-parser qwen3_xml`, and
`--enable-auto-tool-choice`; use the complete command from the [NVIDIA model
card](https://huggingface.co/nvidia/Qwen3.6-35B-A3B-NVFP4) rather than guessing
parser names. Its default maximum context is 262K, but start with 32K or 64K
and raise it only after measuring free unified memory.

The DGX configuration intentionally starts with one resident model and one
gateway alias. The versioned `config.example.toml` and the provider code keep the existing RKAPI Codex and Claude adapters available as additional profiles in the same primary configuration.
Adding `gpt-oss-120b` later is a separate deployment decision; it should not be
treated as an automatic planner/executor pipeline. That would require an
orchestrator which passes a structured plan to the executor and owns the
conversation/tool state.

All providers share state-authority rules, persistent checkpoints, pinned operating
context and an input budget. Claude Messages now defaults to an append-only
prompt-cache layout with automatic caching, static tools/system breakpoints and
budget-triggered compaction. See [Claude prompt caching](docs/anthropic-prompt-caching.md)
for configuration, measured gateway limitations and usage accounting.
Responses profiles can additionally opt into OpenAI server-side compaction with:

```json
{
  "ai": {
    "native_response_compaction_enabled": false,
    "native_response_compaction_threshold": 200000
  }
}
```

This option is disabled by default so model comparisons remain provider-neutral. It is ignored
for Chat Completions and Anthropic profiles. The active strategy is exposed in status and model
response metrics as `dashboard` or `dashboard+native_responses`.

Ordinary status and chat include only public profile metadata. Settings masks secrets and reveals an individual credential only on an explicit eye-button request.

## Local Speech Input

The **Load** button explicitly loads the local speech model. Audio is off by default: the harness does not preload Whisper, open the microphone, or start wake listening until the model is loaded. After that, the **Audio** button records microphone audio in the browser and sends it to the local Harness backend for transcription. Manual recordings insert the transcript into the prompt box for review.

The **Wake** mode listens for a short browser wake phrase, then records the following command until word silence and sends that command through the same local transcription path. By default it uses `BoxMini` as the wake phrase and auto-submits recognized wake commands to the agent. Browser wake listening uses the Web Speech API when available; during the command it also uses that API only as a word-activity sensor, so music or steady room noise does not keep the recording open. The final transcript still comes from the local Whisper model. If browser speech recognition is unavailable, the harness falls back to audio-level silence detection. If the browser blocks automatic microphone activation, click **Load** and then **Wake** once.

Install a local recognizer:

```powershell
py -3.13 -m pip install faster-whisper
```

Then edit the existing `[speech]` table in your private `config.toml`:

```toml
[speech]
enabled = true
engine = "faster_whisper"
model = "large-v3-turbo"
device = "auto"
compute_type = "int8"
preload = false
wake_enabled = true
wake_auto_start = false
wake_word = "BoxMini"
# language = "es"  # Omit for automatic language detection.
```

Recommended defaults are `model: "large-v3-turbo"`, `compute_type: "int8"`, `beam_size: 1`, and `best_of: 1` for responsive local use on a CPU laptop. Keep `preload: false` when running hardware protocols so Whisper does not compete with the harness until you click **Load**. Set `preload: true` only when you prefer paying the model-load cost at startup. For maximum accuracy, use `model: "large-v3"`. For a CUDA GPU, use `device: "cuda"` and `compute_type: "float16"`.

Transcription events record `load_seconds`, `inference_seconds`, and `elapsed_seconds`, so slow runs can be separated into model startup versus recognition time.

## Run Logs

Runs are stored locally:

```text
runs/<run_id>/
  run.json
  events.jsonl
  artifacts/
```

`events.jsonl` is the source of truth for the UI. Agent prose is treated as narration; hardware state should be refreshed through MCP tools before acting.

Recorded runs are loaded into a responsive conversation view. While the user is reading history, newly streamed agent text preserves the exact scroll offset; conversation-only events do not rerender unrelated harness panels, and **Jump to latest** resumes live following.

Timeline plan/execution overlays focus on the active plan window. A successful `clear_droplet_state(reset_executor=true)` that leaves an empty plan is treated as a boundary for later plan and execution markers.

Timeline photo markers and hover previews use saved image records from event results, content, and model attachments. Recorded `artifact`/`artifacts`, `artifact_ref`/`artifact_refs`, and `capture`/`captures` metadata can be previewed or revealed; requested `output_path` values in tool arguments are not treated as saved files on their own.

For `start_melting_curve_capture`, Harness watches the returned capture metadata and records `melting_curve_capture_photo` events as images appear, so those photos can show up in the same timeline preview path.

Run-local artifacts are served from the selected run directory. External capture files are served only when the file was recorded in `events.jsonl` and lives under `DROPLOGIC_CAPTURE_ROOT` or `%USERPROFILE%\Documents\DropLogic\captures`. If capture tools save photos somewhere else, set the capture root before launching Harness:

```powershell
$env:DROPLOGIC_CAPTURE_ROOT="C:\path\to\captures"
```

## Dashboard guides, memory and notes

`context/harness-instructions.md` holds general Harness rules and is the HEAP
engine's instruction source. `context/boxmini/harness-mode.md` is the BoxMini
operating layer: hardware state, visualizers and dashboard event handoffs. The
hardware `agent-guide.md` and its shards describe protocols and device tools.
The memory and notes policy is the same in both dashboard instruction files.

| Feature | Tools | Scope | Included in model context |
| --- | --- | --- | --- |
| Active long-term memory | `long_term_memory_edit` | Shared across runs; 1,000 characters | Once, immediately before `CURRENT_STATE`; preserved across compaction |
| Persistent notes | `persistent_note_list`, `persistent_note_read`, `persistent_note_write`, `persistent_note_delete` | Named facts shared across runs | Only when read explicitly |
| Run handoff notes | `run_note_list`, `run_note_read`, `run_note_write` | One run; optional researcher handoff | Only when read explicitly |

Editing the active memory preserves archived notes; editing a note preserves
the active memory. Old `long_term_memory_list/read/write/delete` names are
accepted for legacy MCP clients but are absent from the discovery catalog.
New runs discover only the distinct names above. Routine progress and live
state belong in the saved event trace and `CURRENT_STATE`, not in notes.

## Context Hygiene

Harness tracks the size of every model request and compacts old context aggressively:

- the default AI context target is `40000` characters with a `300000` character hard limit, and tool outputs are trimmed to the configured `4000` character limit or a tighter active-call cap;
- agent tool rounds are unlimited by default. Set `ai.max_tool_rounds` or `COCKPIT_AI_MAX_TOOL_ROUNDS` to a positive integer when an explicit per-request cap is desired; use `null`, `0`, or `unlimited` to disable the cap;
- old state snapshots are pruned from model context when newer snapshots exist;
- old tool chatter, including older failed results, is reduced to compact timeline markers while the latest result per tool, recent pending calls, and failure metadata summaries are preserved;
- the latest tool result is protected through history summarization and retry-time compaction so the agent can still see the most recent observation;
- large tool outputs are replaced with compact summaries for the model while full logs stay on disk, including OpenAI Responses, Chat Completions, and Anthropic tool-result payloads;
- visualizer images are attached once, then degraded to artifact references;
- repeated live polling/streaming errors are summarized for the model while full events stay in `events.jsonl`;
- pinned guide context is sent from the configured context roots, large JSON pinned files are sent as structured summaries, and other large pinned files are sent as heading indexes with the full file still available through `read_context_file`;
- before each agent turn, Harness can select up to five detailed `agent-guide/*.md` shards from the available BoxMini guide catalog and append them as turn-scoped guide expansions that are not retained for future turns;
- persistent context checkpoints keep old conversations reloadable without replaying huge logs.
- when full-context capture is enabled, exact provider payloads are written under `artifacts/model_context/rounds/`; the chart stores only a small preview and file reference so the complete payload does not inflate future model context.

This is especially important for BoxMini runs, where matrix state and visualizer data can otherwise explode a provider request.

## Benchmarks

Harness performance benchmarks are documented in [benchmarks/README.md](benchmarks/README.md), including the live WebSocket feed check, synthetic live matrix motion, and agent-driven matrix motion scripts.

## Configuration

The default config lives in:

```text
config.example.toml
```

Override the DropLogic repo location with:

```powershell
$env:DROPLOGIC_REPO="C:\path\to\DropLogic"
```

## Safety Note

Harness can control real hardware through DropLogic MCP. Treat every hardware action as live unless the MCP session is explicitly in simulation/debug mode. The UI records tool results, but it does not replace physical inspection or protocol-specific validation.

Before running hardware-sensitive MCP tools from the agent, harness UI, or proxy, Harness checks MCP runtime health and refuses the tool call if the runtime reports unhealthy queue workers. Guarded calls include stage, camera, light, matrix, execution, temperature, and melting-capture tools; `calibration_stage_jog(stop_all=true)` remains available as a stop path.

## License

DropLogic Harness is released under the [MIT License](LICENSE).
