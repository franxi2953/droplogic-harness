# Calibration imports and model handoff

This change keeps the existing HEAP layout, compaction algorithm, budgets,
resource selection, discovery and cache markers. It fixes two boundaries only:
importing UI events and handing the existing context to a different profile.

## UI event import

`context_events.py` excludes calibration operations by explicit `via`, `source`,
provenance, or the `calibration_` operation prefix. The operator event log stays
complete. Other external tool results use the existing canonical MCP projection
so JSON text and structured output are not imported twice. Additional evidence,
errors and artifact references remain available. Saved raw imports are cleaned
when loaded; native agent exchanges and compacted summaries are preserved.

## Model/profile handoff

`context_transfer.py` wraps HEAP persistence with one authoritative
`artifacts/model_context/responses/run-memory.json` snapshot per run. Profile
copies continue to exist. The snapshot contains the same HEAP fields, including
the compacted checkpoint, retained entries/resources, event cursor and pending
calls. At upgrade, the most advanced saved profile is adopted without replaying
the entire log. The snapshot's run ID is checked before use.

On a profile change, a deterministic adapter converts the retained wire entries
to the destination provider format. It preserves user corrections, messages,
accessible reasoning, tool call/result IDs, images and artifact references.
Signed/encrypted reasoning is archived off-context in `responses/handoffs/`.
The historical summary, instructions, resources and compaction epoch are carried
over unchanged. Switching back uses the latest run snapshot, not the old profile
copy. Provider cache reuse is outside the scope of this change.

An unresolved tool call blocks loading or switching. It is never retried by the
adapter. Unsupported wire blocks and incompatible run IDs fail before writing
any new state. Shared snapshots are saved atomically before profile copies.

## Offline tests

Run `python -m pytest -q tests/test_context_transfer.py tests/test_external_context_events.py` to check provider handoff and external event import with local fixtures.
