import assert from 'node:assert/strict';
import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';

const root = resolve(import.meta.dirname, '../frontend');
const server = http.createServer(async (req, res) => {
  try {
    const file = new URL(req.url, 'http://localhost').pathname.slice(1) || 'index.html';
    res.setHeader('Content-Type', file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html');
    res.end(await readFile(resolve(root, file)));
  } catch { res.writeHead(404).end(); }
});
await new Promise(done => server.listen(0, '127.0.0.1', done));
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(String(error)));
  await page.addInitScript(() => {
    window.sent = [];
    window.WebSocket = class {
      static OPEN = 1;
      constructor() { this.readyState = 1; queueMicrotask(() => this.onopen?.()); }
      send(raw) { window.sent.push(JSON.parse(raw)); }
      close() { this.readyState = 3; }
    };
  });
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  const result = await page.evaluate(() => {
    const timestamp = Date.now() / 1000;
    const position = { X: 800, Y: 900, Z: 10 };
    state.live = {
      runtime: { session_id: 'hardware-one', system: { loaded: true } },
      state: { captured_at: timestamp, stage_observed_at: timestamp,
        value: { xy_stage: { position }, temperature: { current: 37, target: 40 },
          microscope_settings: { current_channel: 'FAM', total_channels: ['Brightfield', 'FAM'], exposure_time: 5000000, gain: 12 } } },
      visualizers: { streamer: { source: 'microscope', electrode_overlay: false } },
      scene: { available: true, session_id: 'hardware-one', frame: { index: 21, count: 22 },
        plan: { frame_count: 22 }, matrix: { rows: 128, cols: 128 }, droplets: [{ id: 7 }] },
    };
    finishStageMotionFromPayload({ actual_position: position });
    state.stageMotion.eventPositionAt = (timestamp - 1) * 1000;
    state.stageMotion.lastPositionAt = Date.now() - 10000;
    const stale = { ...state.live, state: { captured_at: timestamp - 10, stage_observed_at: timestamp - 10,
      value: { xy_stage: { position: { X: 1, Y: 2 } } } } };
    state.live = mergeLiveWithMatrixCache(stale);
    syncStageMotionWithLive();
    const afterStale = currentStagePosition();
    const current = state.live;
    state.ws.onmessage({ data: JSON.stringify({ type: 'run_loaded', status: { run_id: 'new-run', goal: {} },
      events: [{ type: 'stage_position', position: { X: 99, Y: 99 }, t: timestamp - 100 }],
      historical_scene: { available: true, frame: { index: 0 } }, temperature_history: { samples: [] } }) });
    const afterSwitch = { position: currentStagePosition(), frame: state.live.scene.frame.index,
      temperature: currentLiveState().temperature.current };
    state.lastPhysicalCacheWriteAt = 0;
    persistMatrixScene(state.live.scene, state.live);
    updateStreamerOverlayControl(state.live);
    const overlay = document.querySelector('#streamerOverlayToggle').checked;
    const card = renderImagingCard(currentLiveState().microscope_settings, 'Microscope');
    document.body.append(card);
    [...card.querySelectorAll('.metric')].find(node => node.textContent.startsWith('Ch')).click();
    const select = card.querySelector('select');
    const channels = [...select.options].map(o => o.value);
    select.value = 'Brightfield';
    card.querySelector('.apply').click();
    const request = window.sent.findLast(m => m.tool === 'configure_microscope_imaging');
    const filtered = {};
    for (const actor of ['operator', 'agent', 'dashboard']) {
      state.conversationFilters[`origin_${actor}`] = false;
      filtered[actor] = passesConversationFilters({ type: 'mcp_tool_call', tool: 'x', provenance: { actor } });
      state.conversationFilters[`origin_${actor}`] = true;
    }
    return { afterStale, afterSwitch, overlay, channels, request, filtered,
      titles: ['operator', 'agent', 'dashboard'].map(actor => conversationTitle({ type: 'mcp_tool_call', tool: 'x', provenance: { actor } })) };
  });
  assert.equal(result.afterStale.X, 800);
  assert.deepEqual(result.afterSwitch, { position: { X: 800, Y: 900, Z: 10 }, frame: 21, temperature: 37 });
  assert.equal(result.overlay, false);
  assert.deepEqual(result.channels, ['Brightfield', 'FAM']);
  assert.equal(result.request.arguments.channel, 'Brightfield');
  assert.deepEqual(result.filtered, { operator: false, agent: false, dashboard: false });
  assert.ok(result.titles.every((value, i) => value.startsWith(['operator', 'agent', 'dashboard'][i])));
  await page.reload();
  const restored = await page.evaluate(() => ({ frame: state.live.scene.frame.index,
    temperature: currentLiveState().temperature.current, droplets: state.live.scene.droplets.length }));
  assert.deepEqual(restored, { frame: 21, temperature: 37, droplets: 1 });
  assert.deepEqual(errors, []);
  console.log('Live continuity, channel selection and provenance filters passed');
} finally {
  await browser.close();
  await new Promise(done => server.close(done));
}
