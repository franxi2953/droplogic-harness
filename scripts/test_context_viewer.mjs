import assert from "node:assert/strict";
import http from "node:http";
import { readFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const frontendRoot = resolve(repoRoot, "frontend");
const runId = "run-context-viewer";
const artifactPath = "artifacts/model_context/rounds/round-1.json";
const artifact = { model: "gpt-test", input: [{ role: "user", content: "inspect me" }] };

const status = {
  run_id: runId,
  now: "Idle",
  goal: { objective: "", status: "none", active: false, paused: false, complete: false, max_chars: 4000 },
  ai: { configured: false, profiles: [] },
  speech: { enabled: false },
  calibration: { active: false },
  timeline_control: {},
  agent_busy: false,
  agent_queue_length: 0,
  runs: [],
  event_wakeups: [],
  context_capture: { enabled: true, default_enabled: true },
};

const server = http.createServer(async (request, response) => {
  const url = new URL(request.url, "http://127.0.0.1");
  if (url.pathname === "/run-artifact") {
    assert.equal(url.searchParams.get("run_id"), runId);
    assert.equal(url.searchParams.get("path"), artifactPath);
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify(artifact));
    return;
  }
  const file = url.pathname === "/" ? "index.html" : url.pathname.slice(1);
  try {
    const data = await readFile(resolve(frontendRoot, file));
    response.writeHead(200, { "Content-Type": file.endsWith(".js") ? "text/javascript" : "text/html" });
    response.end(data);
  } catch {
    response.writeHead(404);
    response.end("not found");
  }
});

await new Promise((done) => server.listen(0, "127.0.0.1", done));
const address = server.address();
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
const errors = [];
page.on("pageerror", (error) => errors.push(String(error)));

await page.addInitScript(({ status, artifactPath }) => {
  class FakeWebSocket {
    static OPEN = 1;
    constructor() {
      this.readyState = FakeWebSocket.OPEN;
      queueMicrotask(() => this.onopen?.());
    }
    send(raw) {
      const message = JSON.parse(raw);
      if (message.type !== "get_status") return;
      this.onmessage?.({ data: JSON.stringify({ type: "status", status }) });
      this.onmessage?.({
        data: JSON.stringify({
          type: "run_loaded",
          status,
          runs: [],
          event_window: {},
          temperature_history: { samples: [] },
          events: [{
            type: "agent_model_response",
            round: 1,
            t: Date.now() / 1000,
            input_tokens: 1200,
            output_tokens: 80,
            context_capture: {
              artifact_path: artifactPath,
              bytes: 82,
              round: 1,
              transport: "responses",
              preview: "saved context preview",
            },
          }],
        }),
      });
    }
    close() {
      this.readyState = 3;
      this.onclose?.();
    }
  }
  window.WebSocket = FakeWebSocket;
}, { status, artifactPath });

await page.goto(`http://127.0.0.1:${address.port}/`, { waitUntil: "domcontentloaded" });
await page.locator('[data-tab="context"]').click();
await page.waitForFunction(() => document.querySelector("#tokenSummary")?.textContent === "1 model calls");
const chart = page.locator("#tokenCumulativeChart");
const box = await chart.boundingBox();
assert.ok(box, "context chart is visible");
const diagnostics = await page.evaluate(() => {
  const canvas = document.querySelector("#tokenCumulativeChart");
  const rect = canvas.getBoundingClientRect();
  const point = nearestTokenPointAtEvent({
    clientX: rect.left + rect.width / 2,
    clientY: rect.top + 18,
  });
  return {
    rect: { width: rect.width, height: rect.height },
    samples: tokenSamples(),
    nearest: point?.sample || null,
  };
});
assert.ok(diagnostics.nearest?.contextCapture?.artifact_path, JSON.stringify(diagnostics));
await chart.click({ position: { x: box.width / 2, y: 18 } });
await page.locator("#contextViewer:not([hidden])").waitFor();
await page.waitForFunction(() => document.querySelector("#contextViewerSummary")?.textContent?.includes("sections"));

assert.match(await page.locator("#contextViewerTitle").textContent(), /Round 1/);
assert.match(await page.locator("#contextViewerContent").textContent(), /inspect me/);
assert.equal(errors.length, 0, errors.join("\n"));

await browser.close();
await new Promise((done) => server.close(done));
console.log("Playwright context viewer click test passed");
