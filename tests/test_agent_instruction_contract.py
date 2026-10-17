from __future__ import annotations

import sys
import types
import unittest


sys.modules.setdefault("httpx", types.SimpleNamespace(Response=object))

from backend.ai_provider import DASHBOARD_AGENT_INSTRUCTIONS


class AgentInstructionContractTests(unittest.TestCase):
    def test_agent_advances_one_confirmed_mcp_step_at_a_time(self) -> None:
        instructions = DASHBOARD_AGENT_INSTRUCTIONS

        self.assertIn("most recent MCP result first", instructions)
        self.assertIn("single immediate unmet requirement", instructions)
        self.assertIn("Reason as far ahead as necessary", instructions)
        self.assertIn("required_next_tool and recommended_status_call", instructions)
        self.assertIn("do not repeatedly enumerate or re-plan the entire protocol", instructions)

    def test_whole_chip_request_remains_active_for_the_protocol(self) -> None:
        instructions = DASHBOARD_AGENT_INSTRUCTIONS

        self.assertIn("preserve whole_chip_camera for every segment", instructions)
        self.assertIn("do not switch back to follow_droplets", instructions)

    def test_visual_frame_is_only_requested_when_pixels_need_interpretation(self) -> None:
        instructions = DASHBOARD_AGENT_INSTRUCTIONS

        self.assertIn("only when you genuinely need to interpret visual pixels", instructions)
        self.assertIn("confirm that a photo was captured correctly", instructions)
        self.assertIn("Use such confirmation captures cautiously", instructions)
        self.assertIn("image attachments may add provider vision tokens or cost", instructions)

    def test_scientific_pdf_objective_requires_researcher_completion(self) -> None:
        instructions = DASHBOARD_AGENT_INSTRUCTIONS

        self.assertIn("acquisition is not completion", instructions)
        self.assertIn("call researcher_submit", instructions)
        self.assertIn("researcher_task_finished", instructions)
        self.assertIn("not a substitute for scientific result analysis", instructions)

        from pathlib import Path

        guide = (Path(__file__).resolve().parents[1] / "context/boxmini/harness-mode.md").read_text(encoding="utf-8")
        self.assertIn("acquisition is complete at the accepted handoff", guide)
        self.assertIn("researcher_task_finished", guide)

    def test_run_notes_are_optional_brief_handoffs(self) -> None:
        instructions = DASHBOARD_AGENT_INSTRUCTIONS

        self.assertIn("Run notes are exceptional", instructions)
        self.assertIn("By default do not list, read, or write notes", instructions)
        self.assertIn("if the user explicitly asks", instructions)
        self.assertIn("Do not delay the protocol", instructions)
        self.assertIn("do not restate the plan, status, or tool result every round", instructions)

    def test_dashboard_guide_matches_exceptional_notes_policy(self) -> None:
        from pathlib import Path

        guide = (Path(__file__).resolve().parents[1] / "context/boxmini/harness-mode.md").read_text(encoding="utf-8")
        self.assertIn("exceptional run-local researcher handoffs", guide)
        self.assertIn("Default to no run-note calls", guide)
        self.assertIn("user explicitly asks", guide)

    def test_dashboard_current_state_is_fresh_and_authoritative(self) -> None:
        instructions = DASHBOARD_AGENT_INSTRUCTIONS
        self.assertIn("rebuilds CURRENT_STATE immediately before each model round", instructions)
        self.assertIn("do not re-query them just to rediscover them", instructions)

        from pathlib import Path

        guide = (Path(__file__).resolve().parents[1] / "context/boxmini/harness-mode.md").read_text(encoding="utf-8")
        self.assertIn("including matrix voltage", guide)
        self.assertIn("do not ask for them again", guide)

    def test_long_term_memory_is_small_and_cross_run(self) -> None:
        instructions = DASHBOARD_AGENT_INSTRUCTIONS
        self.assertIn("LONG_TERM_MEMORY", instructions)
        self.assertIn("long_term_memory_edit", instructions)
        self.assertIn("never store live state, plans", instructions)
        from pathlib import Path

        guide = (Path(__file__).resolve().parents[1] / "context/boxmini/harness-mode.md").read_text(encoding="utf-8")
        self.assertIn("persistent scratchpad shared by every Harness run", guide)
        self.assertIn("1,000 characters", guide)

    def test_both_dashboard_guides_distinguish_all_three_storage_scopes(self) -> None:
        from pathlib import Path
        from backend.long_term_memory import tools
        from backend.run_notes import tools as run_note_tools

        root = Path(__file__).resolve().parents[1]
        for relative in ("context/harness-instructions.md", "context/boxmini/harness-mode.md"):
            guide = (root / relative).read_text(encoding="utf-8")
            with self.subTest(guide=relative):
                for tool in [*tools(), *run_note_tools()]:
                    self.assertIn(tool["name"], guide)
                self.assertNotIn("long_term_memory_write", guide)
                self.assertIn("cold archive", guide)
                self.assertIn("run-local", guide)
                self.assertIn("1,000 characters", guide)
                self.assertIn("HEAP compaction", guide)

    def test_droplet_identity_and_active_goal_continuation_are_pinned(self) -> None:
        instructions = DASHBOARD_AGENT_INSTRUCTIONS
        self.assertIn("set_droplet_metadata", instructions)
        self.assertIn("droplets_summary(droplet_ids=[...])", instructions)
        self.assertIn("never stop silently", instructions)
        from pathlib import Path

        guide = (Path(__file__).resolve().parents[1] / "context/boxmini/harness-mode.md").read_text(encoding="utf-8")
        self.assertIn("indicative short one-word", guide)
        self.assertIn("continue from `CURRENT_STATE`", guide)


if __name__ == "__main__":
    unittest.main()
