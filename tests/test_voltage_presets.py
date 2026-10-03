import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("websockets")

from backend.server import CockpitApp


def test_dashboard_saves_voltage_preset_without_changing_other_config(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "calibration": {"chip_origin": {"X": 123}},
        "presets": {"imaging": {"microscope_brightfield": {"exposure_time": 90000}}},
    }))
    app = SimpleNamespace(normalize_preset_key=CockpitApp.normalize_preset_key)
    with patch("backend.server.resolve_config_path", return_value=config_path):
        result = CockpitApp.save_preset(
            app, "electrode_matrix", "StillVoltage",
            {"values": [40, 40, 0, 0, 55, 55, 55, 55, 55]},
        )
    saved = json.loads(config_path.read_text())
    assert result["ok"]
    assert saved["presets"]["electrode_matrix"]["StillVoltage"]["values"][:2] == [40, 40]
    assert saved["presets"]["imaging"]["microscope_brightfield"]["exposure_time"] == 90000
    assert saved["calibration"]["chip_origin"]["X"] == 123


def test_dashboard_rejects_invalid_required_voltage_preset(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text("{}")
    app = SimpleNamespace(normalize_preset_key=CockpitApp.normalize_preset_key)
    with patch("backend.server.resolve_config_path", return_value=config_path):
        with pytest.raises(ValueError, match="V3 and V4"):
            CockpitApp.save_preset(app, "electrode_matrix", "RunVoltage", {"values": [60] * 9})
        with pytest.raises(ValueError, match="cannot be renamed"):
            CockpitApp.save_preset(
                app, "electrode_matrix", "Other",
                {"values": [40, 40, 0, 0, 55, 55, 55, 55, 55]},
                original_category="electrode_matrix", original_name="StillVoltage",
            )
    assert json.loads(config_path.read_text()) == {}
