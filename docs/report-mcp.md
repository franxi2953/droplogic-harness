# Report sandbox MCP

The dashboard can optionally start the official
`@modelcontextprotocol/server-filesystem` server for the current run.  Its
root is expanded from `{report_dir}` and is therefore limited to
`runs/<run_id>/artifacts/report/`; it is never the BoxMini MCP process.

A second instance may expose `{captures_dir}` with a `capture_` prefix. Its
`allowed_tools` list must contain only read/list/search operations. The
dashboard filters the advertised catalog and rejects non-advertised tool names,
so the agent cannot call `write_file`, `edit_file`, `move_file`, or directory
creation through the capture server.

Configure it under `mcp.auxiliary_servers` in the private unified
`config.local.json` file (copied from `config.example.json`):

```json
{
  "id": "report-filesystem",
  "enabled": true,
  "command": "npx",
  "args": ["--yes", "@modelcontextprotocol/server-filesystem@2026.8.31", "{report_dir}"],
  "tool_prefix": "report_"
}
```

Set `ai.external_files_enabled` to `false` when the same file also contains
the model profiles and `ai.api_keys`. The dashboard prefers `config.local.json`
automatically when present, while the older split API files remain supported
for compatibility.

The dashboard prefixes the server tools (`report_read_text_file`,
`report_write_file`, and so on), records their provenance, and stops the
auxiliary process when the run changes or the dashboard exits.  A failure to
start this optional server is logged as `auxiliary_mcp_error` and does not
replace or restart the hardware MCP.

`report_generate_run_report` is a constrained dashboard tool.  It reads only
the selected run's `events.jsonl` and writes `report.json`, `event_types.svg`
and `report.pdf` under the same report sandbox.  It is intentionally not a
general shell/Python execution endpoint.
