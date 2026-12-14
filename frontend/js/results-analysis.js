/* A run-scoped workspace. Every async response is checked against its generation. */
(() => {
  const $ = id => document.getElementById(id);
  let run = '', session = '', generation = 0, active = false, busy = false;
  let source = 'results', folder = '', after = 0, online = false, polling = false;
  let fileGeneration = 0, previewGeneration = 0, pending = null;
  let models = [], lastFiles = '', lastJobs = '', lastModelSignature = '';
  let dashboardModel = '', modelOverridden = false;
  let runningTask = null, pendingTasks = 0;
  let goal = {text: '', status: 'none', updated: null};
  const drafts = new Map();
  const partials = new Map();
  const json = async (url, body) => {
    const response = await fetch(url, body === undefined ? {cache: 'no-store'} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Request failed');
    return data;
  };
  const api = (path, query = {}, body) => json('/analysis/api' + path + '?' + new URLSearchParams({run_id: run, ...query}), body);
  const element = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  function error(message = '') { $('analysisError').textContent = message; $('analysisError').hidden = !message; }
  let availabilityChecking = false;
  async function checkAvailability() {
    if (availabilityChecking) return;
    availabilityChecking = true;
    try {
      await json('/analysis/api/status');
      $('researcherAvailability').hidden = true;
    } catch (exc) {
      const banner = $('researcherAvailability');
      banner.textContent = 'Results Analysis unavailable: ' + exc.message;
      banner.hidden = !active;
    } finally {
      availabilityChecking = false;
    }
  }
  function persist(name, value) { try { localStorage.setItem('analysis.' + name, value); } catch {} }
  function saved(name) { try { return localStorage.getItem('analysis.' + name); } catch { return null; } }
  function clearPreview() {
    previewGeneration++;
    $('analysisPreviewName').textContent = 'No file selected';
    $('analysisDownload').hidden = true;
    const empty = element('div', 'analysis-empty');
    empty.append(element('span', 'analysis-empty-mark', '◈'), element('h3', '', 'Results analysis'),
      element('p', '', 'Select a file to view its contents. Figures, tables and PDF reports from your research agent appear here.'));
    $('analysisPreview').replaceChildren(empty);
  }
  function conversationReset() {
    partials.clear();
    after = 0;
    lastJobs = '';
    $('analysisJobs').replaceChildren();
    $('analysisConversation').replaceChildren(element('p', 'analysis-chat-empty', 'Ask a scientific question about this experiment. The research agent can inspect your data, run Python and create reports in its Docker workspace.'));
    runningTask = null; pendingTasks = 0; goal = {text: '', status: 'none', updated: null}; renderGoal();
  }
  function setRun(id) {
    if (!id || id === run) return;
    if (run) drafts.set(run, $('analysisPrompt').value);
    run = id; generation++; session = ''; source = 'results'; folder = ''; lastFiles = ''; pending = null;
    $('analysisPrompt').value = drafts.get(run) || '';
    $('analysisRun').textContent = 'Experiment / ' + id;
    $('analysisSession').replaceChildren(new Option('New conversation', ''));
    $('analysisSource').value = source;
    error(); clearPreview(); conversationReset();
    if (active) { loadFiles(); poll(); }
  }
  function setActive(value) {
    active = value;
    if (value) { loadFiles(); poll(); checkAvailability(); }
    else $('researcherAvailability').hidden = true;
  }
  function preferredModel(defaultProfile) {
    const current = $('analysisModel').value;
    if (modelOverridden && models.some(p => p.id === current && p.configured)) return current;
    return models.find(p => p.id === dashboardModel && p.configured)?.id
      || models.find(p => p.configured)?.id
      || defaultProfile;
  }
  function setHarnessModel(id) {
    if (id === dashboardModel) return;
    dashboardModel = id || '';
    modelOverridden = false;
    const preferred = preferredModel('');
    if (preferred) $('analysisModel').value = preferred;
    controls();
  }
  function controls() {
    const configured = models.some(p => p.id === $('analysisModel').value && p.configured);
    const hasPrompt = Boolean($('analysisPrompt').value.trim());
    $('analysisSend').disabled = !online || busy || !run || !hasPrompt || !configured;
    $('analysisSend').firstChild.textContent = runningTask ? 'Steer ' : 'Send ';
    $('analysisQueue').hidden = !runningTask;
    $('analysisQueue').disabled = !online || busy || !run || !hasPrompt || !configured;
    $('analysisNewSession').disabled = !online || busy || !run || pendingTasks > 0;
    $('analysisSession').disabled = busy || pendingTasks > 0;
    $('analysisModel').disabled = busy || pendingTasks > 0;
    $('analysisPermission').disabled = busy || pendingTasks > 0;
    $('analysisSetGoal').disabled = !online || busy || !run || !hasPrompt;
    $('analysisToggleGoal').disabled = !online || busy || goal.status === 'none' || goal.status === 'completed';
    $('analysisCompleteGoal').disabled = !online || busy || goal.status === 'none' || goal.status === 'completed';
    $('analysisClearGoal').disabled = !online || busy || goal.status === 'none';
    $('analysisPermissionHint').textContent = $('analysisPermission').value === 'read'
      ? 'Can list and read files. Shell execution and writing are disabled.'
      : 'Can execute commands and change files throughout Docker and all analysis sessions. Experiment sources stay read-only.';
  }
  async function poll() {
    if (!active || !run || polling) return;
    polling = true;
    const gen = generation;
    try {
      const status = await api('/status');
      if (gen !== generation) return;
      online = true;
      $('analysisConnection').textContent = 'Researcher online';
      $('analysisConnection').classList.add('online');
      models = [...status.profiles].reverse();
      const signature = JSON.stringify([models, status.permissions]);
      if (signature !== lastModelSignature) {
        lastModelSignature = signature;
        const model = preferredModel(status.default_profile);
        $('analysisModel').replaceChildren(...models.map(p => {
          const harness = p.harness === 'claude' ? 'Claude Code' : p.harness === 'codex' ? 'Codex' : '';
          const option = new Option(p.label + (harness ? ' · ' + harness : '') + (p.configured ? '' : ' · unconfigured'), p.id);
          option.disabled = !p.configured;
          return option;
        }));
        if (models.some(p => p.id === model)) $('analysisModel').value = model;
        const permission = $('analysisPermission').value || saved('permission') || status.default_permission;
        $('analysisPermission').replaceChildren(...status.permissions.map(p => new Option(p === 'full' ? 'Full container' : 'Read files only', p)));
        if (status.permissions.includes(permission)) $('analysisPermission').value = permission;
      }
      const sessions = await api('/sessions');
      if (gen !== generation) return;
      if (!session && sessions.items.length) session = sessions.items.find(s => s.id === saved('session.' + run))?.id || sessions.items.at(-1).id;
      const options = sessions.items.map((s, i) => new Option(`${i + 1}. ${s.title}`, s.id));
      $('analysisSession').replaceChildren(...(options.length ? options : [new Option('New conversation', '')]));
      $('analysisSession').value = session;
      if (session) {
        const sid = session;
        const [events, tasks, currentGoal] = await Promise.all([api('/events', {session_id: sid, after}), api('/run-tasks'), api('/goal', {session_id: sid})]);
        if (gen !== generation || sid !== session) return;
        appendEvents(events.items);
        jobs(tasks.items.filter(t => t.session_id === sid));
        goal = currentGoal; renderGoal();
      }
      if ($('analysisError').dataset.offline === 'true') { error(); delete $('analysisError').dataset.offline; }
    } catch (exc) {
      if (gen !== generation) return;
      online = false;
      $('analysisConnection').textContent = 'Researcher offline';
      $('analysisConnection').classList.remove('online');
      error(exc.message); $('analysisError').dataset.offline = 'true';
    } finally {
      polling = false; controls();
      if (gen !== generation && active) poll();
    }
  }
  function appendEvents(events) {
    const list = $('analysisConversation');
    const bottom = list.scrollHeight - list.scrollTop - list.clientHeight < 90;
    if (events.length) list.querySelector('.analysis-chat-empty')?.remove();
    for (const event of events) {
      if (event.seq <= after) continue;
      after = event.seq;
      const data = event.data || {};
      if (event.kind === 'message_delta' || event.kind === 'thinking_delta') {
        const channel = event.kind === 'message_delta' ? 'message' : 'thinking';
        const key = event.task_id + ':' + channel;
        let partial = partials.get(key);
        if (!partial) {
          const item = element('article', 'analysis-message');
          const body = element('div', 'analysis-message-body', '');
          item.append(element('div', 'analysis-message-label', channel === 'message' ? 'Researcher · streaming' : 'Thinking · streaming'), body);
          list.append(item);
          partial = {item, body}; partials.set(key, partial);
        }
        partial.body.textContent += data.text || '';
        continue;
      }
      if (['message', 'thinking', 'completed', 'failed', 'cancelled', 'interrupted'].includes(event.kind)) {
        for (const channel of ['message', 'thinking']) {
          if (['message', 'thinking'].includes(event.kind) && event.kind !== channel) continue;
          const key = event.task_id + ':' + channel;
          partials.get(key)?.item.remove(); partials.delete(key);
        }
      }
      if (['usage', 'started', 'harness_event'].includes(event.kind)) continue;
      if (['thinking', 'tool_started', 'tool_finished', 'retry', 'harness_started', 'harness_diagnostic'].includes(event.kind)) {
        const detail = element('details', 'analysis-tool');
        const mark = event.kind === 'tool_started' ? '→' : data.ok === false ? '!' : '✓';
        const label = event.kind === 'thinking' ? 'Thinking summary' : event.kind === 'retry' ? 'Provider retry'
          : event.kind === 'harness_started' ? `${data.harness} · ${data.resumed ? 'Session resumed' : 'New native session'}`
          : event.kind === 'harness_diagnostic' ? `${data.harness} diagnostics` : `${mark} ${data.name}`;
        detail.append(element('summary', '', label), element('pre', '', data.text || JSON.stringify(data.arguments || data, null, 2)));
        list.append(detail);
      } else if (event.kind !== 'completed') {
        const item = element('article', 'analysis-message ' + event.kind);
        const label = event.kind === 'prompt' ? 'You · ' + (data.profile_id || '') : event.kind === 'message' ? 'Researcher'
          : event.kind === 'goal_updated' ? `Goal · ${data.status}` : event.kind === 'steer_requested' ? 'Steering requested' : event.kind;
        item.append(element('div', 'analysis-message-label', label), element('div', 'analysis-message-body', data.prompt || data.text || ''));
        list.append(item);
      }
    }
    if (bottom || events.some(e => e.kind === 'prompt')) list.scrollTop = list.scrollHeight;
  }
  function jobs(tasks) {
    const signature = JSON.stringify(tasks.map(t => [t.id, t.status]));
    if (signature === lastJobs) return;
    lastJobs = signature;
    const activeTasks = tasks.filter(t => ['running', 'queued'].includes(t.status));
    runningTask = activeTasks.find(t => t.status === 'running') || null;
    pendingTasks = activeTasks.length;
    const nodes = activeTasks.map(t => {
      const row = element('div', 'analysis-job');
      row.append(element('span', '', (t.status === 'running' ? '◉ Working' : '○ Queued') + ' · ' + t.id.slice(0, 8)));
      const button = element('button', '', 'Cancel');
      button.onclick = async () => {
        const gen = generation;
        button.disabled = true;
        try { await api('/cancel', {}, {run_id: run, task_id: t.id}); if (gen === generation) { button.textContent = 'Stopping…'; poll(); } }
        catch (exc) { if (gen === generation) { error(exc.message); button.disabled = false; } }
      };
      row.append(button); return row;
    });
    if (!nodes.length && tasks.length) nodes.push(element('div', 'analysis-job', 'Latest request · ' + tasks[0].status));
    $('analysisJobs').replaceChildren(...nodes);
    controls(); loadFiles();
  }
  function renderGoal() {
    const status = goal?.status || 'none';
    $('analysisGoal').dataset.status = status;
    $('analysisGoalStatus').textContent = status === 'none' ? 'No goal' : status[0].toUpperCase() + status.slice(1);
    $('analysisGoalText').textContent = goal?.text || 'Set a persistent goal for this analysis session';
    $('analysisToggleGoal').textContent = status === 'paused' ? 'Resume' : 'Pause';
  }
  async function updateGoal(action) {
    if (busy || !run) return;
    const rid = run;
    if (!session && !await newSession()) return;
    const body = {run_id: rid, session_id: session, action};
    if (action === 'set') body.text = $('analysisPrompt').value.trim();
    busy = true; controls(); error();
    try {
      goal = await api('/goal', {}, body);
      if (rid === run) renderGoal();
    } catch (exc) { if (rid === run) error(exc.message); }
    finally { busy = false; controls(); poll(); }
  }
  async function newSession() {
    const gen = generation;
    try {
      const result = await api('/sessions', {}, {run_id: run, title: 'Analysis ' + new Date().toLocaleString()});
      if (gen !== generation) return null;
      session = result.session_id; generation++;
      persist('session.' + run, session); conversationReset();
      return session;
    } catch (exc) { if (gen === generation) error(exc.message); return null; }
  }
  async function submit(mode = 'auto') {
    if (busy || !run || !$('analysisPrompt').value.trim()) return;
    const rid = run;
    busy = true; controls(); error();
    try {
      if (!session && !await newSession()) return;
      if (rid !== run) return;
      const steering = mode === 'steer' || (mode === 'auto' && runningTask);
      const body = {run_id: rid, session_id: session, prompt: $('analysisPrompt').value.trim(), profile_id: $('analysisModel').value, permission: $('analysisPermission').value, mode: steering ? 'steer' : 'queue'};
      // A timed-out retry uses the same ID/body. Editing any field creates a new request.
      const key = JSON.stringify(body);
      if (!pending || pending.key !== key) pending = {key, id: crypto.randomUUID().replaceAll('-', '')};
      await api(steering ? '/steer' : '/tasks', {}, {...body, task_id: pending.id});
      if (rid !== run) return;
      pending = null; $('analysisPrompt').value = ''; drafts.delete(rid);
    } catch (exc) { if (rid === run) error(exc.message); }
    finally { busy = false; controls(); poll(); }
  }
  async function loadFiles() {
    if (!run) return;
    const ticket = ++fileGeneration;
    const gen = generation;
    const params = new URLSearchParams({run_id: run, root: source, path: folder});
    $('analysisPath').textContent = '/' + folder;
    $('analysisSource').value = source;
    try {
      const data = await json('/analysis/files?' + params);
      if (ticket !== fileGeneration || gen !== generation) return;
      const signature = JSON.stringify([source, folder, data.items]);
      $('analysisSource').replaceChildren(...data.sources.map(s => new Option(s.label, s.id)));
      $('analysisSource').value = source;
      if (signature === lastFiles) return;
      lastFiles = signature;
      $('analysisFileCount').textContent = data.items.length;
      const nodes = data.items.map(file => {
        const button = element('button', 'analysis-file' + (file.directory ? ' directory' : ''));
        button.setAttribute('role', 'listitem');
        button.title = file.name;
        const ext = file.name.split('.').at(-1);
        button.append(element('span', 'analysis-file-icon', file.directory ? '▱' : ext.slice(0, 4)));
        const info = element('span', 'analysis-file-info');
        info.append(element('strong', '', file.label || file.name), element('small', '', file.description || (file.directory ? 'Folder' : bytes(file.bytes))));
        button.append(info);
        button.onclick = () => {
          if (file.directory) { folder = file.path; loadFiles(); }
          else { document.querySelectorAll('.analysis-file.selected').forEach(n => n.classList.remove('selected')); button.classList.add('selected'); preview(file); }
        };
        return button;
      });
      $('analysisFiles').replaceChildren(...(nodes.length ? nodes : [element('p', 'analysis-chat-empty', 'No files here yet.')]));
    } catch (exc) { if (ticket === fileGeneration && gen === generation) $('analysisFiles').replaceChildren(element('p', 'analysis-chat-empty', exc.message)); }
  }
  function bytes(n) { return n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`; }
  function tablePreview(text, delimiter, truncated) {
    const rows = []; let row = [], value = '', quoted = false;
    for (let i = 0; i < text.length && rows.length < 201; i++) {
      const ch = text[i];
      if (ch === '"') {
        if (quoted && text[i + 1] === '"') { value += '"'; i++; }
        else quoted = !quoted;
      } else if (ch === delimiter && !quoted) { row.push(value); value = ''; }
      else if (ch === '\n' && !quoted) { row.push(value.replace(/\r$/, '')); rows.push(row); row = []; value = ''; }
      else value += ch;
    }
    if (!truncated && (row.length || value)) rows.push([...row, value]);
    const wrap = element('div', 'analysis-table-wrap');
    const table = element('table', 'analysis-data-table');
    rows.forEach((cells, index) => {
      const tr = element('tr');
      cells.slice(0, 50).forEach(cell => tr.append(element(index === 0 ? 'th' : 'td', '', cell)));
      table.append(tr);
    });
    wrap.append(table);
    if (truncated || rows.length >= 201) wrap.append(element('p', 'analysis-source-note', 'Preview limited to 200 rows / 50 columns. Download the complete table.'));
    return wrap;
  }
  async function preview(file) {
    const ticket = ++previewGeneration;
    const params = new URLSearchParams({run_id: run, root: source, path: file.path});
    const url = '/analysis/content?' + params;
    $('analysisPreviewName').textContent = file.name;
    $('analysisDownload').href = url + '&download=1'; $('analysisDownload').hidden = false;
    const ext = file.name.split('.').at(-1).toLowerCase();
    let node;
    if (['png', 'jpg', 'jpeg', 'gif', 'svg', 'webp'].includes(ext)) {
      node = element('img'); node.src = url; node.alt = file.name;
    } else if (ext === 'pdf') {
      node = element('iframe'); node.src = url; node.title = file.name;
      // Served with CSP sandbox on a response that disallows active content.
    } else if (['txt', 'md', 'json', 'jsonl', 'csv', 'tsv', 'py', 'log', 'yaml', 'yml', 'toml', 'html', 'r', 'sh'].includes(ext)) {
      node = element('pre', '', 'Loading…');
      $('analysisPreview').replaceChildren(node);
      try {
        const response = await fetch(url, {headers: {Range: 'bytes=0-199999'}});
        if (!response.ok) throw new Error('Cannot preview file');
        const text = await response.text();
        if (ticket !== previewGeneration) return;
        if (ext === 'csv' || ext === 'tsv') $('analysisPreview').replaceChildren(tablePreview(text, ext === 'csv' ? ',' : '\t', file.bytes > 200000));
        else node.textContent = text + (file.bytes > 200000 ? '\n\n[Preview truncated — download the complete file]' : '');
      } catch (exc) { if (ticket === previewGeneration) node.textContent = exc.message; }
      return;
    } else node = element('div', 'analysis-empty', 'This file is available to download. Ask the researcher to create a figure or table for a preview.');
    $('analysisPreview').replaceChildren(node);
  }
  function notification(data) {
    if (data.run_id === run) { poll(); loadFiles(); }
    document.querySelector('.analysis-toast')?.remove();
    const toast = element('button', 'analysis-toast', `Analysis ${data.task.status} · ${data.run_id}\nOpen Results Analysis ↗`);
    toast.onclick = () => {
      if (typeof send === 'function' && data.run_id !== run) send({type: 'select_run', run_id: data.run_id});
      if (typeof setActiveTab === 'function') setActiveTab('results');
      toast.remove();
    };
    document.body.append(toast); setTimeout(() => toast.remove(), 18000);
  }
  $('analysisSource').onchange = () => { source = $('analysisSource').value; folder = ''; loadFiles(); };
  $('analysisParent').onclick = () => { folder = folder.split('/').slice(0, -1).join('/'); loadFiles(); };
  $('analysisOutputs').onclick = () => { source = 'results'; folder = ''; loadFiles(); };
  $('analysisAllRuns').onclick = () => { source = 'research'; folder = ''; loadFiles(); };
  $('analysisRefresh').onclick = () => { lastFiles = ''; loadFiles(); poll(); };
  $('analysisNewSession').onclick = async () => { await newSession(); poll(); };
  $('analysisSession').onchange = () => { session = $('analysisSession').value; generation++; persist('session.' + run, session); conversationReset(); poll(); };
  $('analysisModel').onchange = () => { modelOverridden = true; controls(); };
  $('analysisPermission').onchange = () => { persist('permission', $('analysisPermission').value); controls(); };
  $('analysisSetGoal').onclick = () => updateGoal('set');
  $('analysisToggleGoal').onclick = () => updateGoal(goal.status === 'paused' ? 'resume' : 'pause');
  $('analysisCompleteGoal').onclick = () => updateGoal('complete');
  $('analysisClearGoal').onclick = () => updateGoal('clear');
  $('analysisSend').onclick = () => submit('auto');
  $('analysisQueue').onclick = () => submit('queue');
  $('analysisPrompt').oninput = controls;
  $('analysisPrompt').onkeydown = e => { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); if (!$('analysisSend').disabled) submit('auto'); } };
  document.addEventListener('click', e => document.querySelectorAll('.menu-category[open]').forEach(d => { if (!d.contains(e.target) || e.target.closest('button')) d.open = false; }));
  document.addEventListener('keydown', e => { if (e.key === 'Escape') document.querySelectorAll('.menu-category[open]').forEach(d => d.open = false); });
  setInterval(() => { if (active && !document.hidden) poll(); }, 2000);
  setInterval(() => { if (active && !document.hidden) checkAvailability(); }, 10000);
  window.ResultsAnalysis = {setRun, setActive, setHarnessModel, setDashboardModel: setHarnessModel, notification};
  renderGoal(); controls();
})();
