from __future__ import annotations

import tempfile
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.mcp_client import McpStdioClient
from backend.output_layout import data_root, run_capture_dir, run_log_dir
from backend.recorder import RunRecorder
from backend.researcher import ResearcherBridge, resolve_settings


def test_default_data_root_survives_missing_home_environment() -> None:
    with patch("backend.output_layout.user_documents_path", side_effect=RuntimeError("No home")):
        with patch.dict("os.environ", {}, clear=True):
            assert data_root() == Path.cwd() / "Documents" / "DropLogic"


def test_default_data_root_uses_system_documents_folder(tmp_path) -> None:
    with patch("backend.output_layout.user_documents_path", return_value=tmp_path / "Documentos"), \
            patch.dict("os.environ", {}, clear=True):
        assert data_root() == tmp_path / "Documentos" / "DropLogic"


def test_default_config_and_library_share_run_identity(tmp_path) -> None:
    import pytest
    output_paths = pytest.importorskip("droplogic.output_paths")
    from backend.config import load_config
    with patch("backend.output_layout.user_documents_path", return_value=tmp_path), \
            patch.dict("os.environ", {}, clear=True):
        config = load_config(str(tmp_path / "absent.toml"), apply_environment=False)
    assert config.unified_output
    assert Path(config.runs_dir) == tmp_path / "DropLogic" / "Runs"
    with patch.object(output_paths, "create_run_id", return_value="library-run-identity"):
        run = RunRecorder(Path(config.runs_dir), name="Shared run")
    assert run.run_id == "library-run-identity"


def test_old_experiments_stay_in_history_while_new_runs_use_runs_directory(tmp_path) -> None:
    from backend.config import load_config
    legacy = tmp_path / "Experiments"
    legacy.mkdir()
    with patch.dict("os.environ", {}, clear=True):
        config = load_config(str(tmp_path / "config.toml"), raw_config={"paths": {"root": str(tmp_path)}})
    assert Path(config.runs_dir) == tmp_path / "Runs"
    assert str(legacy) in config.history_runs_dirs


def test_launcher_log_directory_uses_the_active_run(tmp_path, capsys) -> None:
    from backend.config import CockpitConfig
    from scripts.run_log_directory import main
    run = RunRecorder(tmp_path / "Runs", name="Active experiment")
    config = CockpitConfig(runs_dir=str(run.runs_dir))
    with patch("scripts.run_log_directory.load_config", return_value=config):
        main()
    assert Path(capsys.readouterr().out.strip()) == run.run_dir / "logs"
    assert RunRecorder.remembered_run_id(run.runs_dir) == run.run_id


def test_mcp_process_and_harness_share_outputs_across_runs_and_restart(tmp_path) -> None:
    import pytest
    output_paths = pytest.importorskip("droplogic.output_paths")
    from backend.config import CockpitConfig
    from backend.server import CockpitApp
    data = tmp_path / "DropLogic"
    config = CockpitConfig(
        data_root=str(data), runs_dir=str(data / "Runs"),
        runtime_dir=str(data / ".runtime"), logs_dir=str(data / ".runtime/logs"),
        captures_dir=str(data / "Runs"), unified_output=True,
    )
    config.researcher = {"enabled": False, "runs_dir": str(data / ".researcher"), "sources": []}
    app = CockpitApp(config)
    client = app.mcp
    client.command = sys.executable
    client.args = [str(Path(__file__).parent / "fixtures/mcp_output_paths_server.py")]
    library_root = Path(output_paths.__file__).resolve().parents[1]
    client.env["PYTHONPATH"] = str(library_root)
    client.env["PYTHONDONTWRITEBYTECODE"] = "1"
    for key in ("SDL_VIDEODRIVER", "SDL_AUDIODRIVER"):
        client.env[key] = "dummy"
    client.env["MPLBACKEND"] = "Agg"
    first = app.recorder
    assert client.env["DROPLOGIC_OUTPUT_ROOT"] == str(first.run_dir)
    assert Path(client.errlog_path).parent == first.run_dir / "logs"

    async def capture(label, recorder):
        response = await client.call_tool("capture_sample", {"label": label})
        result = response.get("structuredContent") or json.loads(response["content"][0]["text"])
        assert Path(result["paths"]["root"]) == recorder.run_dir
        assert Path(result["capture"]).parent == recorder.run_dir / "captures"
        log = recorder.run_dir / "logs/droplogic_debug.log"
        assert label in log.read_text()
        stderr = recorder.run_dir / "logs/mcp.stderr.log"
        for _ in range(100):
            if stderr.is_file() and label in stderr.read_text():
                break
            await asyncio.sleep(0.01)
        assert label in stderr.read_text()
        return result

    async def exercise():
        try:
            await client.start()
            initial = await capture("run-a", first)
            second = RunRecorder(first.runs_dir, name="Second run")
            app._switch_run(second)
            following = await capture("run-b", second)
            assert initial["recovery"] == following["recovery"]
            # Background work retains the run where it started.
            token = app._run_recorder_context.set(first)
            try:
                await capture("run-a-background", first)
            finally:
                app._run_recorder_context.reset(token)
            await client.stop()
            await client.start()
            resumed = await capture("run-b-restarted", second)
            assert resumed["recovery"] == initial["recovery"]
        finally:
            await client.stop()
    asyncio.run(exercise())


def test_run_folder_uses_title_and_collision_resistant_id() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory) / "Experiments"
        first = RunRecorder(root, name="IVT melting curve")
        second = RunRecorder(root, name="IVT melting curve")
        assert first.run_id != second.run_id
        assert "ivt-melting-curve" in first.run_id
        assert first.read_metadata()["name"] == "IVT melting curve"
        assert run_capture_dir(root, first.run_id) == first.run_dir / "captures"
        assert run_log_dir(root, first.run_id) == first.run_dir / "logs"


def test_shared_memory_directory_is_not_discovered_as_a_run() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory) / "Experiments"
        run = RunRecorder(root, name="Real experiment")
        memory = root / ".agent-memory"
        memory.mkdir()
        (memory / "calibration.md").write_text("stable fact", encoding="utf-8")
        unrelated = root / "analysis-cache"
        unrelated.mkdir()
        (unrelated / "notes.txt").write_text("support data", encoding="utf-8")

        assert RunRecorder.latest_run_id(root) == run.run_id
        assert [item["run_id"] for item in run.list_runs()] == [run.run_id]
        (root / ".last_run").write_text(".agent-memory", encoding="utf-8")
        assert RunRecorder.open_latest_or_create(root).run_id == run.run_id


def test_mcp_changes_run_output_before_each_cross_run_tool_call() -> None:
    calls = []

    class Session:
        async def call_tool(self, name, arguments, **_kwargs):
            calls.append((name, arguments))
            return SimpleNamespace(isError=False)

    client = McpStdioClient("python", [])
    client._session = Session()
    current = ["/tmp/run-a/captures", "/tmp/run-a/logs"]
    client.run_output_provider = lambda: current
    async def exercise():
        await client.call_tool("capture_droplet_images")
        await client.call_tool("matrix_summary")
        current[:] = ["/tmp/run-b/captures", "/tmp/run-b/logs"]
        await client.call_tool("capture_droplet_images")

    import asyncio
    asyncio.run(exercise())
    assert [name for name, _ in calls] == [
        "configure_run_output", "capture_droplet_images", "matrix_summary",
        "configure_run_output", "capture_droplet_images",
    ]
    assert calls[3][1]["captures"] == "/tmp/run-b/captures"


def test_researcher_publishes_outputs_into_originating_experiment() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        runs = root / "Experiments"
        run = RunRecorder(runs, name="Melting curve")
        session = "session-a"
        source = root / ".researcher" / "runs" / session / "artifacts"
        source.mkdir(parents=True)
        (source / "report.pdf").write_bytes(b"pdf")
        (source / "movie.mp4").write_bytes(b"video")
        outside = root / "secret.txt"
        outside.write_text("secret")
        (source / "outside.txt").symlink_to(outside)
        (source / "broken-source-link.json").symlink_to(root / "missing-source.json")
        cfg = SimpleNamespace(unified_output=True, researcher={
            "runs_dir": str(root / ".researcher" / "runs"),
            "sources": [{"id": "dashboard", "path": str(runs)}, {"id": "captures", "path": str(root / "legacy-captures")}],
        })
        bridge = ResearcherBridge(cfg, runs)
        published = bridge.publish_artifacts(run.run_id, session)
        assert {item["path"] for item in published} == {
            f"analysis/{session}/artifacts/report.pdf", f"analysis/{session}/artifacts/movie.mp4",
        }
        output = run.run_dir / "analysis" / session / "artifacts"
        assert (output / "report.pdf").read_bytes() == b"pdf"
        assert (output / "movie.mp4").read_bytes() == b"video"
        assert not (output / "outside.txt").exists()
        _, viewed = bridge.file_path({"run_id": [run.run_id], "root": ["research"],
                                      "path": [f"{session}/artifacts/report.pdf"]})
        assert viewed == (output / "report.pdf").resolve()
        other = RunRecorder(runs, name="Other experiment")
        other_root, _ = bridge.file_path({"run_id": [other.run_id], "root": ["research"], "path": [""]})
        assert other_root == (other.run_dir / "analysis").resolve()
        assert not other_root.exists()


def test_latest_results_root_opens_published_artifacts_directly() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        runs = root / "Experiments"
        run = RunRecorder(runs, name="Results")
        session = "session-a"
        source = root / ".researcher" / "runs" / session / "artifacts"
        source.mkdir(parents=True)
        (source / "scientific_report.pdf").write_bytes(b"pdf")
        cfg = SimpleNamespace(unified_output=True, researcher={
            "runs_dir": str(root / ".researcher" / "runs"),
            "sources": [{"id": "dashboard", "path": str(runs)}],
        })
        bridge = ResearcherBridge(cfg, runs)
        bridge.publish_artifacts(run.run_id, session)
        root_path, report = bridge.file_path({"run_id": [run.run_id], "root": ["results"], "path": ["scientific_report.pdf"]})
        assert root_path == (run.run_dir / "analysis" / session / "artifacts").resolve()
        assert report == (root_path / "scientific_report.pdf").resolve()


def test_unified_researcher_mounts_experiments_once() -> None:
    from backend.config import CockpitConfig

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        config = CockpitConfig(
            data_root=str(root), runs_dir=str(root / "Experiments"),
            captures_dir=str(root / "UnusedCaptures"), unified_output=True,
        )
        settings = resolve_settings({}, root, config)
        assert settings["sources"] == [{"id": "dashboard", "path": str((root / "Experiments").resolve())}]
        assert Path(settings["runs_dir"]) == (root / ".researcher" / "runs").resolve()


def test_agent_run_output_stays_pinned_when_selected_run_changes() -> None:
    from backend.config import CockpitConfig
    from backend.server import CockpitApp

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        config = CockpitConfig(
            runs_dir=str(root / "Experiments"),
            logs_dir=str(root / ".runtime" / "logs"),
            runtime_dir=str(root / ".runtime"),
            captures_dir=str(root / "UnassignedCaptures"),
            unified_output=True,
        )
        config.researcher = {"enabled": False, "runs_dir": str(root / ".researcher"), "sources": []}
        app = CockpitApp(config)
        first = app.recorder
        token = app._run_recorder_context.set(first)
        try:
            second = RunRecorder(first.runs_dir, name="Second experiment")
            app._switch_run(second)
            assert app.recorder.run_id == first.run_id
            assert tuple(app.mcp.run_output_provider()) == (
                str(first.run_dir / "captures"), str(first.run_dir / "logs")
            )
        finally:
            app._run_recorder_context.reset(token)
        assert tuple(app.mcp.run_output_provider()) == (
            str(second.run_dir / "captures"), str(second.run_dir / "logs")
        )
