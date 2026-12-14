/* Local teaching examples. No network, storage, provider or hardware calls. */
(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const demo = document.body.dataset.demo;
  const reportHeight = () => {
    if (window.parent !== window) window.parent.postMessage({type:'dl-context-height', height:document.body.getBoundingClientRect().height}, location.origin);
  };
  new ResizeObserver(reportHeight).observe(document.body);
  window.addEventListener('message', event => {
    if (event.origin === location.origin && event.source === window.parent && event.data?.type === 'dl-context-measure') reportHeight();
  });
  if (demo === 'construction') {
    let round = 1;
    const viewer = document.querySelector('.viewer');
    const inspector = byId('context-inspector');
    const toggleInspector = byId('toggle-inspector');
    toggleInspector.hidden = false;
    byId('close-inspector').hidden = false;
    function setInspectorExpanded(expanded) {
      inspector.hidden = !expanded;
      viewer.classList.toggle('inspector-collapsed', !expanded);
      toggleInspector.setAttribute('aria-expanded', String(expanded));
      toggleInspector.textContent = expanded ? 'Hide explanations ‹' : 'Show explanations ›';
      if (!expanded) inspector.style.marginTop = '0px';
    }
    toggleInspector.addEventListener('click', () => setInspectorExpanded(inspector.hidden));
    byId('close-inspector').addEventListener('click', () => {
      setInspectorExpanded(false);
      toggleInspector.focus({preventScroll: true});
    });
    const sections = {
      constant: {
        title: 'Constant context', anchor: 'constant-context', label: '01 / Stable base',
        description: 'The base holds the initial tools, Harness instructions, permanent operating inputs and the active goal slot.',
        paragraphs: ['Tools and system instructions use separate API fields. The diagram groups them as the beginning of the request because they normally remain stable during work.', 'The active goal contains the full objective and completion criteria. A goal lifecycle change refreshes that slot. Ordinary user prompts enter the HEAP instead.'],
        example: 'TOOLS\nBase tools + search_tools + call_tool\n\nSYSTEM\nHarness instructions + main operating guides\nStable configuration + active goal',
        note: 'Detailed guides discovered during work enter the HEAP. DGX instead supplies the full catalog and detailed guides at run start.'
      },
      heap: {
        title: 'Growing HEAP', anchor: 'growing-heap', label: '02 / History in arrival order',
        description: 'Messages, model output, calls and results, detailed guides and discovered tool schemas share one chronological history.',
        paragraphs: ['Different entry types interleave as they arrive. They are not collected into separate schema, guide or message sections during ordinary rounds. The newest entries appear at the top of this stack.', 'Earlier entries stay in place when new evidence is added. Resource votes affect what survives compaction, not ordinary history order. Compaction can rebuild the older prefix into selected resources and a checkpoint, while preserving recent exchanges.'],
        example: 'Read upward ↑\n\nTool call → recorded result     newest\nAnother discovered schema\nDetailed operating guide\nUser correction\nTool call → recorded result\nDiscovered tool schema\nUser prompt                    oldest',
        note: 'This is an example sequence, not a fixed pattern. Model messages and imported operator evidence can appear between these entries too.'
      },
      memory: {
        title: 'Memory', anchor: 'memory', label: '03 / Current run scratchpad',
        description: 'The latest saved LONG_TERM_MEMORY block carries short durable facts between runs using the same runs directory.',
        paragraphs: ['Its content is limited to 1,000 estimated tokens and belongs only to this run. Confirmed calculations and operator preferences can belong here; live positions, temporary plans and transcripts belong in state or history.', 'The agent replaces the block using long_term_memory_edit(content, expected_revision). The revision prevents a stale write from replacing newer notes. Empty content clears it.'],
        example: 'LONG_TERM_MEMORY · revision 3\nUse artifact IDs when citing sample results.',
        note: 'Memory follows the HEAP in the request, so it appears above it here. It is different from pinned instructions and a run checkpoint. Newer user instructions and live state take precedence.'
      },
      state: {
        title: 'State', anchor: 'state', label: '04 / Fresh ending',
        description: 'The host obtains an independent read-only observation before each inference and rebuilds the final CURRENT_STATE block.',
        paragraphs: ['It contains selected hardware values, plan and execution information, droplets, and references to the pending objective and event waits.', 'The new snapshot replaces the old one. Failed observations remain unknown rather than falling back to old results or a synthetic empty inventory. Applied droplet footprints describe the digital twin, not camera-confirmed liquid positions.'],
        example: '',
        note: 'State is the last part of the request and appears at the top of the stack. The example fields illustrate selection and freshness, not the full runtime schema.'
      }
    };
    const entries = {
      tools: ['constant', 'Base tools + discovery', 'The model starts with a small callable catalog. Other schemas are discovered as needed and appended to the HEAP.', 'TOOLS\nload_system\nemergency_stop\nsearch_tools(query)\ncall_tool(name, arguments)\n…', 'DGX supplies the full available catalog at run start.'],
      instructions: ['constant', 'Instructions and main guides', 'Harness instructions, permanent pinned operating inputs and stable configuration establish how the agent should work.', 'SYSTEM\nHarness operating rules\nPermanent operating guidance\nCartridge configuration', 'Detailed guides selected during work enter the HEAP in normal mode.'],
      goal: ['constant', 'One active objective', 'The full objective and completion criteria occupy one system slot. Goal lifecycle changes can refresh it.', 'ACTIVE_GOAL\nPrepare the requested conditions, acquire\nthe measurements and submit the analysis.', 'Ordinary user prompts append to history. A goal change can alter the earlier prefix.'],
      prompt: ['heap', 'A user prompt enters history', 'User messages append when they arrive. In this example the request comes before schema discovery, not after a fixed group of resources.', 'USER\nInspect the saved measurement artifact\nbefore choosing the next operation.', 'Future prompts and corrections can appear between tools, guides and schemas too.'],
      'schema-a': ['heap', 'A discovered schema enters next', 'search_tools loads a versioned definition after the user prompt in this example. It stays at that position in the history.', 'TOOL_SCHEMA: read_artifact\narguments: { artifact_id: string }\nversion: content hash', 'Repeated discovery of an active version returns a reference instead of another full definition.'],
      'call-a': ['heap', 'A call and its recorded result', 'A tool exchange follows discovery here. It records an attempted action and its reported outcome, linked by the same call ID.', 'CALL demo-7\nread_artifact({ artifact_id: "sample-A" })\n\nRESULT demo-7\n{ ok: true, artifact: "sample-A" }', 'This exchange is followed by a user correction, showing how different types interleave.'],
      correction: ['heap', 'A correction arrives between exchanges', 'A newer operator instruction appends where it arrives. Earlier messages, definitions and results keep their positions.', 'USER\nInclude sample B in the inspection as well.', 'The next entries in this example are a detailed guide and another discovered schema.'],
      'guide-a': ['heap', 'A guide joins the same history', 'The selected detailed procedure enters after the correction in this example. Guides are not gathered into a separate block during ordinary rounds.', 'HARNESS_GUIDE\nagent-guide/06-planning-execution-rhythm.md\n[Complete operating procedure]', 'Loading a guide supplies instructions, not evidence that any operation happened.'],
      'schema-b': ['heap', 'Another schema, later in the stack', 'A second discovered definition appends above the guide. The earlier schema remains at its original position below the correction.', 'TOOL_SCHEMA: inspect_sample\narguments: { sample_id: string }\nversion: content hash', 'Votes influence later resource retention at compaction, not where this entry sits today.'],
      'call-b': ['heap', 'Another complete exchange', 'The model can now use the newly discovered tool. Its call and result append at the current end of the HEAP.', 'CALL demo-8\ninspect_sample({ sample_id: "sample-B" })\n\nRESULT demo-8\n{ ok: true, artifact: "inspection-B" }', 'A future message, guide, schema or tool exchange will append above this one.'],
      'next-prompt': ['heap', 'A new prompt in round 2', 'A new user request appends above the previously recorded tool result.', 'USER\nCheck the analysis requirements before continuing.', 'The earlier HEAP is unchanged; the next entry is another detailed guide.'],
      'next-guide': ['heap', 'A new guide in round 2', 'A newly selected guide appends after the new prompt, keeping both in arrival order.', 'HARNESS_GUIDE\n[Newly selected analysis requirements]', 'This is not inserted beside the older guide elsewhere in the stack.'],
      'next-call': ['heap', 'A new exchange in round 2', 'A complete call and result append after the newly loaded guide. Messages, guides and exchanges have interleaved again.', 'CALL demo-9\nread_artifact({ artifact_id: "requirements" })\n\nRESULT demo-9\n{ ok: true, artifact: "requirements" }', 'The current memory and fresh state still follow all of the HEAP in the request.'],
      memory: ['memory', 'Latest durable notes', 'The latest saved scratchpad is read again each round. An edit replaces this block instead of appending another memory snapshot.', 'LONG_TERM_MEMORY · revision 3\nUse artifact IDs when citing sample results.', 'An explicit edit uses the expected revision and does not rewrite the HEAP.'],
      state: ['state', 'Fresh state before inference', 'An independent read-only observation rebuilds this final block. Old tool outputs do not act as fallback state.', '', 'This example illustrates selection and freshness, not the complete runtime state schema.']
    };
    const stateExample = () => `CURRENT_STATE · round ${round}\ncurrent_time: refreshed before inference\nHARDWARE: selected live values\nTIMELINE: plan and applied cursor\nPENDING_OBJECTIVE: active goal reference`;
    function alignInspector(control, reveal) {
      const panel = document.querySelector('.inspector');
      panel.style.marginTop = '0px';
      requestAnimationFrame(() => {
        if (matchMedia('(min-width: 601px)').matches) {
          const vessel = document.querySelector('.vessel');
          const offset = control.getBoundingClientRect().top - vessel.getBoundingClientRect().top;
          const limit = Math.max(0, vessel.offsetHeight - panel.offsetHeight);
          panel.style.marginTop = `${Math.max(0, Math.min(offset, limit))}px`;
        }
        if (reveal) panel.scrollIntoView({block: 'nearest', behavior: 'instant'});
      });
    }
    function render(sectionKey, entryKey, reveal = false) {
      if (reveal) setInspectorExpanded(true);
      const section = sections[sectionKey];
      const entry = entryKey ? entries[entryKey] : null;
      document.querySelectorAll('[data-entry]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.entry === entryKey)));
      document.querySelectorAll('[data-region]').forEach(button => button.setAttribute('aria-pressed', String(!entryKey && button.dataset.region === sectionKey)));
      byId('detail-label').textContent = section.label;
      byId('detail-title').textContent = entry ? entry[1] : section.title;
      byId('detail-description').textContent = entry ? entry[2] : section.description;
      byId('detail-explanation').replaceChildren(...(entry ? [] : section.paragraphs).map(text => {
        const paragraph = document.createElement('p'); paragraph.textContent = text; return paragraph;
      }));
      byId('detail-example').textContent = sectionKey === 'state' ? stateExample() : entry ? entry[3] : section.example;
      if (sectionKey === 'heap' && !entry) {
        const region = document.querySelector('[data-region="heap"]').closest('.region');
        const labels = [...region.querySelectorAll('[data-entry]')]
          .filter(button => !button.closest('[hidden]'))
          .map(button => button.children[1].textContent);
        byId('detail-example').textContent = `Read upward ↑\nNewest entry at the top\n\n${labels.join('\n')}\n\nOldest entry at the bottom`;
      }
      byId('detail-note').textContent = entry ? entry[4] : section.note;
      byId('detail-section-link').href = `../model-context/context-construction/#${section.anchor}`;
      byId('detail-section-link').textContent = `Read the full ${section.title} section ↗`;
      byId('detail-compaction-link').hidden = sectionKey !== 'heap';
      const control = entryKey ? document.querySelector(`[data-entry="${entryKey}"]`) : document.querySelector(`[data-region="${sectionKey}"]`);
      alignInspector(control, reveal);
    }
    document.querySelectorAll('[data-region]').forEach(button => button.addEventListener('click', () => render(button.dataset.region, null, true)));
    document.querySelectorAll('[data-entry]').forEach(button => button.addEventListener('click', () => render(entries[button.dataset.entry][0], button.dataset.entry, true)));
    byId('next-round').addEventListener('click', () => {
      round = 2;
      byId('new-history').hidden = false;
      document.querySelector('[data-entry="state"] > span:nth-child(2)').textContent = 'CURRENT_STATE · round 2';
      byId('round-label').textContent = 'Round 2 · before inference';
      byId('next-round').disabled = true;
      byId('round-status').textContent = 'A user prompt, a detailed guide and a tool exchange were stacked above the earlier HEAP, in arrival order. Memory was read again and state was refreshed.';
      render('heap', null, true);
    });
    byId('reset-round').addEventListener('click', () => {
      round = 1;
      byId('new-history').hidden = true;
      document.querySelector('[data-entry="state"] > span:nth-child(2)').textContent = 'CURRENT_STATE · round 1';
      byId('round-label').textContent = 'Round 1 · before inference';
      byId('next-round').disabled = false;
      byId('round-status').textContent = 'The constant base stays below. Within the HEAP, new entries stack above older ones in arrival order.';
      render('constant', null, true);
    });
    // Start with the region nearest the top of the visible stack.
    render('state', null);
  }
})();
