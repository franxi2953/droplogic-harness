import assert from "node:assert/strict";
import http from "node:http";
import { readFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const frontendRoot = resolve(repoRoot, "frontend");
const oldRunId = "run-old";
const newRunId = "run-new";
const oldObjective = "previous melting curve protocol";

function status(runId, objective = "") {
  return {
    run_id: runId,
    now: "Idle",
    goal: {
      objective,
      status: objective ? "active" : "none",
      active: Boolean(objective),
      paused: false,
      complete: false,
      max_chars: 4000,
    },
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
}

const server = http.createServer(async (request, response) => {
  const path = new URL(request.url, "http://127.0.0.1").pathname;
  const file = path === "/" ? "index.html" : path.slice(1);
  try {
    const data = await readFile(resolve(frontendRoot, file));
    response.writeHead(200, { "Content-Type": file.endsWith(".js") ? "text/javascript" : "text/html" });
    response.end(data);
  } catch {
    response.writeHead(404);
    response.end("not found");
  }
});

await new Promise((resolveServer) => server.listen(0, "127.0.0.1", resolveServer));
const address = server.address();
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage();
const sent = [];
const errors = [];
page.on("pageerror", (error) => errors.push(String(error)));

await page.addInitScript(({ oldRunId, newRunId, oldObjective }) => {
  class FakeWebSocket {
    static OPEN = 1;
    constructor(url) {
      this.readyState = FakeWebSocket.OPEN;
      if (url.endsWith("/ws")) window.__mainSocket = this;
      queueMicrotask(() => this.onopen?.());
    }
    send(raw) {
      const message = JSON.parse(raw);
      window.__sentMessages.push(message);
      if (message.type === "get_status") {
        this.onmessage?.({ data: JSON.stringify({ type: "status", status: window.__status }) });
      } else if (message.type === "new_run") {
        // Deliberately leave the previous run/goal visible for a moment. This
        // reproduces the real race that used to resubmit the old objective
        // when Set was clicked before run_loaded arrived.
        setTimeout(() => {
          window.__status = {
            ...window.__status,
            run_id: newRunId,
            goal: { objective: "", status: "none", active: false, paused: false, complete: false, max_chars: 4000 },
          };
          this.onmessage?.({
            data: JSON.stringify({
              type: "run_loaded",
              status: window.__status,
              runs: [],
              events: [],
              event_window: {},
              temperature_history: { samples: [] },
            }),
          });
        }, 250);
      }
    }
    close() {
      this.readyState = 3;
      this.onclose?.();
    }
  }
  window.__sentMessages = [];
  window.__status = {
    run_id: oldRunId,
    now: "Idle",
    goal: { objective: oldObjective, status: "active", active: true, paused: false, complete: false, max_chars: 4000 },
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
  window.WebSocket = FakeWebSocket;
}, { oldRunId, newRunId, oldObjective });

await page.goto(`http://127.0.0.1:${address.port}/`, { waitUntil: "domcontentloaded" });
await page.waitForFunction(() => window.__sentMessages?.some((message) => message.type === "get_status"));

await page.evaluate(() => {
  window.__mainSocket.onmessage({ data: JSON.stringify({
    type: "run_loaded",
    status: window.__status,
    runs: [],
    events: [{ type: "agent_message", text: "Old conversation marker", run_id: "run-old", t: 1 }],
    event_window: {},
    temperature_history: { samples: [] },
  }) });
});
assert.equal(await page.locator("#conversation").innerText().then((text) => text.includes("Old conversation marker")), true);
await page.locator("#newRun").click();
assert.equal(await page.locator("#conversation").innerText().then((text) => text.includes("Old conversation marker")), false);
await page.evaluate(() => {
  const deliver = (payload) => window.__mainSocket.onmessage({ data: JSON.stringify(payload) });
  deliver({ type: "event", event: { type: "ui_error", message: "Unrelated error", run_id: "run-old" } });
  deliver({ type: "run_loaded", status: window.__status, runs: [], events: [{ type: "agent_message", text: "Old conversation marker", t: 1 }] });
});
assert.equal(await page.locator("#conversation").innerText().then((text) => text.includes("Loading conversation")), true);
await page.locator("#setGoal").click();
const staleGoalMessages = await page.evaluate(() => (
  window.__sentMessages.filter((message) => message.type === "goal_set")
));
assert.deepEqual(staleGoalMessages, [], "empty Set reused the previous run objective");
await page.waitForFunction((runId) => window.__status?.run_id === runId, newRunId);
await page.locator("#agentPrompt").fill("new protocol objective");
await page.locator("#setGoal").click();

const goalMessage = await page.evaluate(() => window.__sentMessages.find((message) => message.type === "goal_set"));
assert.deepEqual(goalMessage, {
  type: "goal_set",
  objective: "new protocol objective",
  start_agent: true,
  run_id: newRunId,
});
assert.equal(errors.length, 0, errors.join("\n"));

await browser.close();
await new Promise((resolveServer) => server.close(resolveServer));
console.log("Playwright goal/run isolation test passed");
