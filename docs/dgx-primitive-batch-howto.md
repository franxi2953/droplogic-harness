# DGX primitive batch runner

Current reviewed runner: `docs/dgx-primitive-batch-20261015-reviewed-v5.py`.
Earlier source: `docs/dgx-primitive-batch-20261014-p2-p3.py`.

The runner is an operator script that runs on the laboratory Windows computer.
It talks to the existing Dashboard WebSocket at `ws://127.0.0.1:8788` and selects
the `dgx-gateway` profile (`dgx-auto`). It executes replicas sequentially.

## Launch

From the Dashboard repository on the lab, with the Dashboard and MCP already running:

```powershell
$python = 'C:\Users\example\AppData\Local\Programs\Python\Python313\python.exe'
& $python -u .\docs\dgx-primitive-batch-20261015-reviewed-v5.py --primitives 3 --repetitions 3 --deployment-record .\docs\dgx-p3-rep3-deployment-20261015.json
```

The `--deployment-record` argument is optional for other batches. For this restart,
it identifies both the gateway deployment that removed the 12-guide limit and
the Dashboard completion-provenance correction installed before replica 3.
The default schedule is three replicas each of primitives 2 and 3. Use
`--primitives 3` for P3 only. A single supervisor owns the ledger lock.

The saved ledger is:
`C:\Users\example\Documents\DropLogic\Experiments\LNT-DGX-20261014-p2-p3-results.json`.
The runner skips any replica already recorded as counted, including failed ones.
Restarting the supervisor resumes its current matching trial after a transport
disconnect. A new trial begins only when the current trial has a terminal result.
Resetting replicas requires archiving and removing their old ledger records and
selecting a different run; relaunching the supervisor alone does not reset them.

For unattended execution, the lab task
`DropLogic-DGX-LNT-20261015-reviewed` runs a PowerShell wrapper and writes
`docs/dgx-primitive-batch-20261015-reviewed.log`. Its installed wrapper determines
which reviewed runner version and arguments are active. The task has no automatic
trigger and is started explicitly.

## What each trial does

1. Waits for the lab to be idle, creates a new Dashboard run and records provenance.
2. Clears the simulated droplet state, executor plan and electrode matrix, then
   selects the whole-cartridge camera view.
3. Submits the primitive prompt as a goal through the DGX profile.
4. Checks progress every 20 seconds. Event waits for real execution are allowed.
   It retries transient API errors twice and records persistent planning or guide
   failures as failed trials.
5. Saves a runtime checkpoint and validates actual applied frames, fresh creation
   of six blocks, final footprints, separation and required primitive operations.
   P3 also requires four run-owned images at 30/35/40/45 C and a final explicit
   return to the 30 C setpoint.
6. Writes `artifacts/dgx-trial-result.json` in the run and appends its result to
   the shared ledger before starting the next replica.

These are physical BoxMini electrode playback tests with simulated droplets.
P3 uses five-second timed temperature holds without requiring stabilization.
The evidence represents applied electrode plans; it does not establish liquid
motion or a biological melting measurement.

The v5 operator retains the earlier isolation and custom merge/mix/split event
checks. It unwraps actual MCP response envelopes, checks all six original blocks
for the required 2×2 footprint, and accepts an own successful thermal terminal
event with verified metadata and images without requiring a redundant status poll.

## Status and stopping

```powershell
& $python .\docs\dgx-primitive-batch-20261015-reviewed-v5.py --status
Get-Content .\docs\dgx-primitive-batch-20261015-reviewed.log -Tail 20
```

To stop the supervisor from starting further trials, create
`LNT-DGX-20261014-p2-p3-results.STOP` next to the ledger. It exits at its next
poll and leaves the active run running. Remove that file before resuming the
supervisor. To pause the experiment itself, pause its goal and active execution
in the Dashboard as well. Switching the selected run also stops supervision.

Trial setup and supervision do not restart Dashboard, MCP or model servers.
Gateway deployments happen before trials and are recorded separately.
