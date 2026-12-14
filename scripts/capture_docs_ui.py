"""Capture the real UI for the visual guide, using disposable local data.

Requires the Harness requirements, Playwright and its Chromium browser:
    python -m pip install playwright
    python -m playwright install chromium
    python scripts/capture_docs_ui.py

Never starts MCP, hardware or a model. Does not read the private config.toml.
"""
from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / "docs/user-guide-assets/screenshots"
PORT = 38740


def main() -> None:
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory(prefix="harness-docs-ui-") as temporary:
        folder = Path(temporary)
        config = folder / "config.toml"
        config.write_text(
            f'host = "127.0.0.1"\nport = {PORT}\n'
            '[ai]\nenabled = false\nexternal_files_enabled = false\n'
            '[speech]\nenabled = false\npreload = false\n'
            '[researcher]\nenabled = false\n', encoding="utf-8",
        )
        # Do not inherit output locations or model settings from a lab shell.
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("COCKPIT_", "DROPLOGIC_", "DASHBOARD_"))}
        env["DROPLOGIC_DATA_ROOT"] = str(folder / "data")
        with socket.socket() as check:
            check.bind(("127.0.0.1", PORT))
        with (folder / "server.log").open("w+") as log:
            process = subprocess.Popen(
                [sys.executable, "backend/server.py", "--config", str(config)],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                deadline = time.monotonic() + 30
                while True:
                    if process.poll() is not None:
                        log.seek(0)
                        raise RuntimeError("Capture server stopped: " + log.read())
                    try:
                        with urlopen(f"http://127.0.0.1:{PORT}", timeout=1):
                            break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise RuntimeError("Capture server did not become ready")
                        time.sleep(0.2)
                DESTINATION.mkdir(parents=True, exist_ok=True)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    page = browser.new_page(
                        viewport={"width": 1440, "height": 1000}, device_scale_factor=1,
                    )
                    page.goto(f"http://127.0.0.1:{PORT}")
                    # Wait for the genuine backend state, not just the static HTML.
                    page.locator("#subtitle").wait_for()
                    page.wait_for_function("document.querySelector('#runId').textContent !== '-'")
                    page.screenshot(path=str(DESTINATION / "main-control.png"))
                    laboratory = page.locator("summary").filter(has_text="Laboratory")
                    laboratory.click()
                    page.screenshot(path=str(DESTINATION / "laboratory.png"))
                    laboratory.click()
                    page.locator('[data-tab="results"]').click()
                    page.locator("#analysisConnection").get_by_text("Researcher offline").wait_for()
                    page.screenshot(path=str(DESTINATION / "results-analysis.png"))
                    page.locator('summary').filter(has_text='Tools').click()
                    page.locator('#settingsBtn').click()
                    page.locator('#settingsForm .settings-loading').wait_for(state='detached')
                    page.locator('#settingsSave').wait_for()
                    page.screenshot(path=str(DESTINATION / "settings.png"))
                    browser.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    print(f"Captured Main Control, Laboratory, Results Analysis and Settings in {DESTINATION}")


if __name__ == "__main__":
    main()
