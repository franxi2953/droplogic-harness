# Results Analysis

Results Analysis is part of Harness. Its scientific agent runs in a detached
Linux Docker container; the host backend only sends messages, observes completion
and serves files. There is no host shell tool for this agent.

## Start on the laboratory PC

1. Install/start Docker Desktop using Linux containers.
2. Preserve the existing private `config.toml`, model profiles and credentials.
   The new `[researcher]` settings are optional: defaults enable the integration.
3. Run `python scripts/start_researcher.py` from the Harness repository root using its Python environment, then start the Harness with `python backend/server.py --config config.toml`. The first launch builds the scientific image and may
   take several minutes. Later launches reuse the container when code and
   configuration match. If Docker is unavailable, Harness still opens and the
   analysis panel explains that the researcher is offline.
4. Select a Harness run and open **Results Analysis**. Choose the model and
   permissions, then send a message. Create additional conversations with `+`.

The model selector uses the existing `[[ai.profiles]]`, including custom URLs,
inline keys, `[ai.api_keys]`, and `api_key_env` resolved on the host. Supported
`wire_api` values are `responses` (official Codex CLI) and `anthropic_messages`
(official Claude Code CLI). Other profiles, including DGX/chat-completions, remain
available to the hardware agent but are excluded from Results Analysis.
The API endpoint must support the corresponding CLI's native protocol, including
streaming and tool calls. API keys and reasoning effort come from the selected
profile; arbitrary Harness adapter kwargs are not forwarded to the CLIs.
Custom gateway compatibility must be tested with that gateway.

The launcher writes a private, AI-only TOML under `researcher.private_dir` and
mounts that file at `/config/config.toml`. It contains resolved profiles/keys and
a generated local service token. The full Harness configuration, hardware
settings, repositories, home directories and Docker socket are not mounted.
Never commit the generated private directory. With `[paths].root`, it defaults
to `Documents/DropLogic/.runtime/researcher`; legacy installations keep their
prior defaults.
The browser receives only public model metadata. The agent and its shell share
the container: these permissions do not provide secret isolation from agent code.

## Files and permissions

| Container path | Host source | Access |
| --- | --- | --- |
| `/sources/dashboard` | Resolved Harness runs directory | Read-only |
| `/sources/captures` | Legacy separate [DropLogic](https://github.com/franxi2953/DropLogic/tree/main) captures directory, when configured | Read-only |
| `/sources/<id>` | Explicit additional results directory | Read-only |
| `/runs` | `researcher.runs_dir` | Read/write, shared across analysis sessions |
| `/config/config.toml` | Generated private AI configuration | Read-only |

The Harness control agent can create and revise Markdown notes with
`run_note_list`, `run_note_read`, and `run_note_write`. Notes are scoped to the
current experiment at `runs/<run_id>/notes/` on the host and available to the
researcher at `/sources/dashboard/<run_id>/notes/`. Updates require the revision
from `run_note_read`, so a later correction does not silently overwrite an
intervening change. Notes are context for analysis, not measurement data.

Each analysis session has `session.json`, `workspace/`, and `artifacts/` beneath
`/runs/<session_id>`. With `[paths].root`, `/runs` maps to
`Documents/DropLogic/.researcher/runs`; completed artifacts are copied to
`Runs/<run-id>/analysis/<session-id>/artifacts/`. The Docker workspace
and credentials remain outside the experiment folder. Conversations, tool
events, model metadata and accepted
requests live in `/runs/.researcher.sqlite3` with SQLite WAL persistence. These
files survive Harness/container restarts. Sessions are associated with the
originating Harness run. The agent may inspect and modify other analysis
sessions as requested; session directories are organizational, not isolation
boundaries. Original source mounts are read-only even in full mode.

**Read files only** uses Claude's Read/Glob/Grep allow-list with `dontAsk`, or
Codex's native read-only sandbox with approvals disabled. Codex can run read-only
shell commands; Claude has no shell in this mode. **Full container** enables each
CLI's bypass-permissions/YOLO mode, including shell, Python and file editing within
the container. The Docker mounts remain the boundary for host data.
Permissions are captured per submitted message. Changing a selector affects the
next message, never a running or queued one. `researcher.permissions` restricts
which choices the server accepts; the UI cannot override that allow-list.

The image includes Python, NumPy, SciPy, pandas, matplotlib, Pillow, seaborn,
scikit-learn, scikit-image, PyArrow, openpyxl, ReportLab, pypdf, bash, Git, a compiler
and PDF utilities. Full mode can install more packages in the container. Changes
to its filesystem outside `/runs` disappear when the container is replaced.
Network access is enabled for model APIs/package installation. This is filesystem
isolation, not isolation from the laboratory network.

Tools, retries and context management belong to the official harness, not a
second Harness agent loop. The bridge records native JSON events and renders
messages, exposed reasoning, tools and usage. It never requests hidden reasoning
or invents usage from displayed text. Claude partial text/thinking streams into
the conversation; Codex is rendered at the granularity exposed by `exec --json`.
Cancellation terminates the CLI, allows five seconds for graceful cleanup and
then kills its process group. Deliberately detached processes are not a security
boundary; stop the container to terminate everything inside it.

## Configuration

```toml
[researcher]
enabled = true
port = 8790
runs_dir = 'D:\Experiments\researcher-runs'
private_dir = 'D:\DropLogicPrivate\researcher'
permissions = ["read", "full"]
default_permission = "full"
# active_profile = "your-profile-id" # ai.active_profile if supported, else first supported.
memory = "4g"
cpus = 2
request_timeout_seconds = 7200 # Whole CLI request; 0 disables this watchdog.

[[researcher.sources]]
id = "assay_exports"
path = 'D:\Experiments\exports'
```

Paths resolve beside the main config. Built-in source paths come from the existing
Harness output settings. The writable runs directory must not overlap sources;
the private control directory must sit outside every data mount. Drive roots,
the current home and the repository root are rejected as sources. The researcher
port is bound to loopback only. HTTP between Harness and the container uses a
generated token; browser requests go through Harness on its existing port.
Keep Harness itself local or behind its existing trusted access boundary.

## Using the workspace

The file browser offers this experiment's directory, captures actually referenced
in its event log, configured legacy capture sources, and this experiment's
published analysis sessions. In legacy layouts the existing global analysis
workspace remains available.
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
at execution. Each analysis conversation retains its native Claude session or
Codex thread under `/runs/<session_id>/.harness/`, including native tool history.
SQLite records that ID immediately so subsequent messages and service restarts
resume the same session. Native context management/compaction applies; there is
no additional homemade character-based compactor or tool-round limit.

Changing model, endpoint, profile settings or permissions starts a new native
session. Previous prompts/final responses/statuses are written to a portable
`previous-conversation.json` file and the agent is instructed to read it. This is
not a conversion of hidden reasoning or native tool transcripts between vendors.
Switching back also starts fresh with that portable history. Files remain shared.
Completion requires a successful native terminal event, nonempty final response
and successful process exit; text alone never marks a failed request complete.

The Harness control agent can call `researcher_submit(prompt, session_id?)`.
It returns `dashboard_operation` with a `researcher_task_finished` event filter.
The agent arms the existing `dashboard_wait_for_event` and ends its turn. On the
event, it can notify the user or continue the experiment according to its goal.
Default model/permissions for these delegated requests come from `[researcher]`.
The analysis UI always displays terminal status and Harness shows a notification
even when a different run is selected. Finishing analysis does not complete the
experiment's goal automatically.

Closing a browser or Harness leaves Docker jobs running. Harness reconciles
terminal results from persistent task records after reconnecting and records them
in the originating run. Restarting the container marks previously running jobs
`interrupted` and preserves queued messages; it does not replay uncertain commands.
Re-running `python scripts/start_researcher.py` never replaces a reachable container with accepted active
jobs: configuration/image updates wait until an idle restart. This is a local
trusted-operator preview; arbitrary full-access agent code can change its own
container and shared session files.

## Goals, queueing and steering

Each analysis conversation can store one persistent goal. Its text and status
(`active`, `paused` or `completed`) live in the Researcher SQLite database and
survive browser, Harness and container restarts. An active goal is added to the
system instructions for every native turn; a paused goal is supplied only as
context. Setting a goal does not silently start a model request.

When no request is running, **Send** starts the next turn. During a running turn,
the same control becomes **Steer** and a separate **Queue** control appears.
Queueing leaves the current process alone. Steering records the new instruction,
terminates the current CLI process, and gives that instruction priority as the
next turn in the same analysis conversation. The harness then uses `codex exec
resume <thread-id> -` or `claude --resume <session-id>` as appropriate. This is
an interrupt-and-resume operation: the non-interactive official CLIs do not
accept a second operator message through stdin after a turn has started. Partial
files produced before the interruption remain in the session workspace, and the
event log identifies the interrupted and steering task IDs.

## Verification

`python -m unittest discover -s tests -v` covers acceptance/recovery, permissions,
CLI configuration, session continuity, mount configuration, file traversal, and existing Harness
behavior. `python scripts/test_results_analysis_ui.py` exercises the browser
against a local synthetic service without credentials or hardware. It requires
Playwright and Chromium. `python -m unittest researcher.test_container -v` is an
additional integration test to run **inside the built Docker image**, using the
real pinned CLIs against a local simulated streaming API. It exercises native tool
execution, session resume, cancellation and scientific packages without paid
inference or hardware access. It does not evaluate model reasoning. Actual custom
provider compatibility and Docker Desktop mounts must be checked on the lab PC.

Reproduce the offline container checks from the repository root:

```sh
docker build -t droplogic-researcher:harness-validation researcher
docker run --rm --network none --init --security-opt no-new-privileges:true \
  --memory 4g --cpus 2 --pids-limit 256 --tmpfs /runs \
  --mount type=bind,source="$PWD/tests/fixtures/researcher/offline-config.toml",target=/config/config.toml,readonly \
  --mount type=bind,source="$PWD/tests/fixtures/researcher",target=/sources/test,readonly \
  droplogic-researcher:harness-validation python -m unittest researcher.test_container -v
```

The image pins Codex 0.155.1 and Claude Code 2.1.277. Its bootstrap initializes
volume ownership and a private config copy, then drops permanently to uid 1000
before running the service and agents. Claude bypass mode cannot run as root.
The service remains a thin subprocess supervisor plus the existing SQLite FIFO,
HTTP bridge and artifact browser. Official references:

- https://developers.openai.com/codex/noninteractive
- https://developers.openai.com/codex/config-reference
- https://code.claude.com/docs/en/headless
- https://code.claude.com/docs/en/cli-reference
- https://code.claude.com/docs/en/llm-gateway-connect
