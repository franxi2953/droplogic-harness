"""Browser integration test with synthetic sessions. No model, hardware or Docker calls.

python -m pip install playwright httpx websockets mcp
python -m playwright install chromium
python scripts/test_results_analysis_ui.py
"""
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from backend.config import CockpitConfig
from backend.researcher import ResearcherBridge, resolve_settings
from backend.server import CockpitApp, start_http_server
from backend.reporting import _write_pdf
from researcher.service import Runtime, handler


def main():
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        cfg = CockpitConfig(runs_dir=str(root / "dashboard"), captures_dir=str(root / "captures"),
                            runtime_dir=str(root / "runtime"), logs_dir=str(root / "logs"))
        cfg.speech.enabled = False
        cfg.ai.enabled = False
        cfg.researcher = resolve_settings({"runs_dir": str(root / "research-workspaces"),
                                          "private_dir": str(root / "research-private")}, root, cfg)
        for rid in ("synthetic-melting", "synthetic-other"):
            (Path(cfg.runs_dir) / rid).mkdir(parents=True)
            (Path(cfg.runs_dir) / rid / "measurements.csv").write_text("temperature,fluorescence\n40,0.98\n50,0.91\n60,0.56\n70,0.12\n")
        runtime = Runtime({"token": "test", "profiles": [{"id": "fixture", "label": "Synthetic provider", "model": "fixture", "wire_api": "responses", "base_url": "https://unused.invalid", "api_key": "unused"}], "permissions": ["read", "full"]}, cfg.researcher["runs_dir"])
        service = ThreadingHTTPServer(("127.0.0.1", 0), handler(runtime))
        threading.Thread(target=service.serve_forever, daemon=True).start()
        cfg.researcher["port"] = service.server_port
        private = Path(cfg.researcher["private_dir"])
        private.mkdir(parents=True)
        (private / "token").write_text("test")
        sid = runtime.session({"run_id": "synthetic-melting", "title": "Melting curve · synthetic example"})["session_id"]
        runtime.store.event(sid, "fixture", "prompt", {"prompt": "Inspect the synthetic melting data and prepare a short report.", "profile_id": "fixture"})
        runtime.store.event(sid, "fixture", "tool_started", {"name": "exec", "arguments": {"command": "python analyze.py"}})
        runtime.store.event(sid, "fixture", "tool_finished", {"name": "exec", "text": "Saved melting.svg, summary.csv and report.pdf"})
        runtime.store.event(sid, "fixture", "message", {"text": "The synthetic fluorescence series falls between 50 and 70 °C.\n\nThis is a demonstration dataset, not experimental evidence. The figure, table and report are available in session outputs."})
        outputs = Path(cfg.researcher["runs_dir"]) / sid / "artifacts"
        (outputs / "summary.csv").write_text("sample,estimated_transition\nsynthetic,60\n")
        (outputs / "melting.svg").write_text('''<svg xmlns="http://www.w3.org/2000/svg" width="720" height="480" viewBox="0 0 720 480"><rect width="720" height="480" fill="#fafafa"/><text x="60" y="50" font-family="sans-serif" font-size="23">Synthetic melting curve</text><path d="M80 100V385H650" fill="none" stroke="#556"/><path d="M95 130 C220 130 290 145 350 220 S445 350 625 360" fill="none" stroke="#398d9b" stroke-width="4"/><text x="270" y="430" font-family="sans-serif" font-size="16">Temperature (°C)</text><text x="90" y="470" font-family="sans-serif" font-size="12" fill="#666">Demonstration only — no experimental measurements</text></svg>''')
        _write_pdf(outputs / "report.pdf", ["Synthetic analysis report", "Demonstration only. No experimental measurements."])
        app = CockpitApp(cfg)
        app.recorder = app.recorder.open_run("synthetic-melting")
        bridge = ResearcherBridge(cfg, cfg.runs_dir)
        bridge.publish_artifacts("synthetic-melting", sid)
        httpd = start_http_server("127.0.0.1", 0, Path(cfg.runs_dir), researcher=bridge)
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(channel="chromium")
                page = browser.new_page(viewport={"width": 1500, "height": 940})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                def websocket(ws):
                    def receive(raw):
                        message = json.loads(raw)
                        if message.get("type") == "get_status":
                            ws.send(json.dumps({"type": "status", "status": app.status()}))
                        elif message.get("type") in {"select_run", "get_run_loaded"}:
                            if message.get("run_id"):
                                app.recorder = app.recorder.open_run(message["run_id"])
                            ws.send(json.dumps({"type": "run_loaded", "status": app.status(), "runs": app.recorder.list_runs(), "events": []}))
                    ws.on_message(receive)
                page.route_web_socket("**/*", websocket)
                page.goto(f"http://127.0.0.1:{httpd.server_port}")
                geometry = page.evaluate("""() => {
                  const conversation = document.querySelector('.conversation-panel').getBoundingClientRect();
                  const streamer = document.querySelector('.streamer-panel').getBoundingClientRect();
                  const menus = [...document.querySelectorAll('.menu-category > summary')].map(node => {
                    const style = getComputedStyle(node);
                    return {background: style.backgroundColor, border: style.borderTopWidth};
                  });
                  return {conversationTop: conversation.top, streamerTop: streamer.top, menus};
                }""")
                assert abs(geometry["conversationTop"] - geometry["streamerTop"]) <= 1, geometry
                assert geometry["menus"] and all(m["background"] != "rgba(0, 0, 0, 0)" and m["border"] != "0px" for m in geometry["menus"]), geometry
                page.get_by_role("button", name="Results Analysis").click()
                expect(page.locator("#analysisConnection")).to_have_text("Researcher online")
                expect(page.locator("#analysisConversation")).to_contain_text("demonstration dataset")
                page.fill("#analysisPrompt", "Compare all temperature replicates")
                page.click("#analysisSetGoal")
                expect(page.locator("#analysisGoalStatus")).to_have_text("Active")
                expect(page.locator("#analysisGoalText")).to_have_text("Compare all temperature replicates")
                page.click("#analysisToggleGoal")
                expect(page.locator("#analysisGoalStatus")).to_have_text("Paused")
                page.click("#analysisToggleGoal")
                expect(page.locator("#analysisGoalStatus")).to_have_text("Active")
                runtime.store.event(sid, "stream", "harness_started", {"harness": "claude", "resumed": True})
                runtime.store.event(sid, "stream", "message_delta", {"text": "Streaming validation"})
                expect(page.locator("#analysisConversation")).to_contain_text("Researcher · streaming")
                expect(page.locator("#analysisConversation")).to_contain_text("Streaming validation")
                runtime.store.event(sid, "stream", "message", {"text": "Streaming validation complete"})
                expect(page.locator("#analysisConversation")).not_to_contain_text("Researcher · streaming")
                expect(page.locator("#analysisConversation")).to_contain_text("Session resumed")
                page.get_by_role("button", name="Session outputs").click()
                page.get_by_role("listitem").filter(has_text="melting.svg").click()
                expect(page.locator("#analysisPreview img")).to_be_visible()
                screenshot = Path(tempfile.gettempdir()) / "droplogic-results-analysis.png"
                page.screenshot(path=str(screenshot))
                page.get_by_role("listitem").filter(has_text="summary.csv").click()
                expect(page.locator("#analysisPreview table")).to_contain_text("estimated_transition")
                page.get_by_role("listitem").filter(has_text="report.pdf").click()
                expect(page.locator("#analysisPreview iframe")).to_be_visible()
                page.wait_for_timeout(1000)
                page.screenshot(path=str(screenshot.with_stem("droplogic-results-analysis-pdf")))
                download = page.locator("#analysisDownload").get_attribute("href")
                response = page.request.get(f"http://127.0.0.1:{httpd.server_port}" + download)
                assert response.body().startswith(b"%PDF")
                page.select_option("#analysisPermission", "read")
                page.fill("#analysisPrompt", "Check this table without changing any files")
                page.click("#analysisSend")
                expect(page.locator("#analysisJobs")).to_contain_text("Queued")
                stored = runtime.store.query("SELECT body FROM tasks")[0]
                assert json.loads(stored["body"])["permission"] == "read"
                page.get_by_role("button", name="Cancel", exact=True).last.click()
                expect(page.locator("#analysisJobs")).to_contain_text("cancelled")
                # Simulate selection delivery, then ensure old conversation/preview disappears.
                page.evaluate("beginRunHistoryLoad('synthetic-other'); send({type: 'select_run', run_id: 'synthetic-other'})")
                expect(page.locator("#analysisRun")).to_contain_text("synthetic-other")
                expect(page.locator("#analysisConversation")).not_to_contain_text("demonstration dataset")
                expect(page.locator("#analysisPreview iframe")).to_have_count(0)
                page.evaluate("beginRunHistoryLoad('synthetic-melting'); send({type: 'select_run', run_id: 'synthetic-melting'})")
                expect(page.locator("#analysisConversation")).to_contain_text("demonstration dataset")
                page.set_viewport_size({"width": 760, "height": 1000})
                page.screenshot(path=str(screenshot.with_stem("droplogic-results-analysis-narrow")))
                assert not errors, errors
                browser.close()
                print(f"Results Analysis UI passed: sessions, permissions, files, SVG/CSV/PDF, cancel, run isolation. Screenshot: {screenshot}")
        finally:
            httpd.shutdown(); httpd.server_close()
            service.shutdown(); service.server_close()


if __name__ == "__main__":
    main()
