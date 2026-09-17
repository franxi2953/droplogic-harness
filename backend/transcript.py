"""Provider-neutral causal boundaries for context compaction.

Never remove just one result from a parallel tool batch, or rewrite signed
reasoning while trimming history. Budget enforcement decides how many complete
units to keep, not which pieces of an exchange look expendable.
"""
from __future__ import annotations

from typing import Any


def exchange_groups(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    groups: list[list[dict[str, Any]]] = []
    group: list[dict[str, Any]] = []
    pending: set[str] = set()
    for item in items:
        group.append(item)
        calls: list[str] = []
        results: list[str] = []
        if item.get("type") == "function_call":
            calls.append(str(item.get("call_id")))
        elif item.get("type") == "function_call_output":
            results.append(str(item.get("call_id")))
        for call in item.get("tool_calls") or []:
            calls.append(str(call.get("id")))
        if item.get("role") == "tool":
            results.append(str(item.get("tool_call_id")))
        content = item.get("content")
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    calls.append(str(block.get("id")))
                elif block.get("type") == "tool_result":
                    results.append(str(block.get("tool_use_id")))
        pending.update(calls)
        pending.difference_update(results)
        # Responses reasoning items belong with the action they precede.
        if not pending and item.get("type") != "reasoning":
            groups.append(group)
            group = []
    if group:
        groups.append(group)
    return groups
