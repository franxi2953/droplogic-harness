import { chromium } from "playwright";

const url = process.argv[2] || "http://127.0.0.1:8787/";
const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1680, height: 1040 } });

try {
  await page.goto(url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => {
    const state = window.__droplogicDebug?.state;
    return state?.ws?.readyState === WebSocket.OPEN
      && state?.liveWs?.readyState === WebSocket.OPEN
      && state?.stageWs?.readyState === WebSocket.OPEN
      && state?.stageWsCanMove === true
      && state?.live?.scene?.available
      && state?.live?.runtime?.system?.loaded
      && verifiedStagePosition();
  }, null, { timeout: 60000 });

  const target = await page.evaluate(() => {
    const state = window.__droplogicDebug.state;
    const scene = state.live.scene;
    const start = verifiedStagePosition();
    const queue = state.live.runtime?.system?.queue_summary;
    if (!start || Number(queue?.pending_commands) !== 0) {
      throw new Error("Stage position or idle hardware queue is unavailable");
    }
    const electrode = electrodeFromStage(scene, start);
    const shape = matrixShape(scene);
    const baseRow = Math.round(electrode.row);
    const baseCol = Math.round(electrode.col);
    const candidatePairs = [[baseRow + 1, baseCol], [baseRow - 1, baseCol],
      [baseRow, baseCol + 1], [baseRow, baseCol - 1]];
    const candidates = candidatePairs.map(([row, col]) => ({
      row, col, position: stageFromElectrode(scene, row, col),
    }));
    const candidate = candidates.find(({ row, col, position }) => row >= 0 && row < shape[0] && col >= 0 && col < shape[1]
      && position && Math.abs(position.X - start.X) <= 300 && Math.abs(position.Y - start.Y) <= 300
      && Math.abs(position.Z - start.Z) <= 20);
    if (!candidate) {
      throw new Error(`Adjacent electrode mapping exceeded the test move limit: ${JSON.stringify({start, electrode, candidates})}`);
    }
    const { row, col, position } = candidate;
    const canvas = document.querySelector("#matrixScene");
    const rect = canvas.getBoundingClientRect();
    const geometry = matrixSceneGeometry(
      Math.round(rect.width), Math.round(rect.height), shape[0], shape[1],
    );
    const point = matrixContinuousCellCenter(geometry, row, col);
    window.__stageBenchmark = {
      sentAt: null, sentWallAt: null, pointerUpAt: null, reads: [], command: null,
      resultAt: null, result: null,
    };
    const originalSend = state.stageWs.send.bind(state.stageWs);
    state.stageWs.send = (raw) => {
      const message = JSON.parse(raw);
      if (message.type === "mcp_tool" && message.tool === "move_stage") {
        window.__stageBenchmark.sentAt = performance.now();
        window.__stageBenchmark.sentWallAt = Date.now() / 1000;
        window.__stageBenchmark.command = message;
      }
      originalSend(raw);
    };
    canvas.addEventListener("pointerup", (event) => {
      if (event.shiftKey) window.__stageBenchmark.pointerUpAt = performance.now();
    }, { capture: true, once: true });
    state.stageWs.addEventListener("message", (event) => {
      let message;
      try { message = JSON.parse(event.data); } catch { return; }
      if (message.type !== "stage_readback") return;
      const readback = message.readback;
      if (readback?.session_id !== runtimeSessionIdFromLive()) return;
      const perf = state.stageReadbackPerf;
      const sample = {
        at: performance.now(),
        position: readback.position,
        observedAt: readback.observed_at,
        readback_to_ws_ms: Date.now() - (readback.read_started_at ?? readback.observed_at) * 1000,
        hardware_read_ms: readback.read_duration_ms ?? null,
        received_to_draw_ms: perf?.observedAt === readback.observed_at && perf.paintedAt
          ? perf.paintedAt - perf.receivedAt : null,
      };
      window.__stageBenchmark.reads.push(sample);
      requestAnimationFrame(() => { sample.presentedAt = performance.now(); });
    });
    state.stageWs.addEventListener("message", (event) => {
      let message;
      try { message = JSON.parse(event.data); } catch { return; }
      if (message.type === "tool_result" && message.event?.tool === "move_stage") {
        window.__stageBenchmark.resultAt = performance.now();
        window.__stageBenchmark.result = message;
      }
    });
    return { start, position, electrode: { row, col },
      click: { x: rect.x + point.x, y: rect.y + point.y } };
  });

  await page.mouse.move(target.click.x, target.click.y);
  await page.keyboard.down("Shift");
  await page.mouse.down();
  await page.mouse.up();
  await page.keyboard.up("Shift");
  await page.waitForFunction(() => window.__stageBenchmark?.command, null, { timeout: 5000 });
  await page.waitForFunction((expected) => {
    const position = verifiedStagePosition();
    return position && Math.abs(position.X - expected.X) <= 2
      && Math.abs(position.Y - expected.Y) <= 2;
  }, target.position, { timeout: 30000 });
  await page.waitForFunction(() => window.__stageBenchmark.reads.some((item) => item.presentedAt),
    null, { timeout: 1000 });
  await page.waitForFunction(() => window.__stageBenchmark.resultAt !== null,
    null, { timeout: 30000 });

  const result = await page.evaluate((target) => {
    const bench = window.__stageBenchmark;
    const moved = bench.reads.filter((item) =>
      Math.abs(item.position.X - target.start.X) > 2
      || Math.abs(item.position.Y - target.start.Y) > 2);
    const firstPresentedMotion = moved.find((item) => item.presentedAt !== undefined);
    const distinct = [...new Set(moved.map((item) => `${item.position.X},${item.position.Y}`))];
    const queueAt = Number(bench.result?.event?.dashboard_timing?.stage_queue_enqueued_at);
    return {
      start: target.start,
      target: target.position,
      electrode: target.electrode,
      command: bench.command?.arguments,
      pointer_to_send_ms: +(bench.sentAt - bench.pointerUpAt).toFixed(2),
      send_to_first_read_ms: moved.length ? +(moved[0].at - bench.sentAt).toFixed(2) : null,
      click_to_first_motion_frame_ms: firstPresentedMotion
        ? +(firstPresentedMotion.presentedAt - bench.pointerUpAt).toFixed(2) : null,
      send_to_result_ms: bench.resultAt ? +(bench.resultAt - bench.sentAt).toFixed(2) : null,
      send_to_queue_ms: Number.isFinite(queueAt) && queueAt > 0
        ? +((queueAt - bench.sentWallAt) * 1000).toFixed(2) : null,
      result_to_first_read_ms: bench.resultAt && moved.length
        ? +(moved[0].at - bench.resultAt).toFixed(2) : null,
      result_timing: bench.result?.event?.dashboard_timing,
      read_count: bench.reads.length,
      distinct_moving_positions: distinct.length,
      hardware_read_ms: moved.map((item) => item.hardware_read_ms),
      readback_to_ws_ms: moved.map((item) => +item.readback_to_ws_ms.toFixed(2)),
      received_to_draw_ms: moved.map((item) => item.received_to_draw_ms === null
        ? null : +item.received_to_draw_ms.toFixed(2)),
      readback_to_next_frame_ms: moved.filter((item) => item.presentedAt)
        .map((item) => +(item.presentedAt - item.at + item.readback_to_ws_ms).toFixed(2)),
      final: verifiedStagePosition(),
      matrix_label: document.querySelector("#matrixMeta")?.textContent,
    };
  }, target);
  const firstPresentedReadbackMs = result.readback_to_next_frame_ms.find((value) => value !== null);
  result.latency_budget_ms = 100;
  result.pointer_to_send_within_budget = result.pointer_to_send_ms >= 0
    && result.pointer_to_send_ms <= result.latency_budget_ms;
  result.command_to_queue_within_budget = result.send_to_queue_ms !== null
    && result.send_to_queue_ms >= 0 && result.send_to_queue_ms <= result.latency_budget_ms;
  result.real_position_to_frame_within_budget = firstPresentedReadbackMs !== undefined
    && result.readback_to_next_frame_ms.every((value) => value >= 0 && value <= result.latency_budget_ms);
  result.click_to_first_motion_frame_within_budget = result.click_to_first_motion_frame_ms !== null
    && result.click_to_first_motion_frame_ms >= 0
    && result.click_to_first_motion_frame_ms <= result.latency_budget_ms;
  console.log(JSON.stringify(result, null, 2));
  if (!result.pointer_to_send_within_budget || !result.command_to_queue_within_budget
      || !result.real_position_to_frame_within_budget
      || !result.click_to_first_motion_frame_within_budget) {
    process.exitCode = 1;
  }
} finally {
  await browser.close();
}
