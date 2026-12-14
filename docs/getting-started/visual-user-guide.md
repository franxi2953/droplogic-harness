# Visual user guide

<iframe class="dl-diagram" src="../../user-guide-assets/interface-map.html" title="Real Harness screenshots with numbered, interactive explanations" width="100%" height="1000" loading="lazy"></iframe>

[Open the screenshot tour in its own page](../user-guide-assets/interface-map.html).

## Start and connect

1. Follow [Installation and first steps](installation.md), then open <http://127.0.0.1:8787>.
2. Open **Laboratory → Start MCP**, then check **Runtime Status**. This connects the Harness to the [DropLogic MCP server](https://github.com/franxi2953/DropLogic/tree/main).
3. When the configured equipment is ready, use **Initialize BoxMini**.

Keep the server terminal open. **Ctrl+C** stops the Harness and its MCP process.

## Work with an experiment

- **Runs** opens saved experiments or creates a **New Run**. Viewing history is separate from **Make active**, which changes the active experiment.
- **Main Control** shows the camera, matrix, state and conversation. The control agent can operate experiment tools.
- In the lower-left panel, select **Timeline** to inspect recorded frames. **Go Live** returns to the executing frame. **Stop Recording** stops recording, not the hardware.
- **Tools → Context Analysis** shows recorded model calls and their context. **Tools → Controls & Shortcuts** explains matrix and timeline gestures.

??? note "Saved experiments and conversation history"

    Open **Runs** and select an experiment to inspect its saved records. **Active run** returns to the experiment currently in use; **Make active** changes which experiment receives subsequent work.

    The conversation scrolls independently of the camera and matrix. Use **Jump to beginning** and **Jump to latest** to navigate it. Older messages load as needed; incoming events preserve your reading position and expanded tool results.

??? note "Timeline and plan execution"

    Select **Timeline** in the lower-left panel. **Time** and **Frames** change its scale. Use the wheel to zoom, **Shift+wheel** to pan and drag to scrub history. **Go Live** returns to the currently executing frame.

    Inspecting a saved frame or a movement plan does not execute it. **Plan Executor → Play** runs planned frames; **Pause** pauses execution. **Stop Recording** only controls timeline recording.

??? note "Matrix gestures and droplet history"

    Use the wheel to zoom and drag to pan the matrix. Click a droplet to open its action menu. Choose **Move**, then select a destination to request a movement plan. Review the plan before running it with **Plan Executor**.

    **Droplets** opens the lineage graph. Search by name or ID, select a droplet, then use **View in Matrix** to locate it. In the graph, wheel zooms and background drag pans.

    **Tools → Controls & Shortcuts** lists the current gestures, including queued waypoints and electrode painting.

## Analyze saved results

[Configure Results Analysis](../getting-started/results-analysis.md) once, including Docker and a supported model. Start its service with `python scripts/start_researcher.py`.

1. Select an experiment in **Runs** and open **Results Analysis**. Check **Researcher online**.
2. Use **Files & results → Source → This experiment** to browse its records. Click a file to preview it.
3. Choose an **Analysis session** or press **+** for a new conversation. Select the model and permissions, enter your question, then **Send**.
4. Open **Session outputs** for the generated figures, tables and reports. Select a file to preview or download it.

**Core Researcher** analyzes saved measurements in Docker; the control agent handles experiment execution. Source files are mounted read-only. **Full container** permits shell commands and edits in shared analysis folders; **Read files only** restricts the agent. See [Results Analysis](../getting-started/results-analysis.md) for permissions and setup, and [Researcher context](../model-context/researcher-context.md) for its instructions.

## If a panel is empty

| What you see | What to check |
| --- | --- |
| No camera or matrix frame | **Laboratory → Runtime Status**, MCP connection and hardware configuration. |
| **Researcher offline** | Docker, the Results Analysis configuration and `scripts/start_researcher.py`. |
| **Send** disabled | Selected experiment, model, credentials, prompt and service status. |
| Missing output | Task completion and **Session outputs**. A partial reply does not guarantee a finished report. |
