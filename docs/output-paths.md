# Output configuration

`config.toml` is the preferred private harness configuration. JSON remains
supported. Discovery order: explicit `--config`/`COCKPIT_CONFIG`, `config.toml`,
`config.local.json`, then `config.example.toml`. Never commit private credentials.
Copy `config.example.toml` for a new installation. Existing installations must
preserve their model profiles/keys and choose the existing data paths when migrating.

New installations use the system Documents folder automatically. To choose a different shared root, set:

```toml
[paths]
root = '~/LabData/DropLogic'
```

`~` expands to the user's home directory on Windows, macOS and Linux. Without an explicit root, `platformdirs` resolves the real Documents folder, including Windows redirection and Linux XDG/translated directories. Install DropLogic in the same Python environment as Harness; its dependencies include `platformdirs`. The default layout is:

```text
Documents/DropLogic/
  Runs/
    20261207T143000Z_melting-curve_a1b2c3d4/
      run.json
      events.jsonl
      captures/                  # images, plans, recordings and exports
      logs/                      # DropLogic logs, MCP stderr/lifecycle
      analysis/<session-id>/artifacts/  # completed Researcher deliverables
  .researcher/runs/              # Docker workspaces and task database
  Runtime/Harness/               # shared live scene and service state
  .runtime/                      # shared hardware recovery/Researcher credentials
```

The Runs panel accepts an experiment name. Its folder name combines a timestamp,
a short title and a random suffix, using DropLogic's run-ID generator when the current library is installed, so repeated titles stay unique. The full
name and creation time are also stored in `run.json`. Harness events, contexts,
state and reports live in that run folder. Before each MCP tool call, the
Harness routes generated captures and logs to the originating run without
reinitializing BoxMini. Agent turns stay bound to that run even if the operator
selects another run. Researcher mounts `Runs` read-only and publishes
finished artifacts back into the originating run; its writable workspace stays
outside that tree.

Harness passes the active run's `DROPLOGIC_OUTPUT_ROOT`, capture and log directories to its DropLogic child, so the library does not allocate a second default run. MCP stderr follows the run owning each call, including work pinned to an earlier run. Restarting MCP uses the selected run again. Hardware recovery state and the shared live scene stay in stable runtime storage across run changes.

Existing `Experiments` folders remain available in the history catalog; files are not moved.

Older installations can keep separate destinations:

```toml
[paths.harness]
root = 'D:\Experiments\harness'

[paths.droplogic]
root = 'D:\Experiments\droplogic'
captures = 'E:\MicroscopeImages'
```

Roots supply subdirectories; optional per-directory keys override them.
Harness accepts `runs`, `logs`, `runtime`. DropLogic accepts `captures`, `logs`,
`runtime`. Relative values resolve beside the TOML/JSON file, including individual
overrides (not relative to `root`). Explicit path-table settings override legacy
output environment variables. Existing configurations with explicit separate destinations and no `[paths].root`
retain their harness runs and DropLogic capture/log/runtime locations. Activating
the shared root does not move historical runs or import their hardware state;
back up and migrate those separately. Explicit absolute output filenames can
still write outside an experiment folder.

| Destination | Contents |
| --- | --- |
| Harness runs | events, frames/scenes, model context, API conversation/cache state, audio, checkpoints, event observers, per-run reports and artifacts |
| Harness logs | MCP stderr (defaults to runs when unspecified) |
| Harness runtime | shared live scene JSON, used by both MCP producer and harness reader |
| DropLogic captures | microscope/camera images, melting series and metadata, snapshots, videos, vision diagnostics, analysis and protocol exports |
| DropLogic logs | library debug log, planning log, front-panel trace |
| DropLogic runtime | persistent matrix state (when explicitly configured), temporary panel bitmaps and EQ settings |

The lab recovery module also stores the latest complete experiment in the
configured DropLogic runtime directory. Checkpoint exports and reads of relative
filenames use `captures/plans`; absolute checkpoint paths remain unchanged.

The harness passes resolved paths to its DropLogic child process. It does not
import or initialize BoxMini to configure directories. Configured capture files
remain viewable via `/run-artifact` only when referenced by that run's log.

Filesystem MCP integration has been removed. Output path configuration grants
no host filesystem or terminal tool to the control agent. The constrained
run-summary generator and recorded artifact downloads remain available.
[Results Analysis](results-analysis.md) adds a separate Docker agent with
read-only source mounts, a writable analysis directory, and a file browser.

Restart the harness to apply configuration changes. Configure DropLogic before
constructing the system; active objects keep their destinations. No old run,
capture or checkpoint is moved or deleted automatically. When changing the runs
folder, old runs are visible only if copied there or the old setting is restored.
Choosing a new DropLogic runtime directory starts a new state store; it does not
automatically import a legacy matrix sidecar or energize electrodes.

For an existing installation, `python scripts/migrate_config_to_toml.py --source
config.local.json --output config.toml` merges resolved model profiles and
credentials into a private TOML and keeps the current output folders. It refuses to overwrite an existing destination.

Hardware calibration, DLL/model inputs and vendor assets remain in their existing
input locations. The machine-wide hardware ownership lock remains in the OS temp
directory so two configs cannot evade the single-hardware-owner check. Console
redirection by a Windows scheduled task/launcher and third-party package caches
are controlled by those external programs, not by these output settings.
