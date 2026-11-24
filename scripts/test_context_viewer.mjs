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
const nextArtifactPath = "artifacts/model_context/rounds/round-2.json";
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
    { role: "user", content: "LONG_TERM_MEMORY\nKeep scientific comparisons concise." },
    { role: "user", content: "CURRENT_STATE (authoritative, replaceable):\n{\"CURRENT_STATE_ESSENTIAL\":{\"ready\":true}}" },
  ],
};
const summaryArtifact = { model: "gpt-test", input: [{ role: "user", content: "summary block evidence" }] };
const nextArtifact = structuredClone(artifact);
nextArtifact.input.splice(-2, 0,
  { type: "function_call", name: "search_tools", call_id: "discovery-2", arguments: '{"query":"verify_droplets"}' },
  { type: "function_call_output", call_id: "discovery-2", output: JSON.stringify({ schemas: [
    { name: "verify_droplets", description: "Verify physical positions.", inputSchema: { type: "object" } },
  ] }) },
);
nextArtifact.input.at(-1).content = "CURRENT_STATE (authoritative, replaceable):\n{\"CURRENT_STATE_ESSENTIAL\":{\"ready\":true,\"frame_idx\":2}}";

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
    assert.ok([artifactPath, nextArtifactPath, summaryArtifactPath].includes(path));
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify(path === artifactPath ? artifact : path === nextArtifactPath ? nextArtifact : summaryArtifact));
    return;
  }
  const file = url.pathname === "/" ? "index.html" : url.pathname.slice(1);
  try {
    const data = await readFile(resolve(frontendRoot, file));
    response.writeHead(200, { "Content-Type": file.endsWith(".js") ? "text/javascript" : file.endsWith(".css") ? "text/css" : "text/html" });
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

await page.addInitScript(({ status, artifactPath, nextArtifactPath, summaryArtifactPath }) => {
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
              stable_prefix: { available: true, tokens_estimate: 5000 },
            },
          }, {
            type: "agent_model_response",
            round: 2,
            t: Date.now() / 1000 + .5,
            input_tokens: 1500, output_tokens: 100, cached_input_tokens: 260,
            context_capture: { artifact_path: nextArtifactPath, previous_artifact_path: artifactPath,
              bytes: 110, round: 2, transport: "responses", preview: "second context",
              stable_prefix: { available: true, tokens_estimate: 7000 } },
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
}, { status, artifactPath, nextArtifactPath, summaryArtifactPath });

await page.goto(`http://127.0.0.1:${address.port}/`, { waitUntil: "domcontentloaded" });
await page.evaluate(() => document.querySelector('[data-tab="context"]').click());
await page.waitForFunction(() => document.querySelector("#tokenSummary")?.textContent === "2 model calls · 1 compactions");
const chart = page.locator("#tokenCumulativeChart");
const box = await chart.boundingBox();
assert.ok(box, "context chart is visible");
const diagnostics = await page.evaluate(() => {
  const canvas = document.querySelector("#tokenCumulativeChart");
  const rect = canvas.getBoundingClientRect();
  const plot = chartPlotArea(Math.round(rect.width), Math.round(rect.height));
  const markerX = tokenChartX(2, 3, plot);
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
// A normal circle must use the same Y scale as the renderer, including the
// larger estimated-prefix bars.  This is the regression that previously made
// hover work while click missed every point.
const firstPoint = await page.evaluate(() => {
  const canvas = document.querySelector("#tokenCumulativeChart");
  const rect = canvas.getBoundingClientRect();
  const geometry = tokenChartGeometry(tokenSamples(), Math.round(rect.width), Math.round(rect.height));
  const point = geometry.drawnByIndex.get(0);
  const y = point.values.find((item) => item.id === "request")?.y ?? point.values[0]?.y;
  return { x: point.x, y };
});
await chart.click({ position: { x: firstPoint.x, y: firstPoint.y }, force: true });
await page.locator("#contextViewer:not([hidden])").waitFor();
assert.match(await page.locator("#contextViewerTitle").textContent(), /Round 1/);
await page.evaluate(() => document.querySelector("#contextViewerClose").click());
await page.evaluate(() => openContextViewer(tokenSamples()[0]));
await page.waitForFunction(() => document.querySelector("#contextViewerContent")?.textContent?.includes("Dashboard preface"));
assert.match(await page.locator("#contextViewerTitle").textContent(), /Round 1/);
await page.waitForFunction(() => document.querySelector("#contextViewerStack .context-stack-region"));
assert.ok(await page.locator(".context-stack-region-heading").count() >= 3);
assert.match(await page.locator("#contextViewerStack").textContent(), /UNCHANGED PREFIX/);
const regionOrder = await page.locator('.context-stack-region').evaluateAll(nodes => nodes.map(node => node.className));
assert.ok(regionOrder.findIndex(name => name.includes('region-messages_suffix'))
  < regionOrder.findIndex(name => name.includes('region-long_term_memory')));
assert.ok(regionOrder.findIndex(name => name.includes('region-long_term_memory'))
  < regionOrder.findIndex(name => name.includes('region-messages_heap')));
await page.locator('.region-long_term_memory .context-stack-entry').click();
assert.match(await page.locator('.context-detail-content').textContent(), /Keep scientific comparisons concise/);
await page.locator('.context-stack-entry[data-category="current_state"]').click();
assert.match(await page.locator(".context-detail-content").textContent(), /CURRENT_STATE_ESSENTIAL/);
await page.locator('[data-context-view="structured"]').click();
const instructionsPanel = page.locator('.context-section-panel[data-section="instructions"]');
const inputPanel = page.locator('.context-section-panel[data-section="input"]');
const responseTabs = await page.locator(".context-section-tab").allTextContents();
assert.ok(responseTabs.findIndex((text) => text.includes("Tools / MCP schemas"))
  < responseTabs.findIndex((text) => text.includes("Harness instructions")));
assert.ok(responseTabs.findIndex((text) => text.includes("Harness instructions"))
  < responseTabs.findIndex((text) => text.includes("Input sequence")));
assert.match(await instructionsPanel.textContent(), /Dashboard preface/);
assert.match(await instructionsPanel.textContent(), /Active Dashboard Goal Completion Contract/);
assert.match(await inputPanel.textContent(), /Old guide/);
assert.match(await inputPanel.textContent(), /Current guide/);
const inputText = await inputPanel.textContent();
assert.ok(inputText.indexOf("Old guide") < inputText.indexOf("Current guide"));
assert.match(inputText, /01 · Harness guide/);
assert.match(inputText, /02 · Harness guide/);
assert.match(inputText, /03 · Active goal/);
assert.match(inputText, /04 · Historical timeline/);
assert.match(inputText, /05 · Tool call · execution_status_summary/);
assert.match(inputText, /06 · Tool result/);
assert.match(inputText, /07 · Long-term memory/);
assert.match(inputText, /08 · Current state/);

// An appended discovery preserves the prefix and opens its exact schema.
await page.evaluate(() => openContextViewer(tokenSamples()[1]));
await page.waitForFunction(() => document.querySelector("#contextViewerTitle")?.textContent?.includes("Round 2")
  && Number(document.querySelector(".context-stack-rail")?.getAttribute("aria-valuenow")) > 0);
assert.equal(await page.locator(".context-stack-rail-segment").count(), await page.locator(".context-stack-entry").count());
await page.locator('.context-stack-entry[data-category="tool_schema"]').first().click();
assert.match(await page.locator(".context-detail-content").first().textContent(), /verify_droplets/);
assert.match(await page.locator(".context-stack-detail").textContent(), /TOOL SCHEMA/);
await page.locator('.context-detail-schema summary').click();
assert.match(await page.locator('.context-detail-schema').textContent(), /Verify physical positions/);
await page.locator('.context-stack-rail-segment').first().click();
assert.match(await page.locator('.context-stack-detail').textContent(), /mcp_tool/);
await page.locator('.region-tools summary').click();
assert.equal(await page.locator('.region-tools').getAttribute('open'), null);
await page.locator('.region-tools summary').click();
assert.match(await page.locator('.region-system').textContent(), /Exact system content/);
await page.evaluate(({ payload, previous }) => {
  const manifest = ContextStackViewer.fallback(payload, previous);
  manifest.engine = 'heap';
  ContextStackViewer.render(document.querySelector('#contextViewerStack'), payload, manifest, { cachedTokens: 260 });
}, { payload: nextArtifact, previous: artifact });
assert.match(await page.locator('.region-system').textContent(), /Fixed at run start/);
assert.match(await page.locator('.region-tools').textContent(), /Constant tools/);
// Retained resource text from old recovery captures must not look like user
// speech. Repair labels in both viewers without moving any submitted block.
await page.evaluate(() => {
  const payload = { model: 'test', input: [
    {role: 'user', content: [{type: 'input_text', text: 'TOOL_SCHEMA: verify_droplets\n{"name":"verify_droplets"}'}]},
    {role: 'user', content: [{type: 'input_text', text: 'HARNESS_GUIDE: agent-guide/08-extraction.md\nRead the reservoir.'}]},
    {role: 'user', content: [{type: 'input_text', text: 'CURRENT_USER_REQUEST:\nContinue.'}]},
    {role: 'user', content: [{type: 'input_text', text: 'LONG_TERM_MEMORY\nmax_chars: 1000\nDurable fact.'}]},
    {role: 'user', content: [{type: 'input_text', text: 'CURRENT_STATE\n{"ready":true}'}]},
  ]};
  const manifest = ContextStackViewer.fallback(payload);
  manifest.engine = 'heap';
  for (const entry of manifest.entries.slice(0, 2)) {
    entry.category = 'user_message'; entry.label = 'User message';
  }
  ContextStackViewer.render(document.querySelector('#contextViewerStack'), payload, manifest);
  renderContextInspector(payload);
});
assert.deepEqual(await page.locator('.context-stack-entry').evaluateAll(nodes => nodes.map(n => n.dataset.category)),
  ['current_state', 'memory', 'user_message', 'harness_guide', 'tool_schema']);
await page.locator('.context-stack-entry[data-category="tool_schema"]').click();
assert.match(await page.locator('.context-stack-detail').textContent(), /Tool schema · verify_droplets/);
assert.match(await page.locator('.context-detail-content').textContent(), /TOOL_SCHEMA: verify_droplets/);
assert.match(await page.locator('.context-section-panel[data-section="input"]').textContent(), /01 · Tool schema · verify_droplets/);
assert.match(await page.locator('.context-section-panel[data-section="input"]').textContent(), /02 · Harness guide · agent-guide\/08-extraction.md/);
await page.evaluate(({payload, previous}) => {
  const manifest = ContextStackViewer.fallback(payload, previous); manifest.engine = 'heap';
  ContextStackViewer.render(document.querySelector('#contextViewerStack'), payload, manifest, {cachedTokens: 260});
}, {payload: nextArtifact, previous: artifact});
await page.evaluate(() => { document.querySelector('#contextViewerStack').scrollTop = 0; });
await page.screenshot({ path: '/tmp/droplogic-context-stack-desktop.png' });
await page.setViewportSize({ width: 390, height: 844 });
await page.locator('.context-stack-entry[data-category="current_state"]').click();
const mobile = await page.evaluate(() => {
  const stack = document.querySelector('#contextViewerStack');
  return { content: stack.scrollWidth, visible: stack.clientWidth };
});
assert.ok(mobile.content <= mobile.visible + 2, JSON.stringify(mobile));
await page.screenshot({ path: '/tmp/droplogic-context-stack-mobile.png' });
await page.setViewportSize({ width: 1280, height: 900 });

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
