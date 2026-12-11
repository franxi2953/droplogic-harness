# Harness configuration

Copy `config.example.toml` to `config.toml`. Edit the existing tables rather
than adding a second `[ai]` or `[speech]` table: TOML rejects duplicate tables.
Keep credentials in the private primary `config.toml`; the Harness Settings panel masks them in the browser.

| Section | Purpose |
| --- | --- |
| Root `host`, `port` | Harness listener; root fields must precede tables |
| `[paths]` | Optional shared data root; defaults to system Documents/DropLogic, with active runs in `Runs/<run_id>/` |
| `[paths.harness]` | Runs, logs and shared runtime state |
| `[paths.droplogic]` | Captures, library logs and hardware state |
| `[ai]` | Common limits, cache policy and startup `active_profile` ID |
| `[ai.api_keys]` | Credential names referenced by profiles |
| Each `[[ai.profiles]]` | One model: ID, URL, API format and model options |
| `[mcp]`, `[mcp.env]` | DropLogic process and environment |
| `[speech]` | Optional voice input |
| `[protocol_webhook]` | Optional signed protocol progress and handoff notifications |
| `[researcher]`, `[[researcher.sources]]` | Docker analysis runtime, writable sessions, extra read-only results mounts and allowed permissions; see [Results Analysis](../runs-and-analysis/results-analysis.md) |

## Settings in the Harness

Open **Tools → Settings** to edit the primary configuration visually. Model
profiles can be added or removed; API keys, tokens and webhook secrets are
masked, with explicit show/hide and clear controls. **Save & apply** validates
settings, writes the primary config atomically and keeps a private
`.settings-backup`. Treat run events and model context captures as private. Operator-supplied messages and tool output can contain sensitive values.

Models, API credentials, webhook notifications and capture destinations apply
without restarting hardware. An active AI request keeps its original model
and credentials until it finishes. API tests send a small model request;
**Send test notification** sends a signed webhook notification explicitly.

New runs use the saved runs folder. Existing runs remain in their original
folders and remain available in the run catalog. Changes to listener ports,
MCP launch settings or hardware runtime directories apply on the next explicit
service start. Live scene readers retain the running MCP's original path.
Docker mount folders/resources require an explicit container start; its model
credentials reload live when the analysis service supports `/configure`.
The save result lists any settings whose application has been deferred.

All APIs and model profiles belong in this main file. Legacy `apis.local.json`,
`ai_config.local.json` and `ai_auth.local.json` are not loaded. Use
`COCKPIT_CONFIG` to choose a different primary config location.

## Multiple profiles and kwargs

Double brackets append an entry to a list. A nested table refers to the most
recent list entry. For example, `[ai.profiles.chat_template_kwargs]` after the
first `[[ai.profiles]]` belongs to that first profile; after the second it
belongs to the second. Quoted keys like `[["ai"."profiles"]]` mean the same thing.

The example and migration use unquoted keys and inline kwargs for readability:

```toml
[ai]
active_profile = "local"
max_context_tokens = 130000

[[ai.profiles]]
id = "local"
label = "Local model"
base_url = "http://localhost:4000/v1"
model = "my-local-model"
wire_api = "chat_completions"
api_key_env = "LOCAL_MODEL_KEY"
chat_template_kwargs = { enable_thinking = true }

[[ai.profiles]]
id = "cloud"
label = "Cloud model"
base_url = "https://provider.example/v1"
model = "my-cloud-model"
wire_api = "responses"
api_key_env = "CLOUD_MODEL_KEY"
```

`[ai]` is not a default model. The URL belongs to each profile; `active_profile`
only selects which one starts active. The UI can switch profiles at runtime.
Older files may contain endpoint/model fields under `[ai]`; those remain
supported as legacy defaults, but new files should use profiles exclusively.
The old migrator also duplicated active-model fields there; the updated
migrator resolves them into profiles and omits the duplicate fields.

`max_context_tokens` is the common Harness input ceiling. A profile may set
a tighter limit, but cannot increase that ceiling. Cache settings apply to the
supported API format. Other advanced settings can be omitted to use defaults.

## Protocol progress webhook

Set `[protocol_webhook].enabled = true`, the HTTPS `url`, and optionally
`secret = "..."` in the private Harness configuration alongside the model
API keys. For shared installations, `secret_env` (default
`PROTOCOL_WEBHOOK_SECRET`) can provide the secret instead; the value in this file takes precedence. The webhook is silent by default: the agent or operator must explicitly call `harness_send_protocol_update`, or use the Settings test button. System startup and ordinary MCP tools therefore do not send messages unexpectedly.

Automatic forwarding can be enabled separately with
`automatic_events_enabled = true`. The category switches
`notify_start`, `notify_major_steps`, `notify_errors`, `notify_completion`,
and `notify_handoffs` select which recorded events are forwarded. These
switches do not restrict explicit notifications. The Harness sends the raw
JSON body with an HMAC-SHA256 `X-Webhook-Signature` and a unique
`X-Request-ID`; it never reports every low-level hardware action.

The optional `handoff_reminder_seconds` sends one reminder if an operator has
not answered a user handoff. It never times out or bypasses a protocol-required
manual action such as reagent injection. A snapshot is sent only when a local
capture path is explicitly supplied to the notification tool; the image is
read and encoded in the Harness webhook worker and never enters model
context. Use `visualizer_frame(..., include_base64=false, output_path=...)` to
create a Matrix or Streamer image before sending it.

## Existing installations

Discovery order: explicit config/`COCKPIT_CONFIG`, `config.toml`, legacy
`config.local.json`, then `config.example.toml`. JSON remains readable so an
existing installation can migrate without losing endpoints or credentials.
All model URLs, profiles and credentials are read from this primary file. Separate API/key files are no longer supported.

To reformat an existing JSON or TOML config, preserving resolved profiles,
credentials and output folders, run:

```sh
python scripts/migrate_config_to_toml.py --source config.toml --output config.migrated.toml
```

The script never overwrites the destination or prints credentials. Review the
new file locally, retain a private backup of the old one, then use the new file
as `config.toml`. Restart Harness to load it. Do not replace an existing lab
config with the example: its placeholder endpoints and new output roots are
for initial setup. Legacy filesystem server entries are discarded on migration.
