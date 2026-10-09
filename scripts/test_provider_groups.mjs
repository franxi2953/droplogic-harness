import assert from "node:assert/strict";
import http from "node:http";
import { mkdir, readFile } from "node:fs/promises";
import { dirname, extname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const server = http.createServer(async (request, response) => {
  try {
    const file = resolve(root, "frontend", new URL(request.url, "http://localhost").pathname.slice(1) || "index.html");
    const data = await readFile(file);
    response.writeHead(200, { "Content-Type": { ".html": "text/html", ".js": "text/javascript", ".css": "text/css" }[extname(file)] || "application/octet-stream" });
    response.end(data);
  } catch { response.writeHead(404); response.end(); }
});
await new Promise(done => server.listen(0, "127.0.0.1", done));
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1500, height: 940 } });
const errors = [];
page.on("pageerror", error => errors.push(String(error)));
await page.addInitScript(() => {
  window.testSentMessages = [];
  class FakeWebSocket {
    static OPEN = 1;
    constructor() { this.readyState = 1; queueMicrotask(() => this.onopen?.()); }
    send(raw) { window.testSentMessages.push(JSON.parse(raw)); }
    close() { this.readyState = 3; }
  }
  window.WebSocket = FakeWebSocket;
});
const profiles = [
  { id: "rk-sol", label: "GPT-6 Sol · xhigh", model: "gpt-6-sol", provider_name: "openai", base_url: "https://rkapi.com/v1", reasoning_effort: "xhigh", wire_api: "responses", configured: true },
  { id: "or-sol", label: "GPT-6 Sol · xhigh", model: "openai/gpt-6-sol", provider_name: "openrouter", base_url: "https://openrouter.ai/api/v1", reasoning_effort: "xhigh", wire_api: "responses", configured: true },
  { id: "dgx", label: "DGX", model: "auto", provider_name: "dgx", base_url: "https://ml.invalid/v1", wire_api: "chat_completions", configured: true },
  { id: "or-claude", label: "Claude Opus 5", model: "anthropic/claude-opus-5", provider_name: "openrouter", base_url: "https://openrouter.ai/api/v1", wire_api: "anthropic_messages", configured: false },
];
try {
  await page.goto(`http://127.0.0.1:${server.address().port}/`, { waitUntil: "domcontentloaded" });
  await page.evaluate(profiles => {
    state.status = { run_id: "provider-test", ai: { active_profile: "rk-sol", profiles } };
    renderAiProfilePicker();
    state.settings.config = { ai: { active_profile: "rk-sol", profiles, api_keys: { rkapi: null, openrouter: null } }, paths: {}, protocol_webhook: {}, speech: {}, mcp: {}, researcher: {} };
    state.settings.activeTab = "ai";
    state.settings.open = true;
    document.querySelector("#settingsOverlay").hidden = false;
    renderSettings();
  }, profiles);
  assert.deepEqual(await page.locator("#aiProfileSelect optgroup").evaluateAll(nodes => nodes.map(n => n.label)), ["DGX", "OpenRouter", "RKAPI"]);
  assert.equal(await page.locator('#aiProfileSelect option[value="or-claude"]').evaluate(n => n.disabled), true);
  assert.equal((await page.locator('#aiProfileSelect option[value="or-sol"]').textContent()).match(/xhigh/g).length, 1);
  assert.equal(await page.locator("#aiProfileSelect").inputValue(), "rk-sol");
  await page.locator("#settingsClose").click();
  for (const id of ["or-sol", "rk-sol", "dgx"]) await page.locator("#aiProfileSelect").selectOption(id);
  assert.deepEqual(await page.evaluate(() => testSentMessages.filter(m => m.type === "set_ai_profile").map(m => m.profile_id)), ["or-sol", "rk-sol", "dgx"]);
  // A provider edit must regroup an existing picker, even if model/ID stay fixed.
  await page.evaluate(() => { state.status.ai.profiles[2].provider_name = "custom"; renderAiProfilePicker(); });
  assert.equal(await page.locator('#aiProfileSelect optgroup[label="custom"]').count(), 1);
  await page.evaluate(profiles => {
    state.settings.config = { ai: { active_profile: "rk-sol", profiles, api_keys: { rkapi: null, openrouter: null } }, paths: {}, protocol_webhook: {}, speech: {}, mcp: {}, researcher: {} };
    document.querySelector("#settingsOverlay").hidden = false;
    renderSettings();
  }, profiles);
  const container = page.locator('.settings-collapsible').filter({ has: page.locator('.settings-provider-list') });
  await container.locator(':scope > summary').click();
  assert.equal(await page.locator('.settings-provider').count(), 3);
  assert.equal(await page.locator('.settings-profile[open]').count(), 0);
  const orProfile = page.locator('[data-settings-profile-id="or-sol"]');
  await orProfile.locator(':scope > summary').click();
  await orProfile.locator('[data-setting-path=\'["ai","profiles",1,"label"]\']').fill("Edited OpenRouter Sol");
  const collected = await page.evaluate(() => collectSettings());
  assert.equal(collected.ai.profiles[1].label, "Edited OpenRouter Sol");
  assert.equal(collected.ai.profiles[0].label, profiles[0].label);
  assert.equal(await orProfile.locator('[data-remove-profile="1"]').count(), 1);
  assert.deepEqual(await page.locator('[data-setting-path=\'["ai","active_profile"]\'] optgroup').evaluateAll(nodes => nodes.map(n => n.label)), ["DGX", "OpenRouter", "RKAPI"]);
  await page.setViewportSize({ width: 390, height: 844 });
  assert.ok(await page.locator('.settings-panel').evaluate(n => n.scrollWidth <= n.clientWidth + 1));
  await page.setViewportSize({ width: 1500, height: 940 });
  await mkdir(resolve(root, "runtime/ui-tests"), { recursive: true });
  await page.screenshot({ path: resolve(root, "runtime/ui-tests/provider-groups.png") });
  assert.deepEqual(errors, []);
  console.log("Provider grouping, selection and Settings identity Playwright checks passed");
} finally { await browser.close(); server.close(); }
