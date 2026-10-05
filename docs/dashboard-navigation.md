# Dashboard navigation and conversation history

- The droplet family uses ordinary wheel zoom, background drag to pan, or middle/Ctrl drag over nodes. Metadata updates preserve the current zoom and scroll. Clicking a droplet in the matrix opens its family with that ID selected.
- A matrix drag must be held for at least 300 ms and move at least four pixels. Releasing it opens a destination confirmation; Enter confirms and Escape/Delete cancels. Confirmation requests a SIPP plan, rather than executing hardware frames. The preview is checked against current occupancy before submitting. Background drag still selects a group, and dragging a member of that group preserves relative positions.
- The conversation owns a separate viewport. Its jump button sits at the bottom left. Incoming events preserve the first visible event and its pixel offset, and unchanged message nodes retain expanded results/details. Older messages are loaded on request.
- `run_loaded` first supplies an 80-event tail, `history_pending`, and a unique `history_load_id`. Reading that tail seeks backward through JSONL chunks instead of decoding the entire run. The initial status excludes expensive goal/run-log history scans. Chart/photo/context enrichment follows as `run_history_supplement`, outside the event loop; the frontend accepts it only for the same run and load ID. It never replaces live messages or resets scroll. Older event pages use the same bounded tail reader and Windows sharing-lock retries.
- The streamer shows its source image until the adjusted canvas has rendered successfully. An unavailable snapshot must not cover a valid direct stream with an empty canvas.

Validation: `npm test`, `npm run test:lineage`, `npm run test:navigation`, and `python -m pytest tests/test_run_event_window.py tests/test_dashboard_guards.py -q`. Navigation tests use a fake WebSocket; no hardware commands are issued.

Deployment: static assets activate on browser reload. Backend changes require a dashboard restart; the current dashboard owns the MCP subprocess, so that restart must be coordinated with the lab operator. Preserve the lab's existing context-inspector edits when updating the repository.
