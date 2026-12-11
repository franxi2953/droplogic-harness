# Run reports

`report_generate_run_report` is a constrained Harness tool. It reads only
the selected run's `events.jsonl` and writes `report.json`, `event_types.svg`
and `report.pdf` into that run's `artifacts/report` folder. The Harness serves
these files through its run-scoped artifact endpoint.

The filesystem MCP integration has been removed. The Harness does not start
report/capture filesystem servers or expose general file editing or terminal
tools. Legacy `mcp.auxiliary_servers` entries are ignored; remove them from old
private configurations. No existing reports, captures or runs are deleted.

Configure output folders in `config.toml`; see [output paths](../getting-started/output-paths.md).
