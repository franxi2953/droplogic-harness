import assert from "node:assert/strict";
import http from "node:http";
import { mkdir, readFile } from "node:fs/promises";
import { dirname, extname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const frontendRoot = resolve(repoRoot, "frontend");
const output = resolve(repoRoot, "runtime", "ui-tests", "dashboard-layout.png");

const mime = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"};
const server = http.createServer(async (request, response) => {
  const url = new URL(request.url, "http://127.0.0.1");
  const file = url.pathname === "/" ? "index.html" : url.pathname.slice(1);
  try {
    const data = await readFile(resolve(frontendRoot, file));
    response.writeHead(200, {"Content-Type": mime[extname(file)] || "application/octet-stream", "Cache-Control": "no-store"});
    response.end(data);
  } catch {
    response.writeHead(404);
    response.end("not found");
  }
});

await new Promise((done) => server.listen(0, "127.0.0.1", done));
const address = server.address();
const browser = await chromium.launch({headless: true});
const page = await browser.newPage({viewport: {width: 1500, height: 940}});
const errors = [];
page.on("pageerror", (error) => errors.push(String(error)));
await page.addInitScript(() => {
  const status = {
    run_id: "layout-test", now: "Idle", agent_busy: false, agent_queue_length: 0,
    mcp: {running: false}, ai: {configured: false, profiles: []}, speech: {enabled: false},
    goal: {objective: "", status: "none", active: false}, runs: [], event_wakeups: [],
  };
  class FakeWebSocket {
    static OPEN = 1;
    constructor() { this.readyState = FakeWebSocket.OPEN; queueMicrotask(() => this.onopen?.()); }
    send(raw) {
      if (JSON.parse(raw).type === "get_status") this.onmessage?.({data: JSON.stringify({type: "status", status})});
    }
    close() { this.readyState = 3; this.onclose?.(); }
  }
  window.WebSocket = FakeWebSocket;
});

try {
  await page.goto(`http://127.0.0.1:${address.port}/`, {waitUntil: "domcontentloaded"});
  await page.waitForFunction(() => !document.querySelector("#matrixInitializationOverlay")?.hidden);
  const layout = await page.evaluate(() => {
    const conversation = document.querySelector(".conversation-panel").getBoundingClientRect();
    const streamer = document.querySelector(".streamer-panel").getBoundingClientRect();
    const matrix = document.querySelector(".matrix-panel").getBoundingClientRect();
    const menus = [...document.querySelectorAll(".menu-category > summary")].map((node) => {
      const style = getComputedStyle(node);
      return {name: node.textContent.trim(), background: style.backgroundColor, border: style.borderTopWidth};
    });
    return {conversationTop: conversation.top, streamerTop: streamer.top, matrixTop: matrix.top, menus};
  });
  assert.ok(Math.abs(layout.conversationTop - layout.streamerTop) <= 1, JSON.stringify(layout));
  assert.ok(Math.abs(layout.conversationTop - layout.matrixTop) <= 1, JSON.stringify(layout));
  assert.equal(layout.menus.length, 2, JSON.stringify(layout));
  assert.ok(layout.menus.every((menu) => menu.background !== "rgba(0, 0, 0, 0)" && menu.border !== "0px"), JSON.stringify(layout));
  assert.equal(await page.locator("#matrixEmpty").evaluate((node) => getComputedStyle(node).visibility), "hidden");
  const frameCoordinates = await page.evaluate(() => {
    const original = timelineExecutorBelongsToRun;
    timelineExecutorBelongsToRun = () => true;
    const scene = (executor) => ({
      available: true,
      timeline: {available: true, frame_count: 10},
      plan: {frame_count: 10},
      executor,
    });
    const values = {
      running: liveFrameCoordinate(scene({current_frame: 5, last_frame: {index: 4}})),
      complete: liveFrameCoordinate(scene({current_frame: 10, last_frame: {index: 9}})),
      lastFrameFallback: liveFrameCoordinate(scene({last_frame: {index: 4}})),
      initial: liveFrameCoordinate(scene({current_frame: 0})),
    };
    timelineExecutorBelongsToRun = original;
    return values;
  });
  assert.deepEqual(frameCoordinates, {running: 5, complete: 10, lastFrameFallback: 5, initial: 0});
  for (const viewport of [{width: 1500, height: 940}, {width: 390, height: 844}]) {
    await page.setViewportSize(viewport);
    await page.locator("#filtersToggle").click();
    const filters = await page.evaluate(() => {
      const rect = (selector) => {
        const box = document.querySelector(selector).getBoundingClientRect();
        return {top: box.top, bottom: box.bottom, left: box.left, right: box.right};
      };
      return {
        panel: rect(".conversation-panel"), filters: rect("#conversationFilters"),
        composer: rect(".composer"), goal: rect("#goalStrip"), conversation: rect("#conversation"),
        optionsVisible: getComputedStyle(document.querySelector("#filterOptions")).display !== "none",
      };
    });
    assert.ok(filters.optionsVisible, JSON.stringify({viewport, filters}));
    assert.ok(filters.filters.top >= filters.composer.bottom, JSON.stringify({viewport, filters}));
    assert.ok(filters.filters.top >= filters.goal.bottom, JSON.stringify({viewport, filters}));
    assert.ok(filters.filters.bottom <= filters.panel.bottom, JSON.stringify({viewport, filters}));
    assert.ok(filters.conversation.bottom <= filters.goal.top, JSON.stringify({viewport, filters}));
    await mkdir(dirname(output), {recursive: true});
    await page.screenshot({path: resolve(dirname(output), `conversation-filters-${viewport.width}.png`)});
    await page.locator("#filtersToggle").click();
    assert.equal(await page.locator("#filtersToggle").getAttribute("aria-expanded"), "false");
  }
  await page.setViewportSize({width: 1500, height: 940});
  await page.getByText("Laboratory", {exact: false}).click();
  assert.equal(await page.locator(".menu-category[open] .menu-items").count(), 1);
  await mkdir(dirname(output), {recursive: true});
  await page.screenshot({path: output});
  assert.equal(errors.length, 0, errors.join("\n"));
  console.log(`Dashboard layout Playwright test passed. Screenshot: ${output}`);
} finally {
  await browser.close();
  await new Promise((done) => server.close(done));
}
