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
const summaryArtifactPath = "artifacts/model_context/rounds/summary-1.json";
const artifact = {
  model: "gpt-test",
  tools: [{ name: "mcp_tool", description: "stable schema" }],
  instructions: "Dashboard preface\n\n## Active Dashboard Goal Completion Contract\nFollow active goal.\n\n### agent-guide.md (default)\nPinned instructions.",
  input: [
    { role: "user", content: "CURRENT_OPERATING_GUIDES (current selection):\n### old.md\nOld guide" },
    { role: "user", content: "CURRENT_OPERATING_GUIDES (current selection):\n### current.md\nCurrent guide" },
    { role: "user", content: "ACTIVE_GOAL (full objective and completion criteria):\nKeep the context stable." },
    { role: "user", content: "HISTORICAL_TIMELINE (past events only, compactable):\nPast evidence." },
    { type: "function_call", name: "execution_status_summary", call_id: "call-1", arguments: "{}" },
    { type: "function_call_output", call_id: "call-1", output: "{\"ok\":true}" },
    { role: "user", content: "CURRENT_STATE (authoritative, replaceable):\n{\"CURRENT_STATE_ESSENTIAL\":{\"ready\":true}}" },
  ],
};
const summaryArtifact = { model: "gpt-test", input: [{ role: "user", content: "summary block evidence" }] };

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
    const path = url.searchParams.get("path");
    assert.ok([artifactPath, summaryArtifactPath].includes(path));
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify(path === artifactPath ? artifact : summaryArtifact));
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

await page.addInitScript(({ status, artifactPath, summaryArtifactPath }) => {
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
          }, {
            type: "agent_model_response",
            usage_purpose: "context_summary",
            t: Date.now() / 1000 + 1,
            input_tokens: 850,
            output_tokens: 170,
            context_capture: {
              artifact_path: summaryArtifactPath,
              bytes: 75,
              transport: "responses",
              preview: "summary block evidence",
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
}, { status, artifactPath, summaryArtifactPath });

await page.goto(`http://127.0.0.1:${address.port}/`, { waitUntil: "domcontentloaded" });
await page.evaluate(() => document.querySelector('[data-tab="context"]').click());
await page.waitForFunction(() => document.querySelector("#tokenSummary")?.textContent === "1 model calls · 1 compactions");
const chart = page.locator("#tokenCumulativeChart");
const box = await chart.boundingBox();
assert.ok(box, "context chart is visible");
const diagnostics = await page.evaluate(() => {
  const canvas = document.querySelector("#tokenCumulativeChart");
  const rect = canvas.getBoundingClientRect();
  const plot = chartPlotArea(Math.round(rect.width), Math.round(rect.height));
  const markerX = tokenChartX(1, 2, plot);
  const point = nearestTokenPointAtEvent({
    clientX: rect.left + markerX,
    clientY: rect.top + plot.y + 6,
  });
  return {
    rect: { width: rect.width, height: rect.height },
    samples: tokenSamples(),
    nearest: point?.sample || null,
    markerX,
    markerY: plot.y + 6,
  };
});
assert.ok(diagnostics.nearest?.contextCapture?.artifact_path, JSON.stringify(diagnostics));
assert.equal(diagnostics.nearest.isContextSummary, true);
await chart.click({ position: { x: diagnostics.markerX, y: diagnostics.markerY }, force: true });
await page.locator("#contextViewer:not([hidden])").waitFor();
await page.waitForFunction(() => document.querySelector("#contextViewerSummary")?.textContent?.includes("sections"));

assert.match(await page.locator("#contextViewerContent").textContent(), /summary block evidence/);
await page.evaluate(() => document.querySelector("#contextViewerClose").click());
await page.evaluate(() => openContextViewer(tokenSamples()[0]));
await page.waitForFunction(() => document.querySelector("#contextViewerContent")?.textContent?.includes("Dashboard preface"));
assert.match(await page.locator("#contextViewerTitle").textContent(), /Round 1/);
const instructionsPanel = page.locator('.context-section-panel[data-section="instructions"]');
const inputPanel = page.locator('.context-section-panel[data-section="input"]');
const responseTabs = await page.locator(".context-section-tab").allTextContents();
assert.ok(responseTabs.findIndex((text) => text.includes("Tools / MCP schemas"))
  < responseTabs.findIndex((text) => text.includes("Instructions")));
assert.ok(responseTabs.findIndex((text) => text.includes("Instructions"))
  < responseTabs.findIndex((text) => text.includes("Input sequence")));
assert.match(await instructionsPanel.textContent(), /Dashboard preface/);
assert.match(await instructionsPanel.textContent(), /Active Dashboard Goal Completion Contract/);
assert.match(await inputPanel.textContent(), /Old guide/);
assert.match(await inputPanel.textContent(), /Current guide/);
const inputText = await inputPanel.textContent();
assert.ok(inputText.indexOf("Old guide") < inputText.indexOf("Current guide"));
assert.match(inputText, /01 · Operating guides/);
assert.match(inputText, /02 · Operating guides/);
assert.match(inputText, /03 · Active goal/);
assert.match(inputText, /04 · Historical timeline/);
assert.match(inputText, /05 · Tool call · execution_status_summary/);
assert.match(inputText, /06 · Tool result/);
assert.match(inputText, /07 · Current state/);

// Anthropic carries replaceable guides in system[1], not in messages.
await page.evaluate(() => renderContextInspector({
  tools: [{ name: "mcp_tool" }],
  system: [
    { type: "text", text: "Stable instructions" },
    { type: "text", text: "CURRENT_OPERATING_GUIDES (current selection, replaceable):\n# Turn-Scoped Detailed Guide Expansions\n### current.md\nCurrent guide" },
  ],
  messages: [
    { role: "user", content: [
      { type: "text", text: "CURRENT_USER_REQUEST:\nContinue" },
      { type: "text", text: "CURRENT_STATE (authoritative, replaceable):\n{\"CURRENT_STATE_ESSENTIAL\":{\"ready\":true}}" },
    ] },
  ],
}));
assert.equal(await page.locator('.context-section-tab[data-section="wire_order"]').count(), 0);
const anthropicTabs = await page.locator(".context-section-tab").allTextContents();
assert.ok(anthropicTabs.findIndex((text) => text.includes("System blocks"))
  < anthropicTabs.findIndex((text) => text.includes("Messages sequence")));
assert.match(await page.locator('.context-section-panel[data-section="system"]').textContent(), /Current guide/);
assert.match(await page.locator('.context-section-panel[data-section="messages"]').textContent(), /01 · Transcript \+ current state/);
assert.match(await page.locator('.context-section-panel[data-section="messages"]').textContent(), /01 · User request/);
assert.match(await page.locator('.context-section-panel[data-section="messages"]').textContent(), /02 · Current state/);
assert.equal(errors.length, 0, errors.join("\n"));

await browser.close();
await new Promise((done) => server.close(done));
console.log("Playwright context viewer click test passed");
