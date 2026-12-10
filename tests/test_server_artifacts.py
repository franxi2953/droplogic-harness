from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import server as backend_server
from backend.server import attach_saved_model_contexts, resolve_run_artifact_path


class RunArtifactPathTests(unittest.TestCase):
    def test_full_generated_run_id_resolves_stack_without_truncation(self):
        with tempfile.TemporaryDirectory() as temp:
            runs = Path(temp)
            run_id = "20000101_000000_example-long-generated-artifact-path-for-regression-fixture_00000000"
            artifact = runs / run_id / "artifacts/model_context/rounds/round.stack.json"
            artifact.parent.mkdir(parents=True)
            artifact.write_text("{}")
            self.assertEqual(resolve_run_artifact_path(runs, run_id, "artifacts/model_context/rounds/round.stack.json"), artifact.resolve())
            for invalid in ("../" + run_id, "..", "C:" + run_id, "a\\b"):
                with self.assertRaises(ValueError):
                    resolve_run_artifact_path(runs, invalid, "artifacts/model_context/rounds/round.stack.json")

    def test_custom_capture_root_requires_recorded_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            runs, run_id, run_dir = self.make_run(root)
            captures = root / "custom-images"
            captures.mkdir()
            image = captures / "image.png"
            image.write_bytes(b"image")
            with self.assertRaises(ValueError):
                resolve_run_artifact_path(runs, run_id, "", str(image), captures_dir=str(captures))
            self.write_events(run_dir, {"type": "mcp_tool_result", "result": {"artifact": {"absolute_path": str(image)}}})
            self.assertEqual(resolve_run_artifact_path(runs, run_id, "", str(image), captures_dir=str(captures)), image.resolve())
            # Neither traversal nor a symlink grants access to files outside roots.
            outside = root / "secret.txt"
            outside.write_text("private")
            self.write_events(run_dir, {"type": "mcp_tool_result", "result": {"artifact": {"absolute_path": str(outside)}}})
            with self.assertRaises(ValueError):
                resolve_run_artifact_path(runs, run_id, "", str(outside), captures_dir=str(captures))

    def make_run(self, root: Path) -> tuple[Path, str, Path]:
        runs_dir = root / "runs"
        run_id = "run-1"
        run_dir = runs_dir / run_id
        run_dir.mkdir(parents=True)
        return runs_dir, run_id, run_dir

    def write_events(self, run_dir: Path, *events: dict[str, object]) -> None:
        payload = "\n".join(json.dumps(event, ensure_ascii=True) for event in events)
        (run_dir / "events.jsonl").write_text(payload + "\n", encoding="utf-8")

    def test_run_local_artifact_still_resolves_without_event_ref(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            runs_dir, run_id, run_dir = self.make_run(root)
            artifact = run_dir / "artifacts" / "visualizers" / "frame.png"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"png")

            resolved = resolve_run_artifact_path(runs_dir, run_id, "artifacts/visualizers/frame.png")

            self.assertEqual(resolved, artifact.resolve())

    def test_legacy_model_context_artifact_is_attached_to_matching_response_round(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            _, _, run_dir = self.make_run(root)
            rounds = run_dir / "artifacts" / "model_context" / "rounds"
            rounds.mkdir(parents=True)
            artifact = rounds / "20260917T003726020247Z_001_responses_9162e175.json"
            artifact.write_text('{"model":"gpt-test","input":[]}', encoding="utf-8")
            response_time = 1789605447.0
            events = [
                {
                    "type": "agent_model_response",
                    "round": 1,
                    "t": response_time,
                    "input_tokens": 100,
                }
            ]

            enriched = attach_saved_model_contexts(events, run_dir)

            capture = enriched[0]["context_capture"]
            self.assertEqual(capture["round"], 1)
            self.assertEqual(capture["transport"], "responses")
            self.assertEqual(capture["artifact_path"], artifact.relative_to(run_dir).as_posix())
            self.assertIn('"model":"gpt-test"', capture["preview"])

    def test_existing_context_capture_is_not_replaced_by_artifact_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            _, _, run_dir = self.make_run(root)
            rounds = run_dir / "artifacts" / "model_context" / "rounds"
            rounds.mkdir(parents=True)
            (rounds / "20260917T003726020247Z_000_responses_9162e175.json").write_text(
                "{}", encoding="utf-8"
            )
            expected = {"artifact_path": "artifacts/model_context/rounds/original.json"}
            events = [
                {
                    "type": "agent_model_response",
                    "round": 0,
                    "t": 1789605447.0,
                    "context_capture": expected,
                }
            ]

            enriched = attach_saved_model_contexts(events, run_dir)

            self.assertEqual(enriched[0]["context_capture"], expected)

    def test_referenced_external_artifact_resolves(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            runs_dir, run_id, run_dir = self.make_run(root)
            capture_root = root / "captures"
            artifact = capture_root / "frame.png"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"png")
            self.write_events(
                run_dir,
                {
                    "type": "mcp_tool_result",
                    "result": {
                        "artifact": {
                            "absolute_path": str(artifact),
                            "mime_type": "image/png",
                        }
                    },
                },
            )

            with patch.dict(os.environ, {"DROPLOGIC_CAPTURE_ROOT": str(capture_root)}):
                resolved = resolve_run_artifact_path(runs_dir, run_id, "", str(artifact))

            self.assertEqual(resolved, artifact.resolve())

    def test_referenced_nested_capture_resolves(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            runs_dir, run_id, run_dir = self.make_run(root)
            capture_root = root / "captures"
            artifact = capture_root / "fam.png"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"png")
            self.write_events(
                run_dir,
                {
                    "type": "mcp_tool_result",
                    "tool": "capture_droplet_images",
                    "result": {
                        "captures": [
                            {
                                "channel": "FAM",
                                "captures": [
                                    {
                                        "absolute_path": str(artifact),
                                        "mime_type": "image/png",
                                    }
                                ],
                            }
                        ]
                    },
                },
            )

            with patch.dict(os.environ, {"DROPLOGIC_CAPTURE_ROOT": str(capture_root)}):
                resolved = resolve_run_artifact_path(runs_dir, run_id, "", str(artifact))

            self.assertEqual(resolved, artifact.resolve())

    def test_unreferenced_external_capture_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            runs_dir, run_id, run_dir = self.make_run(root)
            capture_root = root / "captures"
            artifact = capture_root / "secret.png"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"png")
            self.write_events(run_dir, {"type": "mcp_tool_result", "result": {"ok": True}})

            with patch.dict(os.environ, {"DROPLOGIC_CAPTURE_ROOT": str(capture_root)}):
                with self.assertRaisesRegex(ValueError, "Artifact file not found"):
                    resolve_run_artifact_path(runs_dir, run_id, "", str(artifact))

    def test_output_path_alone_does_not_allow_external_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            runs_dir, run_id, run_dir = self.make_run(root)
            capture_root = root / "captures"
            artifact = capture_root / "planned.png"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"png")
            self.write_events(
                run_dir,
                {
                    "type": "mcp_tool_result",
                    "result": {
                        "output_path": str(artifact),
                        "mime_type": "image/png",
                    },
                },
            )

            with patch.dict(os.environ, {"DROPLOGIC_CAPTURE_ROOT": str(capture_root)}):
                with self.assertRaisesRegex(ValueError, "Artifact file not found"):
                    resolve_run_artifact_path(runs_dir, run_id, "", str(artifact))

    def test_external_artifact_allowlist_is_cached_until_events_change(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            runs_dir, run_id, run_dir = self.make_run(root)
            capture_root = root / "captures"
            artifact = capture_root / "frame.png"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"png")
            self.write_events(
                run_dir,
                {
                    "type": "mcp_tool_result",
                    "result": {
                        "artifact": {
                            "absolute_path": str(artifact),
                            "mime_type": "image/png",
                        }
                    },
                },
            )

            with patch.dict(os.environ, {"DROPLOGIC_CAPTURE_ROOT": str(capture_root)}):
                with patch(
                    "backend.server.collect_recorded_artifact_path_keys",
                    wraps=backend_server.collect_recorded_artifact_path_keys,
                ) as collect:
                    resolve_run_artifact_path(runs_dir, run_id, "", str(artifact))
                    first_call_count = collect.call_count
                    self.assertGreater(first_call_count, 0)

                    resolve_run_artifact_path(runs_dir, run_id, "", str(artifact))
                    self.assertEqual(collect.call_count, first_call_count)

                    new_artifact = capture_root / "frame-after-log-change.png"
                    new_artifact.write_bytes(b"png")
                    self.write_events(
                        run_dir,
                        {
                            "type": "mcp_tool_result",
                            "result": {
                                "artifact": {
                                    "absolute_path": str(artifact),
                                    "mime_type": "image/png",
                                }
                            },
                        },
                        {
                            "type": "mcp_tool_result",
                            "result": {
                                "artifact": {
                                    "absolute_path": str(new_artifact),
                                    "mime_type": "image/png",
                                }
                            },
                        },
                    )

                    resolve_run_artifact_path(runs_dir, run_id, "", str(new_artifact))
                    self.assertGreater(collect.call_count, first_call_count)


if __name__ == "__main__":
    unittest.main()
