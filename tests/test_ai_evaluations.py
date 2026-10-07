from pathlib import Path

from backend.recorder import RunRecorder


def test_ai_eval_metadata_and_summary(tmp_path: Path):
    recorder = RunRecorder(
        tmp_path,
        name="AI TEST - checkpoint verification",
        metadata={
            "run_type": "ai_eval",
            "tags": ["ai-test", "reasoning"],
            "ai_eval": {"case_id": "checkpoint_verification", "status": "running"},
        },
    )
    recorder.append("mcp_tool_call", tool="plan_reservoir_extraction", arguments={})
    recorder.append("mcp_tool_call", tool="plan_move", arguments={"target": [100, 100]})
    recorder.append("mcp_tool_call", tool="transport_checkpoint_schedule", arguments={})
    recorder.append("mcp_tool_call", tool="verify_droplets", arguments={"debug": True})
    summary = recorder.list_runs()[0]
    assert summary["run_type"] == "ai_eval"
    assert "ai-test" in summary["tags"]
    assert summary["ai_eval"]["case_id"] == "checkpoint_verification"
