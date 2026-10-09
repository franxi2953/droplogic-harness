from __future__ import annotations

import tempfile
from pathlib import Path

from backend.config import AiConfig, load_config
from backend.context_heap import HeapSession
from backend.goals import goal_status_from_events
from backend.heap_provider import fixed_system_budget


def test_goal_limit_and_system_budget_are_configurable() -> None:
    config = load_config(
        raw_config={
            "ai": {
                "goal_max_chars": 7200,
                "system_token_limit": 9100,
            }
        },
        apply_environment=False,
    )

    assert config.ai.goal_max_chars == 7200
    assert config.ai.system_token_limit == 9100
    status = goal_status_from_events([], max_chars=config.ai.goal_max_chars)
    assert status["max_chars"] == 7200


def test_initial_goal_tokens_are_added_once_to_fixed_system_budget() -> None:
    config = AiConfig(system_token_limit=8000)
    first = fixed_system_budget(config, "Goal A " * 40)

    assert first["goal_tokens"] > 0
    assert first["token_limit"] == 8000 + first["goal_tokens"]

    # A replacement goal may have a different size, but the HEAP session keeps
    # the run-start allocation fixed rather than recalculating it per request.
    identity = {"session_key": "run:test", "model": "test"}
    session = HeapSession(identity)
    session.system_base_token_limit = first["base_token_limit"]
    session.system_goal_tokens = first["goal_tokens"]
    session.system_token_limit = first["token_limit"]
    replacement = fixed_system_budget(config, "A much longer replacement goal " * 400)
    assert replacement["token_limit"] != first["token_limit"]
    assert session.system_token_limit == first["token_limit"]


def test_system_budget_metadata_survives_heap_restore() -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "session.heap.json"
        identity = {"session_key": "run:test", "model": "test"}
        session = HeapSession(identity, path)
        session.system_base_token_limit = 8000
        session.system_goal_tokens = 37
        session.system_token_limit = 8037
        session.save()

        restored = HeapSession(identity, path)
        assert restored.system_base_token_limit == 8000
        assert restored.system_goal_tokens == 37
        assert restored.system_token_limit == 8037
