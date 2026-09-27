import assert from 'node:assert/strict';
import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';

// Optional real-run fixture directory; no production connections or commands.
const fixture = process.argv[2];
const root = resolve(import.meta.dirname, '../frontend');
const events = fixture ? (await readFile(resolve(fixture, 'events.jsonl'), 'utf8')).trim().split('\n').map(JSON.parse) : [];
const scene = fixture ? JSON.parse(await readFile(resolve(fixture, 'dashboard_scene.json'), 'utf8')) : null;
const server = http.createServer(async (req, res) => {
  const file = new URL(req.url, 'http://localhost').pathname.slice(1) || 'index.html';
  try {
    res.setHeader('Content-Type', file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html');
    res.end(await readFile(resolve(root, file)));
  } catch { res.writeHead(404).end(); }
});
await new Promise(r => server.listen(0, '127.0.0.1', r));
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1500, height: 1000 } });
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  await page.addInitScript(() => {
    window.WebSocket = class {
      static OPEN = 1;
      constructor() { this.readyState = 1; }
      send(message) { (window.__sentMessages ||= []).push(JSON.parse(message)); }
      close() {}
    };
  });
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  const results = await page.evaluate(({ events, scene }) => {
    // Correctness first: append, successful reset, failed reset, new run.
    resetRunEvents([{ type: 'mcp_tool_result', tool: 'plan_move', result: { frame_span: [0, 39] } }]);
    if (timelineRunPlanEventFrameCount() !== 40) throw Error('initial extent');
    state.events.push({ type: 'mcp_tool_result', tool: 'clear_droplet_state', result: { ok: false, reset_executor: true, plan: { frame_count: 0 } } });
    if (timelineRunPlanEventFrameCount() !== 40) throw Error('failed reset removed plan');
    state.events.push({ type: 'mcp_tool_result', tool: 'clear_droplet_state', result: { ok: true, reset_executor: true, plan: { frame_count: 0 } } });
    state.events.push({ type: 'mcp_tool_result', tool: 'plan_move', result: { frame_span: [0, 4] } });
    if (timelineRunPlanEventFrameCount() !== 5) throw Error('reset extent');
    resetRunEvents([]);
    if (timelineRunPlanEventFrameCount() !== 0) throw Error('run leak');
    state.selectedRunId = 'long-run';
    state.runs = [{ run_id: 'long-run', created_at: '2026-09-27T03:29:00Z' }];
    const pagedTime = Date.parse('2026-09-27T15:17:55Z') / 1000;
    const executedTime = Date.parse('2026-09-27T04:00:22Z') / 1000;
    resetRunEvents([{ type: 'agent_response', t: pagedTime, text: 'Protocol complete' }]);
    resetTimelinePhotoEvents([{ type: 'melting_curve_capture_photo', t: executedTime, tool: 'start_melting_curve_capture',
      capture: { path: 'images/first.png', mime_type: 'image/png' } }]);
    const historicalScene = { available: true, timeline: { available: true, frame_count: 997, events: [] },
      executor: { frames_executed: 997, last_applied_frame: { index: 996, applied_at: executedTime } } };
    if (timelineRunStartTime() !== Date.parse('2026-09-27T03:29:00Z') / 1000) throw Error('paged event became run start');
    if (timelineFrameCount(historicalScene) !== 997) throw Error('plan was hidden by paged event time');
    if (timelinePhotoMarkers(historicalScene).length !== 1) throw Error('photo history was lost');
    state.ws.onmessage({ data: JSON.stringify({ type: 'run_loaded',
      status: { run_id: 'long-run', mcp: { running: false } }, runs: state.runs,
      events: [{ type: 'agent_response', t: pagedTime, text: 'Protocol complete' }],
      timeline_photo_events: state.timelinePhotoEvents, event_window: {},
      historical_scene: historicalScene, temperature_history: { samples: [] } }) });
    if (!state.live?.scene?.recovery_preview || timelineFrameCount(state.live.scene) !== 997) {
      throw Error('saved scene preview not available after MCP restart');
    }
    if (document.querySelector('#matrixInitializationOverlay')?.hidden !== false) {
      throw Error('saved scene preview must show the initialization overlay');
    }
    state.events = [];
    state.runs = [];
    state.live = null;
    if (timelineRunStartTime() !== null) throw Error('paged event fallback should not determine run start');
    resetTimelinePhotoEvents([]);
    state.temperatureSamples = Array.from({ length: 40000 }, (_, i) => ({ t: i * 1000, value: i === 12000 ? 95 : 25 }));
    boundLiveTemperatureHistory();
    if (state.temperatureSamples.length > 6000 || !state.temperatureSamples.some(p => p.value === 95)) throw Error('temperature extrema lost');
    if (!scene) return { correctness: true };
    state.selectedRunId = events[0].run_id;
    state.live = { scene };
    state.bottomTab = 'timeline';
    state.layout.collapsed.bottom = false;
    document.querySelector('[data-bottom-tab="timeline"]').click();
    resetRunEvents(events);
    const timings = [];
    for (let i = 0; i < 12; i++) {
      scene.revision = `test-${i}`; // live updates must not cause history reparse
      state.events.push({ type: 'state_changed', t: Date.now() / 1000 + i });
      const start = performance.now();
      renderPlanTimeline();
      timings.push(performance.now() - start);
    }
    return { correctness: true, eventCount: state.events.length, timings };
  }, { events, scene });
  console.log(JSON.stringify(results));
  assert.equal(errors.length, 0, errors.join('\n'));
  if (results.timings) {
    assert.ok(results.timings[0] < 1000, 'cold timeline rebuild blocks >1s');
    const steady = results.timings.slice(1).sort((a,b) => a-b);
    assert.ok(steady[Math.floor(steady.length / 2)] < 50, 'median live redraw blocks >50ms');
  }
  await page.evaluate(() => {
    state.status = { ...(state.status || {}), mcp: { running: true } };
    state.live = { runtime: { system: { loaded: true }, experiment_state: { restore_required: false } },
      scene: { available: true, recovery_preview: true } };
    state.initializationPending = false;
    state.restorationPending = false;
    renderInitializationState();
  });
  assert.equal(await page.locator('#systemInitializationState').isVisible(), false,
    'saved preview must not add a row below the loaded hardware state');
  if (scene) {
    await page.evaluate(scene => {
      state.status = { ...(state.status || {}), mcp: { running: true } };
      persistMatrixScene(scene, { scene });
      state.live = mergeLiveWithMatrixCache({ runtime: { session_id: 'new-session', system: { loaded: false } },
        scene: { available: false, system_loaded: false, session_id: 'new-session' } });
      renderInitializationState();
      renderPlanTimeline();
      renderMatrixPanel(state.live);
    }, scene);
    assert.equal(await page.locator('#matrixInitializationOverlay').isVisible(), true);
    assert.match(await page.locator('#matrixInitializationTitle').innerText(), /Initialize BoxMini/);
    assert.equal(await page.locator('#timelinePlay').isDisabled(), true);
    assert.equal(await page.locator('.viewer.matrix').evaluate(el => el.classList.contains('has-scene')), true);
    assert.equal(await page.evaluate(() => state.live.scene.plan.frame_count), scene.plan.frame_count);
    await page.locator('#initializeBoxMiniOverlay').click();
    const sent = await page.evaluate(() => window.__sentMessages.filter(m => m.tool === 'load_system'));
    assert.deepEqual(sent.at(-1).arguments, { system: 'boxmini', reset_matrix: false });
    await page.locator('[data-bottom-tab="state"]').click();
    assert.equal(await page.locator('#systemInitializationState').isVisible(), true);
    assert.equal(await page.locator('#stateGrid').isVisible(), false);
    await page.evaluate(() => { state.initializationPending = false; renderInitializationState(); });
    await page.screenshot({ path: resolve(fixture, 'initialization-overlay.png') });
    await page.evaluate(scene => {
      const newScene = { ...scene, session_id: 'new-session', recovery_preview: false };
      state.live = mergeLiveWithMatrixCache({ runtime: { session_id: 'new-session', system: { loaded: true } }, scene: newScene }, { resetSceneFreshness: true });
      renderInitializationState();
    }, scene);
    assert.equal(await page.locator('#matrixInitializationOverlay').isVisible(), false);
    assert.equal(await page.locator('#systemInitializationState').isVisible(), false);
    console.log('Initialization overlay, preserved plan, safe init action and restored state passed');
    await page.evaluate(() => {
      window.confirm = () => { throw Error('Restoration must not request confirmation'); };
      state.live.runtime.experiment_state = { available: true, restore_required: true,
        can_restore: true, frame_count: 672, next_frame: 200, droplet_count: 21,
        saved_at: Date.now() / 1000, error: 'Stage did not reach its saved position.' };
      renderInitializationState();
      renderPlanTimeline();
    });
    assert.equal(await page.locator('#restoreExperimentOverlay').isVisible(), true);
    assert.equal(await page.locator('#timelinePlay').isDisabled(), true);
    await page.locator('#restoreExperimentOverlay').click();
    const recoveryCall = await page.evaluate(() => window.__sentMessages.at(-1));
    assert.deepEqual(recoveryCall, { type: 'mcp_tool', tool: 'restore_latest_experiment', arguments: {} });
    await page.evaluate(scene => {
      state.restorationPending = false;
      const restored = { ...scene, session_id: 'restored', recovery_preview: false,
        plan: { ...scene.plan, frame_count: 1 } };
      state.live = mergeLiveWithMatrixCache({ runtime: { session_id: 'restored', system: { loaded: true },
        experiment_state: { available: true, restore_required: false, can_restore: false,
          next_frame: 0, frame_count: 1, droplet_count: 2, saved_at: Date.now() / 1000 } },
        scene: restored }, { resetSceneFreshness: true });
      renderInitializationState();
    }, scene);
    assert.equal(await page.locator('#matrixInitializationOverlay').isVisible(), false);
    assert.equal(await page.evaluate(() => state.live.scene.plan.frame_count), 1);
    assert.match(await page.locator('#experimentSaveState').innerText(), /Saved/);
    console.log('Recovery retry has no confirmation and authoritative one-frame state replaces an older preview');
  }
} finally {
  await browser.close();
  await new Promise(r => server.close(r));
}
