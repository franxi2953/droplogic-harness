import json

from backend.ai_provider import compact_chat_tool_result
from backend.context_builder import encoded_json_length


def test_large_droplet_summary_preserves_every_active_id():
    droplets = [
        {
            "id": droplet_id,
            "active": droplet_id % 2 == 0,
            "current_position": [35, 57],
            "target_position": [35, 57],
            "at_target": True,
            "priority": 0,
            "shape_size": 9,
            "vital_space": 2,
        }
        for droplet_id in range(1, 101)
    ]
    active_ids = [item["id"] for item in droplets if item["active"]]
    summary = {"total_droplets": 100, "active_droplet_ids": active_ids, "droplets": droplets}
    wrapped = {
        "content": [{"type": "text", "text": json.dumps(summary, indent=2)}],
        "structuredContent": {"result": summary},
        "isError": False,
    }

    compact = compact_chat_tool_result(wrapped, 2_500, tool="droplets_summary")

    assert compact["active_droplet_ids"] == active_ids
    assert compact["droplet_details_omitted"] == 100
    assert compact["next"].startswith("Use droplet_info")
    assert encoded_json_length(compact) <= 2_500


def test_small_droplet_result_removes_duplicate_mcp_envelope():
    record = {"id": 4, "active": True, "name": "DNA", "description": "DNA in TE.", "parent_ids": [1]}
    wrapped = {
        "content": [{"type": "text", "text": json.dumps(record, indent=2)}],
        "structuredContent": {"result": record},
        "isError": False,
    }
    assert compact_chat_tool_result(wrapped, 150, tool="droplet_info") == record
