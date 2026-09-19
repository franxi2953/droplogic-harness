# Dashboard configuration

Copy `config.example.toml` to `config.toml`. Edit the existing tables rather
than adding a second `[ai]` or `[speech]` table: TOML rejects duplicate tables.
Keep credentials in your private file or in environment variables.

| Section | Purpose |
| --- | --- |
| Root `host`, `port` | Dashboard listener; root fields must precede tables |
| `[paths.dashboard]` | Runs, logs and shared runtime state |
| `[paths.droplogic]` | Captures, library logs and hardware state |
| `[ai]` | Common limits, cache policy and startup `active_profile` ID |
| `[ai.api_keys]` | Credential names referenced by profiles |
| Each `[[ai.profiles]]` | One model: ID, URL, API format and model options |
| `[mcp]`, `[mcp.env]` | DropLogic process and environment |
| `[speech]` | Optional voice input |
| `[researcher]`, `[[researcher.sources]]` | Docker analysis runtime, writable sessions, extra read-only results mounts and allowed permissions; see [Results Analysis](results-analysis.md) |

## Multiple profiles and kwargs

Double brackets append an entry to a list. A nested table refers to the most
recent list entry. For example, `[ai.profiles.chat_template_kwargs]` after the
first `[[ai.profiles]]` belongs to that first profile; after the second it
belongs to the second. Quoted keys like `[["ai"."profiles"]]` mean the same thing.

The example and migration use unquoted keys and inline kwargs for readability:

```toml
[ai]
active_profile = "local"
external_files_enabled = false
max_context_tokens = 122000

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

`max_context_tokens` is the common Dashboard input ceiling. A profile may set
a tighter limit, but cannot increase that ceiling. Cache settings apply to the
supported API format. Other advanced settings can be omitted to use defaults.

## Existing installations

Discovery order: explicit config/`COCKPIT_CONFIG`, `config.toml`, legacy
`config.local.json`, then `config.example.toml`. JSON remains readable so an
existing installation can migrate without losing endpoints or credentials.
`external_files_enabled = false` disables reading the legacy separate API/key
configuration files; it does not describe agent filesystem permissions.

To reformat an existing JSON or TOML config, preserving resolved profiles,
credentials and output folders, run:

```sh
python scripts/migrate_config_to_toml.py --source config.toml --output config.migrated.toml
```

The script never overwrites the destination or prints credentials. Review the
new file locally, retain a private backup of the old one, then use the new file
as `config.toml`. Restart Dashboard to load it. Do not replace an existing lab
config with the example: its placeholder endpoints and new output roots are
for initial setup. Legacy filesystem server entries are discarded on migration.
