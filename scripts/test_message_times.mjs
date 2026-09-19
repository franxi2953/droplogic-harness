import assert from 'node:assert/strict';
import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { tmpdir } from 'node:os';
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
  const page = await browser.newPage({ timezoneId: 'Europe/London', locale: 'en-GB' });
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  await page.addInitScript(() => {
    window.WebSocket = class {
      static OPEN = 1;
      constructor() { this.readyState = 1; queueMicrotask(() => this.onopen?.()); }
      send() {}
      close() { this.readyState = 3; }
    };
  });
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  const result = await page.evaluate(() => {
    const ts = '2026-09-18T02:30:45.000Z';
    const t = Date.parse(ts) / 1000;
    state.events = [
      { type: 'agent_prompt', ts, prompt: 'Capture the droplet.' },
      { type: 'agent_model_response', t, round: 0, input_tokens: 42000 },
      { type: 'agent_thinking', t, round: 0, text: 'Validate the camera' },
      { type: 'mcp_tool_call', t, tool: 'capture_droplet_images', arguments: {} },
      { type: 'mcp_tool_result', t, tool: 'capture_droplet_images', result: { ok: true }, model_output_chars: 200 },
      { type: 'agent_model_response', t, round: 1, input_tokens: 43000 },
      { type: 'agent_response', t, round: 1, text: 'Capture validated.' },
    ];
    for (const key of Object.keys(state.conversationFilters)) state.conversationFilters[key] = true;
    state.lastRenderedConversationKey = '';
    renderConversation();
    return {
      rows: [...document.querySelectorAll('#conversation li')].map(li => {
        const time = li.querySelector('time');
        const badge = li.querySelector('.context-badge, .tool-context-badge');
        return { text: time?.textContent, iso: time?.dateTime, title: time?.title,
          above: !badge || time.getBoundingClientRect().bottom <= badge.getBoundingClientRect().top,
          contained: !badge || badge.getBoundingClientRect().bottom <= li.getBoundingClientRect().bottom };
      }),
      invalid: conversationTimeForEvent({ ts: 'invalid', t: null }),
      epoch: conversationTimeForEvent({ t: 0 }).dateTime,
    };
  });
  assert.equal(result.rows.length, 5);
  for (const row of result.rows) {
    assert.equal(row.text, '03:30:45');
    assert.equal(row.iso, '2026-09-18T02:30:45.000Z');
    assert.ok(row.title.includes('UTC'));
    assert.ok(row.above);
    assert.ok(row.contained);
  }
  assert.equal(result.invalid, null);
  assert.equal(result.epoch, '1970-01-01T00:00:00.000Z');
  assert.deepEqual(errors, []);
  await page.screenshot({ path: resolve(tmpdir(), 'dashboard-message-times.png') });
  console.log('PASS: local timestamps, UTC tooltip, ctx alignment, invalid dates, no JS errors.');
} finally {
  await browser.close();
  await new Promise(done => server.close(done));
}
