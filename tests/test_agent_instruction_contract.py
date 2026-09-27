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

    def test_run_notes_are_optional_brief_handoffs(self) -> None:
        instructions = DASHBOARD_AGENT_INSTRUCTIONS

        self.assertIn("Run notes are optional short handoffs", instructions)
        self.assertIn("the dashboard already saves the full event trace", instructions)
        self.assertIn("Do not delay the protocol", instructions)
        self.assertIn("do not restate the plan, status, or tool result every round", instructions)


if __name__ == "__main__":
    unittest.main()
