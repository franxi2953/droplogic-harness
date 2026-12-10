/* Offline teaching examples only. No runtime code, storage, network or dispatch. */
(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const format = value => Number(value).toLocaleString('en-US');
  const links = [...document.querySelectorAll('[data-view]')];
  const sections = [...document.querySelectorAll('main > section')];
  function showView() {
    const wanted = location.hash.slice(1);
    const selected = sections.some(section => section.id === wanted) ? wanted : 'layers';
    sections.forEach(section => { section.hidden = section.id !== selected; });
    links.forEach(link => {
      if (link.dataset.view === selected) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
  }
  window.addEventListener('hashchange', showView);
  showView();

  const layers = {
    tools: ['01 / TOOLS', 'Small catalog, explicit discovery.', 'Normal HEAP starts with available base tools and search_tools/call_tool. Discovered definitions are appended to the HEAP.', 'DGX supplies the full catalog and fixed guides at run start.'],
    system: ['02 / SYSTEM', 'Stable operating inputs, one active goal.', 'Harness instructions and permanent pinned context are captured at run start. The active goal slot refreshes after goal lifecycle changes.', 'The initial goal contributes to the fixed SYSTEM budget. Shared memory has its own tail position.'],
    heap: ['03 / MESSAGES · HEAP', 'History grows within an epoch.', 'Retained schemas and guides precede a checkpoint when present, then native recent history. User corrections, model output and paired tool calls/results append in order.', 'At compaction, old causal evidence becomes a bounded checkpoint while the latest five causal groups remain intact.'],
    memory: ['04 / LONG-TERM MEMORY', 'Replaceable, durable, bounded.', 'The current scratchpad is re-read for every model round. Its content is limited to 1,000 characters, excluding its metadata envelope.', 'It follows HEAP and precedes CURRENT_STATE. Cache endpoints stay before this mutable tail.'],
    state: ['05 / CURRENT_STATE', 'Fresh observation has the last word.', 'The host obtains current state before inference. Observation freshness and objective references belong in this temporary suffix.', 'In HEAP mode, duplicated latest-tool-result and completed-step bodies are omitted; paired results remain in history.']
  };
  document.querySelectorAll('[data-layer]').forEach(button => {
    button.addEventListener('click', () => {
      document.querySelectorAll('[data-layer]').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
      const [label, title, body, note] = layers[button.dataset.layer];
      const nodes = [['p', label, 'eyebrow'], ['h3', title], ['p', body], ['p', note]].map(([tag, text, className]) => {
        const node = document.createElement(tag);
        node.textContent = text;
        if (className) node.className = className;
        return node;
      });
      byId('layer-detail').replaceChildren(...nodes);
    });
  });

  function curate() {
    const budget = Number(byId('resource-budget').value);
    byId('resource-budget-value').textContent = format(budget);
    const definitions = [
      { name: 'read_artifact', cost: 200, score: 1, required: true },
      { name: 'summarize_sample', cost: 400, score: 5 },
      { name: 'inspect_sample', cost: 300, score: byId('resource-used').checked ? 6 : 3 },
      { name: 'export_sample', cost: 500, score: 2 }
    ];
    let used = 200;
    definitions[0].disposition = 'Retain · required by recent call';
    const optional = definitions.slice(1).sort((a, b) => b.score - a.score || a.cost - b.cost || a.name.localeCompare(b.name));
    optional.forEach(resource => {
      const retain = used + resource.cost <= budget;
      resource.disposition = retain ? 'Retain · optional' : 'Leave out · rediscover if needed';
      if (retain) used += resource.cost;
    });
    byId('resource-rows').replaceChildren(...definitions.map(resource => {
      const row = document.createElement('tr');
      [resource.name, resource.cost, resource.score, resource.disposition].forEach((value, index) => {
        const cell = document.createElement(index === 0 ? 'th' : 'td');
        if (index === 0) cell.scope = 'row';
        cell.textContent = value;
        row.append(cell);
      });
      return row;
    }));
    byId('resource-result').textContent = `${format(used)} / ${format(budget)} synthetic units retained, including the required definition. Scores select optional resources; ordinary history order does not change. This demo omits prior-base hysteresis and version tie-breaks.`;
  }
  ['resource-budget', 'resource-used'].forEach(id => byId(id).addEventListener('input', curate));
  curate();

  function budget() {
    const capacity = Number(byId('capacity').value);
    const size = Number(byId('request-size').value);
    const reserve = Math.min(16000, Math.max(4000, Math.floor(capacity / 8)));
    const threshold = Math.min(100000, capacity - reserve);
    byId('size-value').textContent = format(size);
    byId('budget-result').textContent = `R = ${format(reserve)}. T = min(100,000, ${format(capacity)} − ${format(reserve)}) = ${format(threshold)} tokens. Request ${format(size)} ${size >= threshold ? 'reaches the trigger: compact before inference.' : 'is below the trigger.'} Estimates include the full request and live tail.`;
    return { size, threshold };
  }
  function resetCompaction() {
    byId('epoch-diagram').classList.remove('compacted');
    byId('epoch-diagram').setAttribute('aria-label', 'Synthetic HEAP epoch before compaction');
    byId('old-label').textContent = 'Old prefix';
    byId('old-description').textContent = 'Earlier user constraints, calls and confirmed results.';
    byId('compact-result').textContent = 'Epoch 0 · Preview only. The real compactor also validates the rebuilt full request.';
  }
  ['capacity', 'request-size'].forEach(id => byId(id).addEventListener('input', () => { budget(); resetCompaction(); }));
  byId('pending').addEventListener('change', resetCompaction);
  byId('reset-compact').addEventListener('click', resetCompaction);
  byId('compact').addEventListener('click', () => {
    const { size, threshold } = budget();
    resetCompaction();
    if (byId('pending').checked) {
      byId('compact-result').textContent = 'Blocked: pending tool calls cannot be compacted. Epoch 0 stays intact. No calls are replayed.';
      return;
    }
    if (size < threshold) {
      byId('compact-result').textContent = 'Below the trigger: this ordinary round does not need a new epoch.';
      return;
    }
    byId('epoch-diagram').classList.add('compacted');
    byId('epoch-diagram').setAttribute('aria-label', 'Synthetic epoch 1: selected resources and checkpoint, protected recent suffix, fresh tail');
    byId('old-label').textContent = 'Selected base + checkpoint';
    byId('old-description').textContent = 'Retained schemas → guides → validated historical checkpoint.';
    byId('compact-result').textContent = 'Epoch 1 preview · The protected suffix remains unchanged. This assumes a valid bounded summary and a fitting rebuilt request; no token saving is predicted. The real host stops if protected context still cannot fit.';
  });
  budget();

  let revision = 1;
  let savedMemory = byId('memory-text').value;
  // Count Unicode code points like Python len(), rather than UTF-16 units.
  const memoryLength = text => [...text].length;
  function countMemory() { byId('memory-count').textContent = format(memoryLength(byId('memory-text').value)); }
  function replaceMemory(clear) {
    if (byId('stale-memory').checked) {
      byId('memory-result').textContent = 'Rejected: expected revision is stale. The saved local block and revision are unchanged. Use the revision from the latest memory block.';
      return;
    }
    const text = clear ? '' : byId('memory-text').value;
    if (memoryLength(text) > 1000) {
      byId('memory-result').textContent = 'Rejected: content exceeds 1,000 characters. The saved local block is unchanged.';
      return;
    }
    if (text !== savedMemory) revision += 1;
    savedMemory = text;
    byId('memory-text').value = text;
    byId('memory-revision').textContent = revision;
    countMemory();
    byId('memory-result').textContent = `${clear ? 'Cleared' : 'Replaced'} the local block · ${format(memoryLength(text))} characters · demo revision ${revision}. HEAP history and live state are unchanged. Nothing is persisted beyond this page.`;
  }
  byId('memory-text').addEventListener('input', countMemory);
  byId('save-memory').addEventListener('click', () => replaceMemory(false));
  byId('clear-memory').addEventListener('click', () => replaceMemory(true));
  countMemory();

  function handoff() {
    if (byId('handoff-pending').checked) {
      byId('handoff-result').textContent = 'Transfer blocked: the source has an unresolved call. The authoritative run snapshot must be reconciled before switching; the adapter never executes recorded actions.';
      byId('wire-preview').textContent = 'No destination snapshot replaces the source.';
      return;
    }
    const transport = byId('transport').value;
    const args = { id: 'sample-A' };
    const result = { ok: true, artifact: 'sample-A' };
    let wire;
    if (transport === 'responses') {
      wire = [{ type: 'function_call', call_id: 'demo-7', name: 'read_artifact', arguments: JSON.stringify(args) }, { type: 'function_call_output', call_id: 'demo-7', output: JSON.stringify(result) }];
    } else if (transport === 'chat_completions') {
      wire = [{ role: 'assistant', content: '', tool_calls: [{ id: 'demo-7', type: 'function', function: { name: 'read_artifact', arguments: JSON.stringify(args) } }] }, { role: 'tool', tool_call_id: 'demo-7', content: JSON.stringify(result) }];
    } else {
      wire = [{ role: 'assistant', content: [{ type: 'tool_use', id: 'demo-7', name: 'read_artifact', input: args }] }, { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'demo-7', content: JSON.stringify(result), is_error: false }] }];
    }
    byId('wire-preview').textContent = JSON.stringify(wire, null, 2);
    byId('handoff-result').textContent = `${byId('transport').selectedOptions[0].textContent}: demo-7 links the same call to its recorded result. Checkpoint, epoch and resources carry over from the latest run snapshot. Native provider signatures stay in the handoff archive. This is a local format preview.`;
  }
  byId('transport').addEventListener('change', handoff);
  byId('handoff-pending').addEventListener('change', handoff);
  handoff();
})();
