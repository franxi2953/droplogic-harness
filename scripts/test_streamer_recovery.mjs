import assert from "node:assert/strict";
import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const jpeg = Buffer.from(
  "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAAEAAQDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwCnRRRXYch//9k=",
  "base64",
);
const activity = new Map();
let connections = 0;
const server = createServer((request, response) => {
  const url = new URL(request.url, "http://localhost");
  if (url.pathname === "/") {
    response.setHeader("Content-Type", "text/html");
    response.end(`<!doctype html><link rel="stylesheet" href="/styles.css">
      <div class="viewer streamer" style="width:400px;height:300px;position:relative">
        <img id="streamerFrame"><canvas id="streamerCanvas"></canvas>
        <div id="streamerConnectionStatus" class="streamer-connection-status" hidden>Stream disconnected. Retrying...</div>
        <div id="streamerProcessingStatus" class="streamer-processing-status" hidden>Processing latest frame...</div>
      </div><code id="streamerMeta"></code><canvas id="streamerHistogram" width="320" height="136"></canvas>`);
    return;
  }
  if (url.pathname === "/styles.css") {
    response.setHeader("Content-Type", "text/css");
    response.end(readFileSync(resolve(root, "frontend/styles.css")));
    return;
  }
  if (url.pathname === "/stream/streamer-status") {
    response.setHeader("Content-Type", "application/json");
    response.end(JSON.stringify(activity.get(url.searchParams.get("id")) || { active: false, last_byte_at: 0 }));
    return;
  }
  if (url.pathname === "/stream/streamer.mjpg") {
    const id = url.searchParams.get("stream_id");
    const current = ++connections;
    activity.set(id, { active: true, last_byte_at: Date.now() / 1000 });
    response.writeHead(200, { "Content-Type": "multipart/x-mixed-replace; boundary=frame" });
    const send = () => {
      response.write(`--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ${jpeg.length}\r\n\r\n`);
      response.write(jpeg);
      response.write("\r\n");
      activity.get(id).last_byte_at = Date.now() / 1000;
    };
    send();
    let count = 1;
    const timer = setInterval(() => {
      send();
      if (current === 1 && ++count === 4) clearInterval(timer);
    }, 120);
    response.on("close", () => {
      clearInterval(timer);
      activity.get(id).active = false;
    });
    return;
  }
  response.writeHead(404).end();
});

await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.addScriptTag({ path: resolve(root, "frontend/app.js") });
  await page.evaluate(() => {
    state.streamerLevels.panelOpen = true;
    state.streamerLevels.black = 20;
    state.streamerLevels.white = 200;
    state.streamerView.directActive = true;
    state.streamerView.directUrl = "/stream/streamer.mjpg";
    const img = document.getElementById("streamerFrame");
    img.addEventListener("load", () => {
      state.streamerView.directLoaded = true;
      state.streamerView.directRetryCount = 0;
      setStreamerConnectionState("connected");
      ensureStreamerLevelsLiveLoop();
    });
    img.addEventListener("error", failDirectStreamer);
    updateStreamerLevelsDisplayMode();
    refreshDirectStreamerSrc();
  });
  await page.waitForFunction(() => document.querySelector(".viewer.streamer").classList.contains("levels-ready"));
  const first = await page.evaluate(() => {
    const viewer = document.querySelector(".viewer.streamer");
    const pixel = document.getElementById("streamerCanvas").getContext("2d").getImageData(0, 0, 1, 1).data;
    return { pixel: Array.from(pixel), rawVisibility: getComputedStyle(document.getElementById("streamerFrame")).visibility,
      histogramTotal: state.streamerLevels.histogram?.total || 0, processed: state.streamerLevels.processedReady,
      disconnected: viewer.classList.contains("stream-disconnected") };
  });
  assert.equal(first.rawVisibility, "hidden");
  assert.equal(first.processed, true);
  assert.ok(first.histogramTotal > 0);
  assert.ok(first.pixel[0] > 100 && first.pixel[0] < 150);
  await page.waitForFunction(() => document.querySelector(".viewer.streamer").classList.contains("stream-disconnected"), { timeout: 12000 });
  await page.waitForFunction(() => !document.querySelector(".viewer.streamer").classList.contains("stream-disconnected") && state.streamerView.directLoaded, { timeout: 10000 });
  assert.ok(connections >= 2);
  assert.equal(await page.evaluate(() => getComputedStyle(document.getElementById("streamerFrame")).visibility), "hidden");
  await page.evaluate(() => {
    state.streamerLevels.black = 0;
    state.streamerLevels.white = 255;
    setStreamerLevelsPanelOpen(false);
  });
  assert.equal(await page.evaluate(() => getComputedStyle(document.getElementById("streamerFrame")).visibility), "visible");
  await page.evaluate(() => setStreamerLevelsPanelOpen(true));
  await page.waitForFunction(() => document.querySelector(".viewer.streamer").classList.contains("levels-ready"));
  assert.equal(await page.evaluate(() => getComputedStyle(document.getElementById("streamerFrame")).visibility), "hidden");
  const waiting = await page.evaluate(() => {
    drawStreamerSourceFrame = () => null;
    state.streamerLevels.processedReady = false;
    updateStreamerLevelsDisplayMode();
    renderStreamerProcessedFrame();
    return {
      statusVisible: !document.getElementById("streamerProcessingStatus").hidden,
      rawVisibility: getComputedStyle(document.getElementById("streamerFrame")).visibility,
    };
  });
  // Until the processed canvas is ready, keep a healthy raw feed visible.
  assert.equal(waiting.statusVisible, false);
  assert.equal(waiting.rawVisibility, "visible");
  const withoutSource = await page.evaluate(() => {
    state.streamerView.directLoaded = false;
    updateStreamerLevelsDisplayMode();
    return !document.getElementById("streamerProcessingStatus").hidden;
  });
  assert.equal(withoutSource, true);
  console.log("Streamer processing and reconnection passed");
} finally {
  await browser.close();
  server.closeAllConnections();
  server.close();
}
