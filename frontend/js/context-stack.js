/* The stack is a view of saved provider input, never a reconstructed prompt. */
(() => {
  const colors = {
    tool_schema: '#8c9aff', tool_call: '#55c8ff', tool_response: '#69dab1',
    harness_instructions: '#ca9aff', harness_guide: '#f5c779', harness_mode: '#f09dbb',
    configuration: '#adbbe3', objective: '#fa9a77', checkpoint: '#b49eff',
    reasoning: '#dcafe9', user_message: '#9ccefa', assistant_message: '#b1c7d9',
    current_state: '#70e4d4', image: '#edb1f2', history: '#9eabc4', memory: '#e5c985', artifact: '#8fcfc1',
  };
  const labels = { tools: 'TOOLS · Constant tools', system: 'SYSTEM · Fixed at run start', messages_heap: 'MESSAGES · Growing HEAP',
    long_term_memory: 'LONG-TERM MEMORY · Editable scratchpad',
    messages_suffix: 'MESSAGES · Temporary suffix' };
  const descriptions = { tools: 'Constant tools at the base · fixed at run start', system: 'Harness instructions · fixed at run start',
    messages_heap: 'Appended entries in submission order',
    long_term_memory: 'Editable tail · sent after HEAP and before CURRENT_STATE · 1,000 character limit',
    messages_suffix: 'Refreshed for this request · current state last' };
  const typeLabels = { harness_guide: 'Harness guide', harness_mode: 'Harness mode',
    harness_instructions: 'Harness instructions', configuration: 'Harness configuration', tool_schema: 'Tool schema' };
  const fmt = (n) => Math.round(Number(n) || 0).toLocaleString('en-US');
  const json = (v) => typeof v === 'string' ? v : JSON.stringify(v, null, 2);
  const canonical = (v) => {
    if (Array.isArray(v)) return v.map(canonical);
    if (v && typeof v === 'object') return Object.fromEntries(Object.keys(v).sort()
      .filter(k => !['cache_control', 'prompt_cache_breakpoint'].includes(k)).map(k => [k, canonical(v[k])]));
    return v;
  };
  function classify(value, role = '', tool = '') {
    if (role === 'tool') return ['search_tools', 'inspect_tool'].includes(tool) ? 'tool_schema' : 'tool_response';
    const type = value?.type;
    if (['function_call', 'tool_call', 'tool_use', 'tool_search_call'].includes(type)) return 'tool_call';
    if (['additional_tools', 'tool_search_output', 'tool_reference'].includes(type)) return 'tool_schema';
    if (['function_call_output', 'tool_result'].includes(type) || role === 'tool')
      return ['search_tools', 'inspect_tool'].includes(tool) ? 'tool_schema' : 'tool_response';
    if (['thinking', 'reasoning', 'redacted_thinking'].includes(type)) return 'reasoning';
    if (['image', 'input_image', 'image_url'].includes(type)) return 'image';
    const text = String(typeof value === 'string' ? value : value?.text || '').trim();
    if (text.startsWith('TOOL_SCHEMA:')) return 'tool_schema';
    if (text.startsWith('CURRENT_STATE')) return 'current_state';
    if (/^(CURRENT_OPERATING_GUIDES|HARNESS_GUIDE|# Turn-Scoped|# Harness guide)/.test(text)) return 'harness_guide';
    if (text.startsWith('### Harness guide')) return 'harness_guide';
    if (text.startsWith('### Harness mode')) return 'harness_mode';
    if (text.startsWith('### Harness configuration')) return 'configuration';
    if (/^(CONTEXT_CHECKPOINT|HEAP_CHECKPOINT)/.test(text)) return 'checkpoint';
    if (text.startsWith('HISTORICAL_TIMELINE')) return 'history';
    if (text.startsWith('LONG_TERM_MEMORY')) return 'memory';
    if (/^(ACTIVE_GOAL|INITIAL_OBJECTIVE)/.test(text)) return 'objective';
    if (/^###\s+(\S*\/)?(agent-guide|harness-guide)/.test(text)) return 'harness_guide';
    if (/^###\s+(\S*\/)?(cockpit-mode|harness-mode)/.test(text)) return 'harness_mode';
    if (/^###\s+\S*\.json\b/.test(text)) return 'configuration';
    return ['system', 'developer'].includes(role) ? 'harness_instructions'
      : role === 'assistant' ? 'assistant_message' : 'user_message';
  }
  function valueAt(payload, entry) {
    let value = payload;
    for (const key of entry.path) value = value?.[key];
    return entry.span ? value?.slice(...entry.span) : value;
  }
  function resourceLabel(value, category) {
    const text = String(typeof value === 'string' ? value : value?.text || '').trim();
    const match = text.match(/^(TOOL_SCHEMA|HARNESS_GUIDE):\s*([^\n]+)/);
    return match && ['tool_schema', 'harness_guide'].includes(category)
      ? `${typeLabels[category]} · ${match[2].trim()}` : null;
  }
  function repairResourceLabels(payload, manifest) {
    // Older recovery captures lost HEAP hints. Repair display metadata only;
    // retain the exact saved order, hashes, prefix and provider measurements.
    return { ...manifest, entries: (manifest.entries || []).map(entry => {
      if (entry.category === 'memory') return { ...entry, region: 'long_term_memory' };
      if (!['user_message', 'tool_schema', 'harness_guide'].includes(entry.category)) return entry;
      const value = valueAt(payload, entry), category = classify(value);
      const label = resourceLabel(value, category);
      return label ? { ...entry, category, label } : entry;
    }) };
  }
  function fallback(payload, previous = null) {
    const entries = [], calls = new Map();
    const add = (value, path, region, role = '', header = {}, span = null, forced = '') => {
      const tool = calls.get(value?.call_id || value?.tool_use_id || header.tool_call_id || '');
      const category = forced || classify(value, role, tool);
      if (category === 'current_state') region = 'messages_suffix';
      else if (category === 'memory') region = 'long_term_memory';
      const name = value?.name || value?.function?.name || (category === 'tool_response' ? tool : '');
      const label = typeLabels[category] || category.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase());
      entries.push({ index: entries.length, path, span, region, category, label: resourceLabel(value, category) || (name ? `${label} · ${name}` : label),
        tokens: category === 'image' ? 1600 : Math.ceil(JSON.stringify({ header, content: value }).length / 4),
        token_method: category === 'image' ? 'media_estimate' : 'chars_estimate',
        fingerprint: JSON.stringify(canonical({ role, header, content: value })) });
    };
    const text = (value, path, region, role = '', header = {}) => {
      const starts = [0, ...[...value.matchAll(/^###\s+(?:\S+\.(?:md|json)\b|Harness (?:guide|mode|configuration)\b)|^INITIAL_OBJECTIVE\b/gm)].map(m => m.index).filter(Boolean)];
      starts.forEach((start, i) => {
        const end = starts[i + 1] ?? value.length;
        add(value.slice(start, end), path, region, role, header, [start, end]);
      });
    };
    (payload.tools || []).forEach((value, i) => add(value, ['tools', i], 'tools', '', {}, null, 'tool_schema'));
    if (payload.instructions != null) text(String(payload.instructions), ['instructions'], 'system', 'developer');
    if (typeof payload.system === 'string') text(payload.system, ['system'], 'system', 'system');
    else (payload.system || []).forEach((block, i) => block.type === 'text'
      ? text(block.text || '', ['system', i, 'text'], 'system', 'system') : add(block, ['system', i], 'system', 'system'));
    const key = Array.isArray(payload.input) ? 'input' : 'messages';
    let initialSystem = true, suffix = false;
    (payload[key] || []).forEach((item, i) => {
      if (!item || typeof item !== 'object') return add(item, [key, i], 'messages_heap');
      if (['function_call', 'tool_search_call'].includes(item.type)) calls.set(item.call_id || item.id, item.name || 'search_tools');
      (Array.isArray(item.content) ? item.content : []).forEach(b => { if (b.type === 'tool_use') calls.set(b.id, b.name); });
      (item.tool_calls || []).forEach(c => calls.set(c.id, c.function?.name));
      const role = item.role || '', header = Object.fromEntries(Object.entries(item)
        .filter(([k]) => !['content', 'tool_calls', 'reasoning_content', 'reasoning', 'thinking'].includes(k)));
      const region = initialSystem && ['system', 'developer'].includes(role) ? 'system' : 'messages_heap';
      if (!['system', 'developer'].includes(role)) initialSystem = false;
      ['reasoning_content', 'reasoning', 'thinking'].forEach(field => {
        if (item[field]) add(item[field], [key, i, field], region, role, header, null, 'reasoning');
      });
      if (typeof item.content === 'string') {
        if (classify(item.content, role) === 'current_state') suffix = true;
        text(item.content, [key, i, 'content'], suffix ? 'messages_suffix' : region, role, header);
      } else if (Array.isArray(item.content)) item.content.forEach((block, j) => {
        if (classify(block, role) === 'current_state') suffix = true;
        if (region === 'system' && ['text', 'input_text'].includes(block.type))
          text(block.text || '', [key, i, 'content', j, 'text'], region, role, header);
        else add(block, [key, i, 'content', j], suffix ? 'messages_suffix' : region, role, header);
      });
      else add(item, [key, i], suffix ? 'messages_suffix' : region, role);
      (item.tool_calls || []).forEach((call, j) => add(call, [key, i, 'tool_calls', j], region, role, header, null, 'tool_call'));
    });
    const settings = JSON.stringify(canonical(Object.fromEntries(['model', 'reasoning', 'reasoning_effort', 'thinking', 'output_config', 'text',
      'parallel_tool_calls', 'tool_choice', 'chat_template_kwargs'].filter(k => k in payload).map(k => [k, payload[k]]))));
    let shared = 0;
    if (previous) {
      const old = fallback(previous);
      if (old.settings === settings) for (let i = 0; i < Math.min(entries.length, old.entries.length); i++) {
        if (entries[i].fingerprint !== old.entries[i].fingerprint) break;
        shared++;
      }
    }
    entries.forEach(e => { e.unchanged = Boolean(previous) && e.index < shared; });
    const total = entries.reduce((n, e) => n + e.tokens, 0);
    const prefix = entries.slice(0, shared).reduce((n, e) => n + e.tokens, 0);
    return { entries, settings, total_tokens_estimate: total, prefix: { available: Boolean(previous), entries: shared,
      tokens_estimate: prefix, fraction: total ? prefix / total : 0, first_changed_index: shared < entries.length ? shared : null },
      engine: 'legacy', token_method: 'chars_estimate' };
  }
  const el = (tag, cls, text = '') => {
    const node = document.createElement(tag); node.className = cls; node.textContent = text; return node;
  };
  function render(root, payload, manifest, sample = {}) {
    root.replaceChildren();
    const data = repairResourceLabels(payload, manifest || fallback(payload));
    const regionLabels = { ...labels }, regionDescriptions = { ...descriptions };
    if (data.engine !== 'heap') {
      regionLabels.tools = 'TOOLS'; regionLabels.system = 'SYSTEM';
      regionDescriptions.tools = 'Exact tool definitions from this saved request';
      regionDescriptions.system = 'Exact system content from this saved request';
    }
    const prefix = data.prefix || {}, total = data.total_tokens_estimate || 1;
    const cached = Number.isFinite(sample.cachedTokens) ? sample.cachedTokens : null;
    const stats = el('div', 'context-stack-stats');
    const stat = (label, value, desc) => {
      const node = el('div', 'context-stack-stat'); node.append(el('span', '', label), el('strong', '', value), el('small', '', desc)); stats.append(node);
    };
    stat('CONTEXT', `~${fmt(total)} tk`, 'Saved input · serialization estimate');
    stat('UNCHANGED PREFIX', prefix.available ? `~${fmt(prefix.tokens_estimate)} tk` : 'No previous capture',
      prefix.available ? `${Math.round((prefix.fraction || 0) * 100)}% matches the previous request` : 'First available request in this conversation');
    stat('CACHE READ', cached === null ? 'Not reported' : `${fmt(cached)} tk`, 'Measured by the provider');
    root.append(stats);
    const layout = el('div', 'context-stack-layout'), left = el('div', 'context-stack-left');
    const detail = el('aside', 'context-stack-detail'); detail.setAttribute('aria-label', 'Selected context content');
    const rail = el('div', 'context-stack-rail');
    rail.setAttribute('role', 'meter'); rail.setAttribute('aria-label', 'Unchanged prefix compared with previous request');
    rail.setAttribute('aria-valuemin', '0'); rail.setAttribute('aria-valuemax', '100');
    rail.setAttribute('aria-valuenow', String(Math.round((prefix.fraction || 0) * 100)));
    rail.title = 'Unchanged prefix · estimated token proportion, not measured cache reads';
    const fill = el('div', 'context-stack-rail-fill'); fill.style.height = `${Math.max(0, Math.min(100, (prefix.fraction || 0) * 100))}%`;
    const segments = el('div', 'context-stack-rail-segments');
    const railButtons = new Map();
    let offset = 0;
    (data.entries || []).forEach(entry => {
      const segment = el('button', `context-stack-rail-segment${entry.unchanged ? ' unchanged' : ''}`);
      segment.type = 'button'; segment.style.bottom = `${offset / total * 100}%`;
      segment.style.height = `${entry.tokens / total * 100}%`;
      segment.style.setProperty('--entry-color', colors[entry.category] || '#adbbe3');
      segment.title = `${entry.label} · ~${fmt(entry.tokens)} tk${entry.unchanged ? ' · unchanged' : ''}`;
      segment.setAttribute('aria-label', segment.title);
      offset += entry.tokens; segments.append(segment); railButtons.set(entry.index, segment);
    });
    const marker = el('span', 'context-stack-rail-marker', prefix.available ? `${Math.round((prefix.fraction || 0) * 100)}%` : '—');
    marker.style.bottom = fill.style.height; rail.append(segments, fill, marker);
    const tank = el('div', 'context-stack-tank');
    tank.append(el('div', 'context-stack-direction', 'LATEST INPUT ↑'));
    const groups = [];
    for (const entry of data.entries || []) {
      if (groups.at(-1)?.region !== entry.region) groups.push({ region: entry.region, entries: [] });
      groups.at(-1).entries.push(entry);
    }
    let selectedButton;
    function select(entry, button) {
      selectedButton?.classList.remove('selected'); selectedButton = button; button.classList.add('selected');
      detail.replaceChildren(el('span', 'context-detail-eyebrow', `${regionLabels[entry.region] || entry.region} / ${(typeLabels[entry.category] || entry.category.replaceAll('_', ' ')).toUpperCase()}`),
        el('h3', '', entry.label), el('div', 'context-detail-meta', `~${fmt(entry.tokens)} tk · ${entry.unchanged ? 'Unchanged prefix' : prefix.available ? 'After the first change' : 'No comparison'} · ${entry.path.join('.')}`));
      if (entry.index === prefix.first_changed_index && prefix.available)
        detail.append(el('div', 'context-first-change-note', 'The shared prefix ends immediately before this block.'));
      const value = valueAt(payload, entry);
      if (entry.category === 'image') {
        const url = value?.image_url?.url || value?.image_url || (value?.source?.data ? `data:${value.source.media_type};base64,${value.source.data}` : null);
        if (typeof url === 'string' && (url.startsWith('data:image/') || url.startsWith('https://'))) {
          const img = el('img', 'context-detail-image'); img.src = url; img.alt = 'Image submitted to the model'; detail.append(img);
        }
        detail.append(el('p', '', 'Native image block. Image bytes are available in Raw JSON.'));
      } else {
        const pre = el('pre', 'context-detail-content', json(value)); pre.tabIndex = 0; detail.append(pre);
        if (entry.category === 'tool_schema') {
          let body = value?.output ?? value?.content ?? value;
          if (Array.isArray(body)) body = body.filter(block => ['text', 'input_text'].includes(block.type)).map(block => block.text || '').join('');
          try { if (typeof body === 'string') body = JSON.parse(body); } catch {}
          for (const schema of body?.schemas || []) {
            const child = el('details', 'context-detail-schema');
            child.append(el('summary', '', `Tool schema · ${schema.name}`), el('pre', 'context-detail-content', json(schema)));
            detail.append(child);
          }
        }
      }
      if (entry.version) detail.append(el('small', 'context-detail-hash', `Resource version · ${entry.version}`));
      if (entry.score != null) detail.append(el('small', 'context-detail-hash', `Host reuse score · ${entry.score} · applied at compaction`));
      if (entry.hash) detail.append(el('small', 'context-detail-hash', `Content hash · ${entry.hash}`));
    }
    const buttons = [];
    groups.slice().reverse().forEach(group => {
      const section = el('details', `context-stack-region region-${group.region}`);
      section.open = ['messages_heap', 'long_term_memory', 'messages_suffix'].includes(group.region);
      const summary = el('summary', 'context-stack-region-heading');
      summary.append(el('strong', '', regionLabels[group.region] || group.region), el('span', '', `~${fmt(group.entries.reduce((n, e) => n + e.tokens, 0))} tk`));
      section.append(summary, el('p', 'context-stack-region-description', regionDescriptions[group.region] || 'In submitted order'));
      const list = el('div', 'context-stack-entries');
      group.entries.slice().reverse().forEach(entry => {
        const button = el('button', `context-stack-entry${entry.unchanged ? ' unchanged' : ''}${entry.index === prefix.first_changed_index && prefix.available ? ' first-change' : ''}`);
        button.type = 'button'; button.dataset.index = String(entry.index); button.dataset.category = entry.category;
        button.style.setProperty('--entry-color', colors[entry.category] || '#adbbe3');
        button.setAttribute('aria-label', `${entry.label}, ${fmt(entry.tokens)} estimated tokens, entry ${entry.index + 1}`);
        button.append(el('span', 'context-stack-entry-index', String(entry.index + 1).padStart(2, '0')),
          el('span', 'context-stack-entry-label', entry.label), el('span', 'context-stack-entry-size', `~${fmt(entry.tokens)}`));
        button.addEventListener('click', () => select(entry, button)); list.append(button); buttons.push([entry, button]);
        railButtons.get(entry.index)?.addEventListener('click', () => { section.open = true; select(entry, button); button.scrollIntoView({block: 'nearest'}); });
      });
      section.append(list); tank.append(section);
    });
    tank.append(el('div', 'context-stack-direction', 'BASE · READ FROM HERE ↑'));
    const legend = el('div', 'context-stack-legend');
    for (const category of new Set((data.entries || []).map(entry => entry.category))) {
      const item = el('span', '', typeLabels[category] || category.replaceAll('_', ' '));
      item.style.setProperty('--entry-color', colors[category] || '#adbbe3'); legend.append(item);
    }
    const note = el('p', 'context-stack-footnote', 'Colors identify content. The green rail shows the unchanged prefix by estimated tokens; CACHE READ is the provider measurement.');
    const vessel = el('div', 'context-stack-vessel'); vessel.append(rail, tank);
    left.append(vessel, legend, note); layout.append(left, detail); root.append(layout);
    const preferred = buttons.find(([entry]) => entry.index === prefix.first_changed_index) || buttons[0];
    if (preferred) select(...preferred);
    else detail.append(el('p', '', 'No context entries in this request.'));
    return data;
  }
  window.ContextStackViewer = { render, fallback, valueAt };
})();
