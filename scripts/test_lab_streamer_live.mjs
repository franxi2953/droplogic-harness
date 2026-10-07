import assert from "node:assert/strict";
import { chromium } from "playwright";

const url = process.env.DASHBOARD_URL || "http://127.0.0.1:8787/";
const browser = await chromium.launch({ headless: true });

async function startDisplayMonitor(page) {
  await page.evaluate(() => {
    window.__streamerDisplaySamples = [];
    window.__streamerDisplayTimer = window.setInterval(() => {
      const img = document.getElementById("streamerFrame");
      const canvas = document.getElementById("streamerCanvas");
      const viewer = img.closest(".viewer.streamer");
      const expectedProcessed = state.streamerLevels.panelOpen
        || state.streamerLevels.autoLive
        || streamerLevelsHasAdjustment();
      const ready = viewer.classList.contains("levels-ready");
      const status = document.getElementById("streamerProcessingStatus");
      const sample = {
        expectedProcessed, ready,
        rawVisible: getComputedStyle(img).visibility !== "hidden",
        canvasVisible: getComputedStyle(canvas).display !== "none",
        waitingVisible: !status.hidden,
        disconnected: viewer.classList.contains("stream-disconnected"),
      };
      if (ready && canvas.width && canvas.height) {
        const preview = document.createElement("canvas");
        preview.width = 8;
        preview.height = 8;
        const ctx = preview.getContext("2d", { willReadFrequently: true });
        ctx.drawImage(canvas, 0, 0, 8, 8);
        const pixels = ctx.getImageData(0, 0, 8, 8).data;
        sample.hasSignal = pixels.some((value, index) => index % 4 !== 3 && value > 8);
      }
      window.__streamerDisplaySamples.push(sample);
    }, 40);
  });
}

async function assertDisplayMonitor(page) {
  const samples = await page.evaluate(() => {
    window.clearInterval(window.__streamerDisplayTimer);
    return window.__streamerDisplaySamples;
  });
  const active = samples.filter((item) => item.expectedProcessed);
  assert.ok(active.length >= 100, `too few processed-display observations: ${active.length}`);
  assert.ok(active.every((item) => !item.rawVisible), "raw MJPEG blinked through active histogram");
  assert.ok(active.every((item) => item.ready ? item.canvasVisible : item.waitingVisible || item.disconnected),
    "processed display became blank without a processing or disconnection state");
  assert.ok(active.every((item) => !item.ready || item.hasSignal), "processed canvas became black");
  assert.ok(active.some((item) => item.ready && item.canvasVisible), "processed canvas was never visible");
  console.log(`display continuity: ${active.length} active observations, no raw-frame blink`);
}

async function sample(page) {
  return page.evaluate(async () => {
    const img = document.getElementById("streamerFrame");
    const canvas = document.getElementById("streamerCanvas");
    const viewer = img.closest(".viewer.streamer");
    const source = drawStreamerSourceFrame(256);
    const checksum = (pixels) => {
      let sum = 0;
      for (let index = 0; index < pixels.length; index += 97) {
        sum = (sum + pixels[index] * (index + 1)) >>> 0;
      }
      return sum;
    };
    const raw = source ? checksum(source.ctx.getImageData(0, 0, source.width, source.height).data) : 0;
    const processed = canvas.width && canvas.height
      ? checksum(canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height).data) : 0;
    const streamId = new URL(img.currentSrc).searchParams.get("stream_id");
    const response = await fetch(`/stream/streamer-status?id=${encodeURIComponent(streamId)}`, { cache: "no-store" });
    const status = await response.json();
    return {
      raw, processed, streamId, active: status.active,
      lastByteAt: Number(status.last_byte_at || 0),
      ageSeconds: Date.now() / 1000 - Number(status.last_byte_at || 0),
      ready: state.streamerLevels.processedReady,
      rawVisibility: getComputedStyle(img).visibility,
      canvasVisibility: getComputedStyle(canvas).display,
      disconnected: viewer.classList.contains("stream-disconnected"),
      histogramTotal: state.streamerLevels.histogram?.total || 0,
      processedCount: window.__processedCount || 0,
      source: state.live?.visualizers?.streamer?.source,
      captureErrorCount: state.live?.visualizers?.streamer?.frame_metrics?.capture_error_count || 0,
    };
  });
}

async function phase(page, name, { processed = false, count = 10 } = {}) {
  const samples = [];
  for (let index = 0; index < count; index += 1) {
    await page.waitForTimeout(850);
    samples.push(await sample(page));
  }
  const distinctRaw = new Set(samples.map((item) => item.raw)).size;
  const distinctProcessed = new Set(samples.map((item) => item.processed)).size;
  const bytesAdvanced = samples.at(-1).lastByteAt - samples[0].lastByteAt;
  assert.ok(distinctRaw >= 3, `${name}: camera pixels did not advance`);
  assert.ok(bytesAdvanced >= 4, `${name}: MJPEG bytes stopped advancing`);
  assert.ok(samples.every((item) => item.active && item.ageSeconds < 4), `${name}: stream stalled`);
  assert.ok(samples.every((item) => !item.disconnected), `${name}: disconnection remained visible`);
  if (processed) {
    assert.ok(samples.every((item) => item.ready && item.rawVisibility === "hidden" && item.canvasVisibility === "block"),
      `${name}: an unprocessed frame or empty canvas became visible`);
    assert.ok(distinctProcessed >= 3, `${name}: processed frames did not advance`);
    assert.ok(samples.at(-1).processedCount - samples[0].processedCount >= 10,
      `${name}: processing loop stopped`);
    assert.ok(samples.every((item) => item.histogramTotal > 0), `${name}: histogram lost frame data`);
  } else {
    assert.ok(samples.every((item) => item.rawVisibility === "visible"), `${name}: direct stream hidden`);
  }
  console.log(`${name}: ${count} samples, ${distinctRaw} raw frames, ${distinctProcessed} processed frames, ${bytesAdvanced.toFixed(1)} s of MJPEG data`);
  return samples;
}

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.goto(url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => state.live?.visualizers?.streamer?.stream?.available === true, { timeout: 30000 });
  await page.waitForFunction(() => state.streamerView.directLoaded && document.getElementById("streamerFrame").naturalWidth > 0,
    { timeout: 20000 });
  await page.evaluate(() => {
    window.__processedCount = 0;
    const original = renderStreamerProcessedFrame;
    renderStreamerProcessedFrame = (...args) => {
      const ready = original(...args);
      if (ready) window.__processedCount += 1;
      return ready;
    };
  });

  await phase(page, "direct");
  await startDisplayMonitor(page);
  await page.locator("#streamerLevelsToggle").click();
  await page.waitForFunction(() => state.streamerLevels.processedReady, { timeout: 15000 });
  await page.locator("#streamerBlackLevel").fill("25");
  await page.locator("#streamerWhiteLevel").fill("220");
  await phase(page, "manual histogram", { processed: true });
  await page.locator("#streamerLevelsAutoLive").click();
  await phase(page, "auto live histogram", { processed: true });

  const oldId = await page.evaluate(() => state.streamerView.directStreamId);
  await page.evaluate(() => failDirectStreamer());
  await page.waitForFunction(() => document.querySelector(".viewer.streamer").classList.contains("stream-disconnected"));
  await page.waitForFunction((id) => state.streamerView.directStreamId !== id && state.streamerView.directLoaded,
    oldId, { timeout: 15000 });
  await phase(page, "reconnected histogram", { processed: true, count: 7 });
  await assertDisplayMonitor(page);
  console.log("Lab camera MJPEG and histogram test passed");
} finally {
  await browser.close();
}
