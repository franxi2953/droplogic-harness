/* Read-only lineage viewer. ELK 0.12.0 is bundled locally, loaded on first open. */
(() => {
  const $ = (id) => document.getElementById(id);
  const NS = "http://www.w3.org/2000/svg";
  const ui = { revision: null, serial: 0, zoom: 1, selected: null, nodes: [], edges: [], layout: null };
  let enginePromise;
  let getScene;
  let onViewInMatrix;
  const text = (tag, className, value) => {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = value;
    return node;
  };
  const idValue = (value) => value !== null && value !== undefined && value !== "" && Number.isInteger(Number(value)) ? Number(value) : null;

  function catalogForScene(scene) {
    const current = Array.isArray(scene?.droplet_catalog) ? scene.droplet_catalog : [];
    const byId = new Map(current.map((node) => [idValue(node.id), { ...node }]));
    byId.delete(null);
    // Legacy restored states may retain only active objects. Saved plan events
    // still contain exact ancestry. Recover those IDs/edges without inventing names.
    const ensure = (value) => {
      const id = idValue(value);
      if (id === null) return null;
      if (!byId.has(id)) byId.set(id, { id, active: false, parent_ids: [], metadata_missing: true });
      return byId.get(id);
    };
    const link = (child, parents) => {
      const node = ensure(child);
      if (!node) return;
      const ids = parents.map(idValue).filter((id) => id !== null && id !== node.id);
      ids.forEach(ensure);
      node.parent_ids = [...new Set([...(node.parent_ids || []), ...ids])];
    };
    for (const action of scene?.plan?.actions || []) {
      const data = action.data || {};
      (action.droplet_ids || []).forEach(ensure);
      if (idValue(data.merged_droplet_id) !== null) link(data.merged_droplet_id, data.droplet_ids || []);
      const reservoir = data.reservoir_droplet_id ?? data.reservoir_id;
      if (idValue(reservoir) !== null) {
        const children = data.new_droplet_ids || [data.new_droplet_id];
        children.forEach((child) => link(child, [reservoir]));
      }
    }
    return [...byId.values()];
  }

  function normalize(catalog) {
    const byId = new Map();
    for (const item of catalog || []) {
      const id = idValue(item?.id);
      if (id === null) continue;
      const parents = [...new Set([...(Array.isArray(item.parent_ids) ? item.parent_ids : []), item.parent]
        .map(idValue).filter((value) => value !== null && value !== id))];
      byId.set(id, { ...item, id, parent_ids: parents, active: item.active !== false, missing: item.metadata_missing === true });
    }
    // Keep ancestry visible even if a historical source is absent from a legacy snapshot.
    for (const item of [...byId.values()]) {
      for (const parent of item.parent_ids) {
        if (!byId.has(parent)) byId.set(parent, { id: parent, parent_ids: [], active: false, missing: true });
      }
    }
    const nodes = [...byId.values()].sort((a, b) => a.id - b.id);
    const edges = nodes.flatMap((item) => item.parent_ids.map((parent) => ({
      id: `edge-${parent}-${item.id}`, source: parent, target: item.id,
    })));
    return { nodes, edges };
  }

  function engine() {
    if (!enginePromise) enginePromise = new Promise((resolve, reject) => {
      if (window.ELK) return resolve(new window.ELK());
      const script = document.createElement("script");
      script.src = "/vendor/elk.bundled.js?v=0.12.0";
      script.onload = () => resolve(new window.ELK());
      script.onerror = () => { script.remove(); enginePromise = null; reject(new Error("The graph layout could not load. Close and reopen to retry.")); };
      document.head.append(script);
    });
    return enginePromise;
  }

  function close() {
    const panel = $("matrixLineagePanel");
    panel.close();
    panel.hidden = true;
    $("matrixLineageToggle").setAttribute("aria-expanded", "false");
    $("matrixLineageToggle").focus();
  }

  async function open(dropletId) {
    ui.selected = idValue(dropletId);
    const panel = $("matrixLineagePanel");
    panel.hidden = false;
    if (!panel.open) panel.showModal();
    $("matrixLineageToggle").setAttribute("aria-expanded", "true");
    await render(getScene?.());
    if (ui.layout) fit();
    details(); highlight();
    if (ui.selected !== null) focusNode(ui.selected);
  }

  function init(sceneProvider, options = {}) {
    getScene = sceneProvider;
    onViewInMatrix = typeof options.onViewInMatrix === "function" ? options.onViewInMatrix : null;
    $("matrixLineageToggle").onclick = () => open();
    $("matrixLineageClose").onclick = close;
    const panel = $("matrixLineagePanel");
    panel.addEventListener("cancel", (event) => { event.preventDefault(); close(); });
    panel.addEventListener("click", (event) => {
      const rect = panel.getBoundingClientRect();
      if (event.target === panel && (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom)) close();
    });
    // Native dialog makes the dashboard inert. Also block document-level hardware shortcuts.
    document.addEventListener("keydown", (event) => {
      if (!panel.open) return;
      event.stopImmediatePropagation();
      if (event.key === "Escape") { event.preventDefault(); close(); }
    }, true);
    $("lineageZoomIn").onclick = () => setZoom(ui.zoom * 1.25);
    $("lineageZoomOut").onclick = () => setZoom(ui.zoom / 1.25);
    $("lineageFit").onclick = fit;
    $("lineageSearch").addEventListener("input", highlight);
    const viewport = $("matrixLineageList");
    let drag;
    viewport.addEventListener("pointerdown", (event) => {
      if (![0, 1].includes(event.button) || (event.button === 0 && !event.ctrlKey && !event.metaKey && event.target.closest(".lineage-node"))) return;
      event.preventDefault();
      drag = { x: event.clientX, y: event.clientY, left: viewport.scrollLeft, top: viewport.scrollTop };
      viewport.setPointerCapture(event.pointerId);
    });
    viewport.addEventListener("pointermove", (event) => {
      if (!drag) return;
      viewport.scrollLeft = drag.left - (event.clientX - drag.x);
      viewport.scrollTop = drag.top - (event.clientY - drag.y);
    });
    const endDrag = (event) => { if (viewport.hasPointerCapture(event.pointerId)) viewport.releasePointerCapture(event.pointerId); drag = null; };
    viewport.addEventListener("pointerup", endDrag);
    viewport.addEventListener("pointercancel", endDrag);
    viewport.addEventListener("wheel", (event) => {
      event.preventDefault();
      const rect = viewport.getBoundingClientRect();
      setZoom(ui.zoom * Math.exp(-event.deltaY * 0.002), event.clientX - rect.left, event.clientY - rect.top);
    }, { passive: false });
    new ResizeObserver(() => { if (panel.open && ui.layout) applyZoom(); }).observe(viewport);
  }

  async function render(scene) {
    if ($("matrixLineagePanel").hidden) return;
    const catalog = catalogForScene(scene);
    const revision = JSON.stringify(catalog);
    if (ui.revision === revision) return;
    ui.revision = revision;
    const serial = ++ui.serial;
    const { nodes, edges } = normalize(catalog);
    ui.nodes = nodes;
    ui.edges = edges;
    if (!nodes.some((node) => node.id === ui.selected)) ui.selected = null;
    const activeCount = nodes.filter((node) => node.active).length;
    const knownCount = nodes.length;
    $("lineageStats").replaceChildren(text("strong", "", String(knownCount)), text("span", "", "droplets"),
      text("span", "lineage-stat-active", `${activeCount} active`), text("span", "", `${knownCount - activeCount} inactive`));
    details();
    const list = $("matrixLineageList");
    if (!nodes.length) {
      ui.layout = null;
      list.removeAttribute("aria-busy");
      list.replaceChildren(text("div", "lineage-empty", "No droplets recorded yet. Their family will appear here as the experiment evolves."));
      return;
    }
    list.setAttribute("aria-busy", "true");
    if (!ui.layout) list.replaceChildren(text("div", "lineage-empty", "Arranging the droplet family…"));
    try {
      const elk = await engine();
      const layout = await elk.layout({
        id: "lineage",
        layoutOptions: {
          "elk.algorithm": "layered", "elk.direction": "DOWN", "elk.edgeRouting": "ORTHOGONAL",
          "elk.spacing.nodeNode": "36", "elk.layered.spacing.nodeNodeBetweenLayers": "86",
          "elk.spacing.componentComponent": "80", "elk.padding": "[top=34,left=34,bottom=34,right=34]",
          "elk.layered.nodePlacement.strategy": "BRANDES_KOEPF",
          "elk.layered.crossingMinimization.strategy": "LAYER_SWEEP",
          "elk.layered.considerModelOrder.strategy": "NODES_AND_EDGES",
          "elk.separateConnectedComponents": "false",
        },
        children: nodes.map((node) => ({
          id: String(node.id), width: 188, height: 92,
          layoutOptions: node.parent_ids.length ? {} : { "elk.layered.layering.layerConstraint": "FIRST" },
        })),
        edges: edges.map((edge) => ({ id: edge.id, sources: [String(edge.source)], targets: [String(edge.target)] })),
      });
      if (serial !== ui.serial) return;
      const initial = !ui.layout;
      const left = list.scrollLeft, top = list.scrollTop;
      ui.layout = layout;
      draw();
      if (initial) fit();
      else { applyZoom(); list.scrollTo(left, top); }
    } catch (error) {
      if (serial !== ui.serial) return;
      ui.revision = null;
      list.replaceChildren(text("div", "lineage-empty", error.message || "Could not arrange the droplet family."));
    } finally {
      if (serial === ui.serial) list.removeAttribute("aria-busy");
    }
  }

  function draw() {
    const graph = document.createElement("div");
    graph.className = "lineage-graph";
    graph.style.width = `${ui.layout.width}px`;
    graph.style.height = `${ui.layout.height}px`;
    const svg = document.createElementNS(NS, "svg");
    svg.classList.add("lineage-edges");
    svg.setAttribute("width", ui.layout.width);
    svg.setAttribute("height", ui.layout.height);
    svg.setAttribute("aria-hidden", "true");
    for (const edge of ui.layout.edges || []) {
      const path = document.createElementNS(NS, "path");
      path.dataset.edgeId = edge.id;
      path.setAttribute("d", (edge.sections || []).map((section) => {
        const points = [section.startPoint, ...(section.bendPoints || []), section.endPoint];
        return points.map((point, index) => `${index ? "L" : "M"}${point.x} ${point.y}`).join(" ");
      }).join(" "));
      svg.append(path);
    }
    graph.append(svg);
    const byId = new Map(ui.nodes.map((node) => [node.id, node]));
    for (const placed of ui.layout.children || []) {
      const node = byId.get(Number(placed.id));
      const card = document.createElement("button");
      card.type = "button";
      card.className = `lineage-node ${node.active ? "active" : "inactive"}${node.missing ? " missing" : ""}`;
      card.dataset.dropletId = node.id;
      card.style.left = `${placed.x}px`;
      card.style.top = `${placed.y}px`;
      card.setAttribute("aria-label", `Droplet ${node.id}, ${node.name || "unnamed"}, ${node.active ? "active" : "inactive"}`);
      const top = text("span", "lineage-node-top", "");
      top.append(text("span", "lineage-node-id", `#${node.id}`), text("span", "lineage-node-status", node.missing ? "Historical" : node.active ? "Active" : "Inactive"));
      card.append(top, text("strong", "lineage-node-name", node.name || (node.missing ? "Historical droplet" : "Unnamed droplet")),
        text("small", "lineage-node-origin", node.parent_ids.length > 1 ? `Merged from ${node.parent_ids.length} parents` : node.parent_ids.length ? `From #${node.parent_ids[0]}` : "Source droplet"));
      card.onclick = () => { ui.selected = ui.selected === node.id ? null : node.id; details(); highlight(); };
      card.onpointerenter = () => details(node.id);
      card.onpointerleave = () => details();
      card.onfocus = () => details(node.id);
      card.onblur = () => details();
      graph.append(card);
    }
    const spacer = text("div", "lineage-spacer", "");
    spacer.append(graph);
    $("matrixLineageList").replaceChildren(spacer);
    highlight();
  }

  function details(hoverId) {
    const panel = $("lineageDetail");
    const node = ui.nodes.find((item) => item.id === (hoverId ?? ui.selected));
    panel.replaceChildren();
    if (!node) {
      panel.append(text("span", "lineage-detail-icon", "◈"), text("h3", "", "Follow the family"),
        text("p", "", "Hover to inspect a droplet. Select it to highlight its ancestors and descendants."),
        text("p", "lineage-detail-note", "Each droplet appears once. A merged product connects to every parent, even when its sources are inactive."));
      return;
    }
    panel.append(text("span", "lineage-eyebrow", `DROPLET #${node.id}`), text("h3", "", node.name || "Unnamed droplet"),
      text("span", `lineage-detail-status ${node.active ? "active" : "inactive"}`, node.missing ? "Historical metadata unavailable" : node.active ? "Active" : "Inactive"),
        text("p", "lineage-description", node.description || (node.missing ? "Name and description are unavailable in this snapshot. Saved parent relationships are shown where available." : "No description recorded.")));
    const addRelations = (label, ids) => {
      panel.append(text("h4", "", label));
      if (!ids.length) { panel.append(text("p", "lineage-detail-note", label === "Parents" ? "Original source" : "No children recorded")); return; }
      const links = text("div", "lineage-relatives", "");
      for (const id of ids) {
        const relative = ui.nodes.find((item) => item.id === id);
        const button = text("button", "", `#${id}${relative?.name ? ` ${relative.name}` : ""}`);
        button.type = "button";
        button.onclick = () => { ui.selected = id; details(); highlight(); focusNode(id); };
        links.append(button);
      }
      panel.append(links);
    };
    const view = text("button", "lineage-view-matrix", "View in Matrix");
    view.type = "button";
    view.title = "Close history and focus this droplet in the Matrix Visualizer";
    view.onclick = () => {
      close();
      onViewInMatrix?.(node.id);
    };
    panel.append(view);
    addRelations("Parents", node.parent_ids);
    addRelations("Children", ui.edges.filter((edge) => edge.source === node.id).map((edge) => edge.target));
  }

  function family(id) {
    const related = new Set([id]);
    // Walk each direction independently: siblings/cousins are not falsely marked as descendants.
    for (const direction of ["up", "down"]) {
      const seen = new Set([id]);
      const queue = [id];
      while (queue.length) {
        const current = queue.shift();
        for (const edge of ui.edges) {
          const next = direction === "up" ? edge.target === current && edge.source : edge.source === current && edge.target;
          if (next === false || seen.has(next)) continue;
          seen.add(next); related.add(next); queue.push(next);
        }
      }
    }
    return related;
  }

  function highlight() {
    const query = $("lineageSearch").value.trim().toLowerCase().replace(/^#/, "");
    const related = ui.selected === null ? null : family(ui.selected);
    const matches = new Set(ui.nodes.filter((node) => String(node.id) === query || String(node.name || "").toLowerCase().includes(query)).map((node) => node.id));
    for (const card of $("matrixLineageList").querySelectorAll(".lineage-node")) {
      const id = Number(card.dataset.dropletId);
      card.classList.toggle("selected", id === ui.selected);
      card.classList.toggle("dimmed", Boolean(query ? !matches.has(id) : related && !related.has(id)));
      card.classList.toggle("search-match", Boolean(query && matches.has(id)));
      card.setAttribute("aria-pressed", String(id === ui.selected));
    }
    const byId = new Map(ui.edges.map((edge) => [edge.id, edge]));
    for (const path of $("matrixLineageList").querySelectorAll(".lineage-edges path")) {
      const edge = byId.get(path.dataset.edgeId);
      path.classList.toggle("highlighted", Boolean(related && related.has(edge.source) && related.has(edge.target)));
      path.classList.toggle("dimmed", Boolean(related && (!related.has(edge.source) || !related.has(edge.target))));
    }
  }

  function applyZoom() {
    if (!ui.layout) return;
    const viewport = $("matrixLineageList");
    const graph = viewport.querySelector(".lineage-graph");
    if (!graph) return;
    const width = ui.layout.width * ui.zoom;
    const height = ui.layout.height * ui.zoom;
    const spacer = graph.parentElement;
    spacer.style.width = `${Math.max(width, viewport.clientWidth)}px`;
    spacer.style.height = `${Math.max(height + 32, viewport.clientHeight)}px`;
    graph.style.transform = `translate(${Math.max(0, (viewport.clientWidth - width) / 2)}px, ${Math.max(16, (viewport.clientHeight - height) / 2)}px) scale(${ui.zoom})`;
    $("lineageZoomLabel").value = `${Math.round(ui.zoom * 100)}%`;
  }

  function setZoom(value, pointerX, pointerY) {
    if (!ui.layout) return;
    const viewport = $("matrixLineageList");
    const x = pointerX ?? viewport.clientWidth / 2;
    const y = pointerY ?? viewport.clientHeight / 2;
    const offset = () => [Math.max(0, (viewport.clientWidth - ui.layout.width * ui.zoom) / 2), Math.max(16, (viewport.clientHeight - ui.layout.height * ui.zoom) / 2)];
    const before = offset();
    const graphX = (viewport.scrollLeft + x - before[0]) / ui.zoom;
    const graphY = (viewport.scrollTop + y - before[1]) / ui.zoom;
    ui.zoom = Math.max(0.15, Math.min(4, value));
    applyZoom();
    const after = offset();
    viewport.scrollLeft = graphX * ui.zoom + after[0] - x;
    viewport.scrollTop = graphY * ui.zoom + after[1] - y;
  }

  function fit() {
    if (!ui.layout) return;
    const viewport = $("matrixLineageList");
    // Keep labels readable on a phone; wider families remain pannable.
    const minimum = window.matchMedia("(max-width: 760px)").matches ? 0.65 : 0.35;
    ui.zoom = Math.max(minimum, Math.min(1, (viewport.clientWidth - 32) / ui.layout.width, (viewport.clientHeight - 32) / ui.layout.height));
    applyZoom();
    viewport.scrollTo(0, 0);
  }

  function focusNode(id) {
    $("matrixLineageList").querySelector(`[data-droplet-id="${id}"]`)?.scrollIntoView({ block: "center", inline: "center", behavior: "smooth" });
  }

  window.DropletLineage = { init, open, render, normalize, catalogForScene };
})();
