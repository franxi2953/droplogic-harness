from pathlib import Path
import unittest


APP_JS = Path(__file__).resolve().parents[1] / "frontend" / "app.js"


class FrontendConversationContractTests(unittest.TestCase):
    def test_metadata_only_agent_messages_are_not_rendered(self) -> None:
        source = APP_JS.read_text(encoding="utf-8")

        self.assertIn('(event.type === "agent_response" || event.type === "agent_message")', source)
        self.assertIn('!cleanAgentResponseText(event.text || event.error || "")', source)
        self.assertIn("do not render an empty assistant bubble", source)

    def test_next_guides_metadata_is_removed_only_from_visible_text(self) -> None:
        source = APP_JS.read_text(encoding="utf-8")

        self.assertIn("NEXT_GUIDES is machine-readable continuation metadata", source)
        self.assertIn(
            'value.replace(/^\\s*NEXT_GUIDES\\s*:\\s*\\[[^\\r\\n]*\\]\\s*$/gim, "").trim()',
            source,
        )

    def test_setting_goal_requires_new_composer_text_and_targets_selected_run(self) -> None:
        source = APP_JS.read_text(encoding="utf-8")

        self.assertNotIn("|| currentGoal.trim()", source)
        self.assertIn('run_id: state.selectedRunId || state.status?.run_id || ""', source)

    def test_tool_events_have_explicit_origin_category(self) -> None:
        source = APP_JS.read_text(encoding="utf-8")

        self.assertIn("toolConversationCategory(event)", source)
        self.assertIn("tool-category-badge", source)
        self.assertIn('li.dataset.toolCategory = toolConversationCategory(event)', source)

    def test_conversation_filters_stay_in_flow_without_overlapping_controls(self) -> None:
        styles = (Path(__file__).resolve().parents[1] / "frontend" / "styles.css").read_text(encoding="utf-8")

        start = styles.index(".conversation-filters {")
        end = styles.index(".filters-bar {", start)
        block = styles[start:end]
        self.assertNotIn("position: absolute", block)
        self.assertIn("align-self: flex-end", block)
        self.assertIn("width: min(360px, 100%)", block)
        self.assertIn("margin: 8px 0 0", block)
