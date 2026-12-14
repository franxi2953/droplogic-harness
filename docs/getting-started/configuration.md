# Configuration

Open **Tools → Settings**, change the settings you need, then select **Save & apply**. Your settings and credentials are stored in the private `config.toml` file; keys are masked in the interface.

<iframe class="dl-diagram" src="../../user-guide-assets/interface-map.html?view=settings&amp;only=settings" title="Settings screenshot with numbered explanations" width="100%" height="1000" loading="lazy"></iframe>

[Open the Settings screenshot](../user-guide-assets/interface-map.html?view=settings&only=settings).

## What do you want to change?

| Task | Where to go |
| --- | --- |
| Add a model or API key | **AI & APIs**. Add a profile, enter its endpoint, model and credentials. [Model selection](../getting-started/configuration.md#model-profiles). |
| Choose where experiments are saved | **Folders → Root folder**. Existing experiments stay in their original folders. [Output paths](output-paths.md). |
| Enable Core Researcher | **Runtime → Results analysis**. Docker and a supported model are required. [Results Analysis setup](../getting-started/results-analysis.md). |
| Change the MCP connection | **Runtime → Hardware MCP launch**. The default installation needs no changes. See the custom MCP note below. |
| Connect Telegram | **Notifications → Telegram**. Enter the bot token and private chat ID, test the connection, then save. [Telegram setup](../other-settings/notifications.md#connect-your-private-chat). |

**Reload** discards unsaved edits and reads the saved configuration. **Save & apply** validates and saves your changes, keeping a private `.settings-backup`. Its result tells you which changes need a restart.

## Model profiles

In **AI & APIs**, add a profile with a distinct ID, provider URL, wire API and a model ID supported by that endpoint. Models can be available through several API services. Use the endpoint's current catalog for the model name.

Select an `api_key_env` environment variable or a named private key from `ai.api_keys`. Select the profile for the next turn; a running request keeps its existing configuration. Testing a profile makes a model request and can incur charges. [Prompt caching](../model-context/prompt-caching.md) explains cache modes and their provider differences.

## When do changes take effect?

| Change | Takes effect |
| --- | --- |
| Model or API key | On the next model request. A request already running keeps its original settings. |
| Notification options, Telegram connection or capture destinations | After **Save & apply**. The webhook destination URL is changed in the private file and requires a Harness restart. |
| Experiment folder | For new runs. Existing records remain in their original folders. |
| Harness host or ports | After restarting the Harness. |
| MCP command or hardware runtime folders | After explicitly restarting MCP. |
| Researcher mount folders or container resources | After restarting the analysis container. Model credentials can reload live when its service supports configuration updates. |

## Notifications and Harness MCP tools

[Webhooks and Telegram](../other-settings/notifications.md) covers external updates and the optional messaging connection. [Harness MCP tools](../other-settings/harness-tools.md) explains operator questions, event waits, notes, images and analysis tasks.

## Advanced options

??? note "Edit config.toml manually"

    If you do not have a private configuration yet, copy `config.example.toml` to `config.toml`. Edit existing tables: TOML rejects duplicate `[ai]` or `[mcp]` tables. Root fields such as `host` and `port` go before any table.

    | Section | Controls |
    | --- | --- |
    | `[paths]` | Shared data root; defaults to the system Documents folder under `DropLogic`. |
    | `[paths.harness]`, `[paths.droplogic]` | Harness and [DropLogic](https://github.com/franxi2953/DropLogic/tree/main) output and runtime folders. |
    | `[ai]` | Active profile and shared context/cache limits. |
    | `[ai.api_keys]`, `[[ai.profiles]]` | Named credentials and model profiles. |
    | `[mcp]`, `[mcp.env]` | MCP command, arguments and environment. |
    | `[researcher]`, `[[researcher.sources]]` | Analysis service and additional read-only sources. |
    | `[speech]` | Optional voice input. |
    | `[protocol_webhook]` | Optional progress notifications. |
    | `[telegram]` | Optional Telegram adapter configuration. |

    Each `[[ai.profiles]]` adds a model profile; its URL and model belong to that profile. `[ai].active_profile` selects the startup profile by ID. Nested tables belong to the most recent profile. A profile can lower `max_context_tokens`, but cannot exceed the shared Harness ceiling.

    Restart the Harness after editing the file directly. To use a different file, start with `python backend/server.py --config /path/to/config.toml` or set `COCKPIT_CONFIG`.

??? note "Use a custom MCP location or Python environment"

    The defaults use the Harness Python environment and a sibling [DropLogic checkout](https://github.com/franxi2953/DropLogic/tree/main). For a different checkout, set `DROPLOGIC_REPO` before starting the Harness. For another interpreter, change `[mcp].command`.

    The filename after `--config` in `[mcp].args` selects the hardware JSON configuration, separate from the Harness TOML file. See the [installation note](installation.md) for examples. Restart MCP to apply launch changes.

??? note "Migrate an existing installation"

    Configuration discovery order is: explicit `--config` or `COCKPIT_CONFIG`, `config.toml`, legacy `config.local.json`, then `config.example.toml`. Separate `apis.local.json`, `ai_config.local.json` and `ai_auth.local.json` files are not loaded.

    To convert an existing JSON or TOML file while preserving resolved profiles, credentials and output folders:

    ```sh
    python scripts/migrate_config_to_toml.py --source config.toml --output config.migrated.toml
    ```

    The script does not overwrite its destination or print credentials. Review the result locally, keep a private backup, then use it as `config.toml` and restart Harness. Do not replace an existing lab configuration with the example. Legacy filesystem server entries are discarded during migration.
