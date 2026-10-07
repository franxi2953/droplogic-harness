import assert from "node:assert/strict";
import http from "node:http";
import { mkdir, readFile } from "node:fs/promises";
import { dirname, extname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const output = resolve(root, "runtime/ui-tests");
const mime = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css" };
const server = http.createServer(async (request, response) => {
  try {
    const file = resolve(root, "frontend", new URL(request.url, "http://localhost").pathname.slice(1) || "index.html");
    const data = await readFile(file);
    response.writeHead(200, { "Content-Type": mime[extname(file)] || "application/octet-stream" });
    response.end(data);
  } catch { response.writeHead(404); response.end("not found"); }
});
await new Promise((done) => server.listen(0, "127.0.0.1", done));
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1500, height: 940 } });
const errors = [];
page.on("pageerror", (error) => errors.push(String(error)));
await page.addInitScript(() => {
  const status = {
    run_id: "lineage-test", now: "Idle", agent_busy: false, agent_queue_length: 0,
    mcp: { running: false }, ai: { configured: false, profiles: [] }, speech: { enabled: false },
    goal: { objective: "", status: "none", active: false }, runs: [], event_wakeups: [],
  };
  window.testSentMessages = [];
  class FakeWebSocket {
    static OPEN = 1;
    constructor() { this.readyState = 1; queueMicrotask(() => this.onopen?.()); }
    send(raw) {
      const message = JSON.parse(raw);
      window.testSentMessages.push(message);
      if (message.type === "get_status") this.onmessage?.({ data: JSON.stringify({ type: "status", status }) });
    }
    close() { this.readyState = 3; this.onclose?.(); }
  }
  window.WebSocket = FakeWebSocket;
});
const catalog = [
  { id: 0, name: "Buffer", description: "Original <buffer> & salts", active: false },
  { id: 1, name: "Enzyme", description: "T7 polymerase source", active: false },
  { id: 2, name: "Template", active: false },
  { id: 3, name: "Salt", active: true },
  { id: 4, name: "Mastermix", parent_ids: [0, 1], active: false },
  { id: 5, name: "Aliquot", parent: 4, active: false },
  { id: 6, name: "Reaction", parent_ids: [2, 5], active: true, description: "Template and aliquot merged" },
  { id: 7, name: "Control", parent_ids: [4], active: true },
  { id: 8, name: "Historical", parent_ids: [99], active: true },
];
async function setCatalog(items) {
  await page.evaluate((droplet_catalog) => {
    state.live = { scene: { available: true, matrix: { shape: [128, 128], active_count: 0 }, droplets: [], droplet_catalog } };
    renderMatrixPanel(state.live);
  }, items);
}
async function waitLayout(count) {
  await page.waitForFunction((count) => !document.querySelector("#matrixLineageList").hasAttribute("aria-busy") && document.querySelectorAll(".lineage-node").length === count, count);
}
async function geometry() {
  return page.evaluate(() => ({
    nodes: [...document.querySelectorAll(".lineage-node")].map((n) => ({
      id: Number(n.dataset.dropletId), x: parseFloat(n.style.left), y: parseFloat(n.style.top), w: 188, h: 92,
    })),
    paths: [...document.querySelectorAll(".lineage-edges path")].map((p) => p.getAttribute("d")),
  }));
}
function checkGeometry({ nodes, paths }, items) {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  assert.equal(byId.size, nodes.length, "Each droplet must appear only once");
  const roots = items.filter((n) => !(n.parent_ids?.length || n.parent !== undefined));
  assert.equal(new Set(roots.map((n) => byId.get(n.id).y)).size, 1, "Original sources belong at the top");
  for (const node of nodes) for (const other of nodes) {
    if (node.id === other.id) continue;
    assert.ok(node.x + node.w <= other.x || other.x + other.w <= node.x || node.y + node.h <= other.y || other.y + other.h <= node.y, `Overlapping droplets ${node.id}, ${other.id}`);
  }
  for (const item of items) for (const parent of [...(item.parent_ids || []), ...(item.parent === undefined ? [] : [item.parent])]) {
    assert.ok(byId.get(parent).y + 92 < byId.get(item.id).y, `Parent ${parent} must be above child ${item.id}`);
  }
  for (const path of paths) {
    const points = [...path.matchAll(/[ML]([\d.]+) ([\d.]+)/g)].map((p) => [+p[1], +p[2]]);
    for (let i = 1; i < points.length; i++) assert.ok(Math.abs(points[i][0] - points[i - 1][0]) < 0.001 || Math.abs(points[i][1] - points[i - 1][1]) < 0.001, `Diagonal edge: ${path}`);
  }
}
try {
  await page.goto(`http://127.0.0.1:${server.address().port}/`, { waitUntil: "domcontentloaded" });
  const recovered = await page.evaluate(() => window.DropletLineage.catalogForScene({
    droplet_catalog: [{ id: 6, name: "Current", active: true, parent_ids: [4, 5] }],
    plan: { actions: [
      { droplet_ids: [1, 4], data: { reservoir_id: 1, new_droplet_id: 4 } },
      { droplet_ids: [4, 5, 6], data: { merged_droplet_id: 6, droplet_ids: [4, 5] } },
    ] },
  }));
  assert.deepEqual(recovered.find((n) => n.id === 4).parent_ids, [1]);
  assert.equal(recovered.find((n) => n.id === 4).metadata_missing, true);
  assert.equal(recovered.find((n) => n.id === 6).name, "Current");
  assert.equal(recovered.find((n) => n.id === 6).active, true);
  await setCatalog(catalog);
  await page.locator("#matrixLineageToggle").click();
  await waitLayout(10); // Nine known droplets plus one legacy missing parent.
  assert.equal(await page.locator("#matrixLineagePanel").evaluate((n) => n.open), true);
  assert.equal(await page.locator("#matrixLineagePanel").evaluate((n) => getComputedStyle(n, "::backdrop").backgroundColor), "rgba(6, 10, 13, 0.9)");
  assert.equal(await page.locator(".lineage-node.missing").getAttribute("data-droplet-id"), "99");
  checkGeometry(await geometry(), catalog);
  await page.locator('[data-droplet-id="0"]').hover();
  assert.equal(await page.locator(".lineage-description").textContent(), "Original <buffer> & salts");
  assert.equal(await page.locator("#lineageDetail buffer").count(), 0, "Metadata must be escaped");
  await page.locator('[data-droplet-id="4"]').click();
  assert.equal(await page.locator('[data-droplet-id="0"]').evaluate((n) => n.classList.contains("dimmed")), false, "ID zero ancestor must highlight");
  assert.equal(await page.locator('[data-droplet-id="6"]').evaluate((n) => n.classList.contains("dimmed")), false);
  assert.equal(await page.locator('[data-droplet-id="3"]').evaluate((n) => n.classList.contains("dimmed")), true);
  await page.locator("#lineageSearch").fill("Reaction");
  assert.equal(await page.locator(".lineage-node.search-match").getAttribute("data-droplet-id"), "6");
  await page.locator("#lineageSearch").fill("");
  const zoom = await page.locator("#lineageZoomLabel").textContent();
  await page.locator("#lineageZoomIn").click();
  assert.notEqual(await page.locator("#lineageZoomLabel").textContent(), zoom);
  await page.locator("#lineageFit").click();
  const before = await page.evaluate(() => window.testSentMessages.length);
  await page.keyboard.press("ArrowRight");
  assert.equal(await page.evaluate(() => window.testSentMessages.length), before, "Modal arrows must not send hardware commands");
  await mkdir(output, { recursive: true });
  await page.screenshot({ path: resolve(output, "droplet-lineage-desktop.png") });
  await page.keyboard.press("Escape");
  assert.equal(await page.locator("#matrixLineageToggle").getAttribute("aria-expanded"), "false");
  assert.equal(await page.evaluate(() => document.activeElement.id), "matrixLineageToggle");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator("#matrixLineageToggle").click();
  await page.locator("#lineageFit").click();
  assert.ok(parseInt(await page.locator("#lineageZoomLabel").textContent()) >= 65);
  assert.ok(await page.locator("#matrixLineagePanel").evaluate((n) => n.getBoundingClientRect().right <= innerWidth));
  await page.screenshot({ path: resolve(output, "droplet-lineage-mobile.png") });
  await page.locator("#matrixLineageClose").click();
  await page.setViewportSize({ width: 1500, height: 940 });
  await page.locator("#matrixLineageToggle").click();
  await page.mouse.click(2, 2); // Backdrop closes without activating underlying UI.
  assert.equal(await page.locator("#matrixLineagePanel").evaluate((n) => n.open), false);
  await page.locator("#matrixLineageToggle").click();
  const many = Array.from({ length: 120 }, (_, id) => ({ id, name: `Drop${id}`, active: id >= 100, parent_ids: id < 10 ? [] : [Math.floor((id - 10) / 2)] }));
  await setCatalog(many);
  await waitLayout(120);
  checkGeometry(await geometry(), many);
  // An older async layout must never overwrite the latest scene, including an empty scene.
  await page.evaluate((items) => { window.DropletLineage.render({ droplet_catalog: items }); state.live.scene.droplet_catalog = []; renderMatrixPanel(state.live); }, catalog);
  await page.waitForFunction(() => !document.querySelector("#matrixLineageList").hasAttribute("aria-busy"));
  assert.equal(await page.locator(".lineage-node").count(), 0);
  assert.match(await page.locator("#matrixLineageList").textContent(), /No droplets recorded/);
  assert.deepEqual(errors, []);
  console.log(`Droplet lineage Playwright checks passed; screenshots in ${output}`);
} finally {
  await browser.close();
  await new Promise((done) => server.close(done));
}
