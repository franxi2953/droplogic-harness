# Output paths

By default, experiments are saved under **Documents/DropLogic**. To choose another location, open **Tools → Settings → Folders**, change **Root folder**, then **Save & apply**. See the [Settings screenshot](configuration.md).

## Find an experiment's files

Each experiment has its own folder under `Runs`. Its name combines a timestamp, an experiment title and a unique suffix.

```text
Documents/DropLogic/
└── Runs/
    └── <run-id>/
        ├── run.json                  Experiment details
        ├── events.jsonl              Recorded events and tool calls
        ├── captures/                 Images, plans, recordings and exports
        ├── logs/                     Library and MCP logs
        └── analysis/
            └── <session-id>/artifacts/  Finished analysis outputs
```

Other records, such as model context and checkpoints, are also saved in the experiment folder. Files appear as the corresponding features are used.

| I want to find… | In the interface | On disk |
| --- | --- | --- |
| A saved experiment | **Runs** | `Runs/<run-id>/` |
| Images and recordings | Open the experiment's recorded artifacts | `captures/` inside its folder |
| Analysis figures, tables and reports | **Results Analysis → Session outputs** | Working outputs in the analysis session; finished deliverables are copied to the experiment's `analysis/<session-id>/artifacts/` |
| Exact configured locations | **Settings → Folders → All folder mappings** | Paths shown in Settings |

Analysis workspaces are separate from acquisition records. Core Researcher reads experiment sources through read-only mounts; the Harness copies finished deliverables back to the originating experiment. See [Results Analysis](../getting-started/results-analysis.md).

## Change the storage folder

- New experiments use the saved destination. Existing files are **not moved or deleted**.
- Existing runs remain in the current session's catalog after a Settings change. For older folders that must remain available after a restart, see the note below.
- MCP launch/runtime changes need an explicit MCP restart. Changes to analysis mounts need an analysis-container restart. [When settings take effect](configuration.md#when-do-changes-take-effect).

??? note "Keep older experiments available"

    Older `Experiments` folders under the selected data root are detected automatically. To include another historical runs folder, add `history_runs_dirs` before any TOML table in your private `config.toml`:

    ```toml
    history_runs_dirs = ["/path/to/previous/Runs"]
    ```

    Restart the Harness to load this list. The catalog reads those folders without moving their files. Keep a backup before manually relocating experiment data.

??? note "Runtime state and analysis workspaces"

    These folders also live under the data root with the default layout:

    | Folder | Contents |
    | --- | --- |
    | `Runtime/Harness/` | Shared live scene and Harness service state. |
    | `Logs/Harness/` | Shared Harness logs. |
    | `.runtime/` | Hardware recovery state and private Researcher configuration. |
    | `.researcher/runs/` | Writable analysis sessions, intermediate files and task records. |

    Keep runtime state if you need recovery, and keep analysis sessions if you need to resume their conversations. A new hardware runtime folder does not import the previous state automatically. These directories can contain credentials, model context or private experiment data.

    Existing installations may retain `Dashboard` in place of `Harness` in their runtime/log paths. Use Settings to inspect the actual locations.

??? note "Set paths manually or use separate destinations"

    For one shared data root, edit your private `config.toml`:

    ```toml
    [paths]
    root = '~/LabData/DropLogic'
    ```

    `~` expands to your home folder. Relative paths resolve beside the configuration file, including individual overrides.

    Separate destinations can be configured when needed:

    ```toml
    [paths.harness]
    runs = '/data/experiments'

    [paths.droplogic]
    captures = '/data/camera-images'
    ```

    `[paths.harness]` accepts `root`, `runs`, `logs` and `runtime`. `[paths.droplogic]` accepts `root`, `captures`, `logs` and `runtime` for the [DropLogic library](https://github.com/franxi2953/DropLogic/tree/main). Individual paths override their section's root. Explicit path settings override legacy output environment variables.

    Existing configurations with separate destinations keep them unless changed. Absolute filenames supplied to tools can write outside the experiment folder. Changing output paths does not relocate hardware calibration, drivers, models or vendor assets.

    Restart the Harness after editing its configuration file directly. For an older installation, see [configuration migration](configuration.md).
