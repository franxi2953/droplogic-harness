# Results Analysis

Results Analysis is part of Dashboard. Its scientific agent runs in a detached
Linux Docker container; the host backend only sends messages, observes completion
and serves files. There is no host shell tool for this agent.

## Start on the laboratory PC

1. Install/start Docker Desktop using Linux containers.
2. Preserve the existing private `config.toml`, model profiles and credentials.
   The new `[researcher]` settings are optional: defaults enable the integration.
3. Run `./start.ps1 -Open`. The first launch builds the scientific image and may
   take several minutes. Later launches reuse the container when code and
   configuration match. If Docker is unavailable, Dashboard still opens and the
   analysis panel explains that the researcher is offline.
4. Select a Dashboard run and open **Results Analysis**. Choose the model and
   permissions, then send a message. Create additional conversations with `+`.

The model selector uses the existing `[[ai.profiles]]`, including custom URLs,
inline keys, `[ai.api_keys]`, and `api_key_env` resolved on the host. Supported
`wire_api` values are `responses`, `anthropic_messages`, and `chat_completions`.
Models must support tool calls. The selected API format must match the custom
provider's endpoint. Optional reasoning settings follow the Dashboard's adapters;
omit settings a gateway does not accept. Responses and Anthropic use their native
tool/result blocks, including reasoning/signature blocks within each turn.

The launcher writes a private, AI-only TOML under `researcher.private_dir` and
mounts that file at `/config/config.toml`. It contains resolved profiles/keys and
a generated local service token. The full Dashboard configuration, hardware
settings, repositories, home directories and Docker socket are not mounted.
Never commit the generated private directory. The default `runtime/` is ignored.
The browser receives only public model metadata. The agent and its shell share
the container: these permissions do not provide secret isolation from agent code.

## Files and permissions

| Container path | Host source | Access |
| --- | --- | --- |
| `/sources/dashboard` | Resolved Dashboard runs directory | Read-only |
| `/sources/captures` | Resolved DropLogic captures directory | Read-only |
| `/sources/<id>` | Explicit additional results directory | Read-only |
| `/runs` | `researcher.runs_dir` | Read/write, shared across analysis sessions |
| `/config/config.toml` | Generated private AI configuration | Read-only |

Each analysis session has `session.json`, `workspace/`, and `artifacts/` beneath
`/runs/<session_id>`. Conversations, tool events, model metadata and accepted
requests live in `/runs/.researcher.sqlite3` with SQLite WAL persistence. These
files survive Dashboard/container restarts. Sessions are associated with the
originating Dashboard run. The agent may inspect and modify other analysis
sessions as requested; session directories are organizational, not isolation
boundaries. Original source mounts are read-only even in full mode.

**Read files only** exposes and enforces listing/text-reading tools. It does not
permit shell execution or file writing. **Full container** exposes shell, Python,
file writing and process management throughout the container and shared `/runs`.
Permissions are captured per submitted message. Changing a selector affects the
next message, never a running or queued one. `researcher.permissions` restricts
which choices the server accepts; the UI cannot override that allow-list.

The image includes Python, NumPy, SciPy, pandas, matplotlib, Pillow, seaborn,
scikit-learn, scikit-image, PyArrow, openpyxl, ReportLab, pypdf, bash, Git, a compiler
and PDF utilities. Full mode can install more packages in the container. Changes
to its filesystem outside `/runs` disappear when the container is replaced.
Network access is enabled for model APIs/package installation. This is filesystem
isolation, not isolation from the laboratory network.

`exec` returns a process ID for long commands; `process` reads incremental combined
stdout/stderr, sends bounded stdin and stops process groups. Output is bounded.
Commands have timeouts and all tool-started process groups are stopped at the end
of a request or on cancellation. Cancellation during a provider request waits for
that bounded HTTP call to finish. A model ending with commands still running is
reported as failed rather than as successful completion.

## Configuration

```toml
[researcher]
enabled = true
port = 8790
runs_dir = 'D:\Experiments\researcher-runs'
private_dir = 'D:\DropLogicPrivate\researcher'
permissions = ["read", "full"]
default_permission = "full"
# active_profile = "your-profile-id" # Otherwise ai.active_profile.
memory = "4g"
cpus = 2
exec_timeout = 600
max_rounds = 80

[[researcher.sources]]
id = "assay_exports"
path = 'D:\Experiments\exports'
```

Paths resolve beside the main config. Built-in source paths come from the existing
Dashboard output settings. The writable runs directory must not overlap sources;
the private control directory must sit outside every data mount. Drive roots,
the current home and the repository root are rejected as sources. The researcher
port is bound to loopback only. HTTP between Dashboard and the container uses a
generated token; browser requests go through Dashboard on its existing port.
Keep Dashboard itself local or behind its existing trusted access boundary.

## Using the workspace

The file browser offers this experiment's directory, captures actually referenced
in its event log, all configured capture sources, and all analysis sessions.
**Session outputs** opens the selected conversation's `artifacts/`. Files remain
accessible from Windows because `/runs` is a host bind mount. Reports open in the
PDF viewer, images/SVG in the figure viewer, and text/code/CSV in bounded previews.
Download retrieves the original file; PDF range requests are supported. Active
HTML is shown as source, and SVG/PDF responses use content isolation headers.

The agent receives the selected experiment's container path and its workspace.
Absolute Windows paths inside old logs are historical metadata; corresponding
files must be located under the mounted `/sources` paths. Sources remain live:
this preview does not snapshot data or promise scientific reproducibility.

## Requests, continuity and notifications

One worker processes a persistent FIFO. Sending while it is busy queues another
message. HTTP retries use a task ID to prevent duplicate acceptance. The public
model configuration and permissions are captured at submission; keys are resolved
at execution. Completed turns carry portable user/final-assistant messages into
the next turn, allowing provider changes. Detailed tool events stay available in
the conversation viewer, and workspace files persist. The initial harness has a
bounded context and round limit; it fails explicitly when those are reached.
Start another conversation and refer to previous files for longer investigations.

The Dashboard control agent can call `researcher_submit(prompt, session_id?)`.
It returns `dashboard_operation` with a `researcher_task_finished` event filter.
The agent arms the existing `dashboard_wait_for_event` and ends its turn. On the
event, it can notify the user or continue the experiment according to its goal.
Default model/permissions for these delegated requests come from `[researcher]`.
The analysis UI always displays terminal status and Dashboard shows a notification
even when a different run is selected. Finishing analysis does not complete the
experiment's goal automatically.

Closing a browser or Dashboard leaves Docker jobs running. Dashboard reconciles
terminal results from persistent task records after reconnecting and records them
in the originating run. Restarting the container marks previously running jobs
`interrupted` and preserves queued messages; it does not replay uncertain commands.
Re-running `start.ps1` never replaces a reachable container with accepted active
jobs: configuration/image updates wait until an idle restart. This is a local
trusted-operator preview; arbitrary full-access agent code can change its own
container and shared session files.

## Verification

`python -m unittest discover -s tests -v` covers acceptance/recovery, permissions,
provider payloads, mount configuration, file traversal, and existing Dashboard
behavior. `python scripts/test_results_analysis_ui.py` exercises the browser
against a local synthetic service without credentials or hardware. It requires
Playwright and Chromium. `python -m unittest researcher.test_container -v` is an
additional smoke test to run **inside the built Docker image**. Actual custom
provider compatibility and Docker Desktop mounts must be checked on the lab PC.
