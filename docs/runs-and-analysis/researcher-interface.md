# Harness–Researcher interface contract

This file documents the boundary between the DropLogic Harness running on the
laboratory host and the Results Analysis service running in Docker. It describes
the implementation as deployed, not a hypothetical architecture.

## Components and direction of connection

```text
Browser
  |
  | Harness HTTP and WebSocket
  v
Harness backend (host)
  |
  | authenticated HTTP/JSON on 127.0.0.1:8790
  | Harness always initiates the connection
  v
Researcher service (Docker)
  |
  +-- official Codex CLI
  `-- official Claude Code CLI
```

The Researcher never opens a connection to Harness. There is no Researcher
webhook, callback, MCP connection or Researcher-to-Harness WebSocket. Harness
is always the HTTP client and the container is the HTTP server.

There are two contracts across this boundary:

1. A control and event contract using authenticated JSON over HTTP.
2. A data and artifact contract using explicitly configured bind mounts.

## Contract 1: authenticated HTTP/JSON

### Transport and authentication

- Container service: `0.0.0.0:8790` inside Docker.
- Host publication: `127.0.0.1:<researcher.port>`, normally
  `127.0.0.1:8790`.
- The port is loopback-only and is not intended to be exposed through the
  laboratory tunnel.
- Every Harness-to-Researcher request carries:

```http
Authorization: Bearer <generated-local-token>
Content-Type: application/json
```

- The token is generated under `researcher.private_dir`, exported into the
  private container configuration and never sent to the browser.
- Request bodies are limited to 150,000 bytes. Individual prompts are limited
  to 100,000 characters.
- Identifiers accept only `A-Z`, `a-z`, `0-9`, `_` and `-`, with a maximum of
  160 characters.

### Endpoints

#### `GET /status`

Returns public service configuration:

```json
{
  "online": true,
  "profiles": [
    {
      "id": "claude-opus-5",
      "label": "Claude Opus",
      "model": "claude-opus-5",
      "wire_api": "anthropic_messages",
      "harness": "claude",
      "configured": true
    }
  ],
  "permissions": ["read", "full"],
  "default_profile": "claude-opus-5",
  "default_permission": "full"
}
```

Credentials and the bearer token are never returned.

#### `GET /sessions?run_id=<dashboard-run-id>`

Lists analysis conversations belonging to one Harness run.

#### `POST /sessions`

Creates an analysis conversation:

```json
{
  "run_id": "20000101_000000_00000000",
  "title": "Melting curve analysis"
}
```

Response:

```json
{
  "session_id": "generated-session-id",
  "run_id": "20000101_000000_00000000"
}
```

#### `POST /tasks`

Idempotently accepts a normal queued turn:

```json
{
  "task_id": "client-generated-unique-id",
  "session_id": "analysis-session-id",
  "run_id": "dashboard-run-id",
  "profile_id": "claude-opus-5",
  "permission": "full",
  "mode": "queue",
  "prompt": "Analyze the melting-curve results."
}
```

The same `task_id` may be retried only with the same normalized body. Reusing it
for a different request fails. Model identity, endpoint and permission settings
are frozen when the task is accepted; credentials are resolved at execution.

Response:

```json
{
  "task_id": "client-generated-unique-id",
  "session_id": "analysis-session-id",
  "status": "queued",
  "mode": "queue"
}
```

#### `GET /tasks`

Returns all tasks. `GET /tasks?run_id=<id>` restricts the result to one
Harness run. Task states are:

- `queued`
- `running`
- `completed`
- `failed`
- `cancelled`
- `interrupted`

Only a successful native terminal event, a non-empty final response and a zero
CLI exit status produce `completed`.

#### `GET /events?session_id=<id>&after=<sequence>`

Returns at most 200 persisted events newer than `after`, ordered by their SQLite
sequence number. The client advances `after` to the largest sequence it has
processed. Event kinds include prompts, text/thinking deltas, final messages,
tool start/finish, native harness diagnostics, retries, usage and terminal task
events.

#### `POST /cancel`

```json
{"task_id": "task-id"}
```

A queued task is marked cancelled. A running task receives a cancellation
signal; the harness is allowed five seconds to exit before its process group is
killed.

#### `POST /steer`

Accepts the same fields as `/tasks`. If that same analysis session currently has
a running task, Researcher:

1. persists the steering request with priority over normal queued work;
2. signals cancellation of the active CLI process;
3. records the interrupted task ID; and
4. executes the steering request as the next turn, resuming the same native
   Codex thread or Claude session.

If no task from that session is currently running, the request becomes a normal
queued task. The official non-interactive CLIs do not accept a second operator
message through stdin after a turn has started, so steering is explicitly an
interrupt-and-resume operation.

#### `GET /goal?session_id=<id>&run_id=<id>`

Returns the persistent analysis goal for that conversation:

```json
{"text": "Compare all replicates", "status": "active", "updated": 1789750000.0}
```

An unset goal is returned as status `none` with an empty string.

#### `POST /goal`

Actions are `set`, `pause`, `resume`, `complete` and `clear`:

```json
{
  "run_id": "dashboard-run-id",
  "session_id": "analysis-session-id",
  "action": "set",
  "text": "Compare all replicates"
}
```

An active goal is included in every native turn's system instructions. A paused
goal is provided as context but is not presented as work to advance. Setting or
changing a goal does not itself start an inference.

### Ownership validation

The host bridge checks that:

- the Harness run exists;
- the selected Researcher session belongs to that run; and
- cancellation targets a task belonging to that run.

The browser never calls port 8790 directly. It calls `/analysis/...` on the
Harness HTTP server. Harness validates ownership and proxies the allowed
operation to Researcher.

## Return path: how Researcher results reach Harness

The return path is pull-based:

```text
Codex/Claude emits native JSON
  v
Researcher stores tasks and events in SQLite
  ^
  | GET /events and GET /tasks
Harness polls as the HTTP client
  v
Harness records the terminal event in the originating run
  +-- pushes a notification to the browser on Harness's WebSocket
  `-- wakes a Harness control agent waiting for researcher_task_finished
```

There are currently two polling loops:

1. While Results Analysis is visible, the browser asks Harness for incremental
   session events and task state approximately every **2 seconds**. Harness
   performs the corresponding Researcher HTTP requests.
2. Independently, the Harness backend asks Researcher for terminal task state
   approximately every **3 seconds**. This observer works even when no browser is
   viewing Results Analysis. When it sees a new terminal task, it writes one
   `researcher_task_finished` event to the originating Harness run and sends a
   `researcher_notification` through Harness's existing browser WebSocket.

Generated files do not act as the notification mechanism. Harness first learns
that a task is terminal through `/tasks`; it then exposes files from the mounted
artifact directory.

### Polling latency and intended improvement

The current intervals are acceptable for a human analysis queue, and localhost
requests are inexpensive at the present scale. They are not ideal for agent
wake-ups: terminal delivery can be delayed by nearly three seconds, and the UI
and backend perform overlapping state queries.

The preferred future design is one persistent event channel between Harness
and Researcher—SSE, a WebSocket, or a long-poll endpoint with an event sequence
cursor. Harness should be the only host-side consumer. It would then:

- receive task and event changes immediately;
- persist terminal events and wake control agents;
- relay live changes to every browser using its existing WebSocket; and
- use occasional low-frequency polling only for reconnect/reconciliation.

Until that is implemented, the polling behavior above is authoritative. Merely
reducing both intervals would improve latency but retain duplicated requests and
would increase SQLite/HTTP churn.

## Contract 2: bind-mounted data and artifacts

| Container path | Host source | Access | Meaning |
| --- | --- | --- | --- |
| `/sources/dashboard` | Harness runs directory | Read-only | Experiment run data |
| `/sources/captures` | Legacy separate captures directory, if configured | Read-only | Camera/capture data |
| `/sources/<id>` | Explicit configured source | Read-only | Additional scientific inputs |
| `/runs` | `researcher.runs_dir` | Read/write | Sessions, workspaces, artifacts and SQLite |
| `/config/config.toml` | Generated private config | Read-only | Profiles, keys, policy and service token |

Each conversation uses:

```text
/runs/<session_id>/
  session.json
  workspace/
  artifacts/
  .harness/
```

Persistent service state is stored in:

```text
/runs/.researcher.sqlite3
```

SQLite contains accepted tasks, events, goals and native Claude/Codex session
bindings. WAL mode allows the service worker and HTTP requests to use the store
concurrently.

With the shared `[paths].root`, `/sources/dashboard` is
`Documents/DropLogic/Experiments`, while `/runs` defaults to
`Documents/DropLogic/.researcher/runs`. The Researcher writes there during a
task. After a terminal task, Harness copies finished artifacts into
`Experiments/<run-id>/analysis/<session-id>/artifacts/` before recording its
completion event. The per-run file browser reads those published copies, never
another experiment's workspace. Legacy data is not automatically migrated.

The Researcher is not given the Harness repository, host home directory,
Docker socket, MCP connection or BoxMini hardware tools. Consequently, this
filesystem contract permits analysis and report generation but not direct
hardware control.

## CLI boundary inside the container

The Researcher service starts one official harness per running task:

- Responses profiles use `codex exec --json` and later `codex exec resume`.
- Anthropic Messages profiles use `claude --print --output-format stream-json`
  and later `claude --resume`.

The service supervises these processes and records their native JSON events. It
does not implement another agent loop, reinterpret tool arguments, synthesize
hidden reasoning or estimate usage from visible text.

## Lifecycle guarantees

- Tasks are processed one at a time in persistent priority/FIFO order.
- Retrying the same accepted request does not duplicate it.
- Closing the browser or Harness does not stop an active Docker job.
- Harness reconciles terminal tasks after reconnecting.
- Restarting the container marks uncertain running work `interrupted`; it never
  silently replays it. Queued work remains queued.
- The launcher does not replace a reachable container while it has queued or
  running work.
- Source mounts remain read-only in both permission modes.

## Source files implementing this contract

- Host bridge and file proxy: `backend/researcher.py`
- Container HTTP service, SQLite queue and goals: `researcher/service.py`
- Official CLI supervision: `researcher/harness.py`
- Container lifecycle and bind mounts: `scripts/start_researcher.py`
- Browser client: `frontend/js/results-analysis.js`

## Core Researcher scientific guidelines

The shared context lives in `researcher/context/core_researcher/` in the Harness
repository. `manifest.json` defines its attachment order. `researcher/guidelines.py`
loads the full role, figure style, reporting rules and editable JSON palette.
`Runtime.run_task` passes exactly that file content as native harness instructions
on both new and resumed turns; `service.py` adds no instruction prose. Per-task
paths, permissions, goal and history are data in `workspace/researcher_request.json`.
The submitted user message remains unchanged. This applies to direct requests and
`researcher_submit` delegations and does not alter BoxMini operator context.

Report packages separate `inputs/`, `report/`, `figures/`, `tables/`, `data/` and
`technical/` below the published session's `artifacts/`. The context defines compact
condition/composition tables per experiment, a stable colour key, dedicated covers,
ReportLab PDF generation and rendered-page review. The Docker build includes these
files and PDF utilities; the launcher hashes them and rebuilds/restarts Researcher
when idle, preserving active jobs and session data. Existing reports are unchanged.
The paper repository holds experiment inputs and results, not the shared guidelines.

See [Researcher context](../model-context/researcher-context.md) for the attachment order and the operational instruction sources.
