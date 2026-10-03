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
    assert compact["full_records_omitted"] is True
    assert compact["compact_record_count"] > 0
    assert compact["columns"] == ["id", "name", "parent_ids", "top_left_corner", "shape_size", "shape", "verified"]
    assert compact["compact_droplets"][0][0] == 1
    assert compact["omitted_ids"] == list(range(compact["compact_record_count"] + 1, 101))
    assert "Query specific IDs" in compact["next"]
    assert encoded_json_length(compact) <= 2_500


def test_tight_droplet_budget_says_when_all_details_are_omitted():
    records = [{"id": droplet_id, "shape": [[1, 1]]} for droplet_id in range(1, 101)]
    wrapped = {"structuredContent": {"result": {"total_droplets": 100,
                                                 "active_droplet_ids": list(range(1, 101)),
                                                 "droplets": records}},
               "content": [{"type": "text", "text": "x" * 10_000}]}
    compact = compact_chat_tool_result(wrapped, 1_000, tool="droplets_summary")
    assert compact["droplet_details_omitted"] == 100
    assert "compact_droplets" not in compact
    assert compact["next"].startswith("Use droplet_info")


def test_requested_droplet_summary_keeps_names_descriptions_and_shape_when_they_fit():
    records = [{"id": 4, "name": "DNA", "description": "DNA template in TE.", "parent_ids": [1],
                "top_left_corner": [12, 18], "shape_size": 2, "shape": [[0, 0], [0, 1]], "verified": True}]
    wrapped = {"structuredContent": {"result": {"total_droplets": 1, "active_droplet_ids": [4],
                                                 "returned_count": 1, "detail_scope": "requested_droplets",
                                                 "requested_droplet_ids": [4], "droplets": records}},
               "content": [{"type": "text", "text": "x" * 5000}], "isError": False}
    compact = compact_chat_tool_result(wrapped, 2500, tool="droplets_summary")
    assert compact["droplets"] == records
    assert compact["droplets"][0]["description"] == "DNA template in TE."


def test_small_droplet_result_removes_duplicate_mcp_envelope():
    record = {"id": 4, "active": True, "name": "DNA", "description": "DNA in TE.", "parent_ids": [1]}
    wrapped = {
        "content": [{"type": "text", "text": json.dumps(record, indent=2)}],
        "structuredContent": {"result": record},
        "isError": False,
    }
    assert compact_chat_tool_result(wrapped, 150, tool="droplet_info") == record
