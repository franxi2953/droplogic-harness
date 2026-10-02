import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

function element() {
  return {
    children: [],
    isConnected: true,
    replaceChildren() { this.children = []; },
    appendChild(child) { this.children.push(child); },
    setAttribute() {},
  };
}

const frames = [];
const context = {
  console,
  performance: { now: () => 1000 },
  requestAnimationFrame: (callback) => frames.push(callback),
  document: {
    addEventListener() {},
    getElementById() { return null; },
    createElement: (tag) => tag === "canvas"
      ? { width: 0, height: 0, getContext: () => ({ setTransform() {} }) }
      : element(),
    createTextNode: (text) => ({ textContent: text }),
  },
  window: {
    addEventListener() {},
    clearInterval() {},
    setTimeout: (callback) => frames.push(callback),
  },
  setTimeout: (callback) => frames.push(callback),
  clearTimeout() {},
};
vm.createContext(context);
vm.runInContext(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../frontend/app.js"), "utf8"), context);
vm.runInContext("refreshStageCardReadback = () => {}", context);
context.WebSocket = { OPEN: 1 };
context.stageCommands = [];
context.controlCommands = [];
vm.runInContext(`
  state.stageWs = { readyState: WebSocket.OPEN, send: (raw) => stageCommands.push(JSON.parse(raw)) };
  state.ws = { readyState: WebSocket.OPEN, send: (raw) => controlCommands.push(JSON.parse(raw)) };
  state.stageWsCanMove = true;
  sendStageMotionTool({ type: "mcp_tool", tool: "move_stage", arguments: { position: { X: 10 } } });
  state.stageWsCanMove = false;
  sendStageMotionTool({ type: "mcp_tool", tool: "move_stage", arguments: { position: { X: 20 } } });
`, context);
assert.equal(context.stageCommands.length, 1);
assert.equal(context.controlCommands.length, 1);
assert.equal(context.stageCommands[0].arguments.position.X, 10);
assert.equal(context.controlCommands[0].arguments.position.X, 20);
vm.runInContext(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../frontend/js/state-panel.js"), "utf8"), context);
context.stageEditOrder = [];
vm.runInContext(`
  state.stageWsCanMove = true;
  state.stageWs.send = (raw) => { stageEditOrder.push("send"); stageCommands.push(JSON.parse(raw)); };
  currentStagePosition = () => ({ X: 1, Y: 2, Z: 3 });
  beginStageMotionFromCommand = () => { stageEditOrder.push("begin"); };
  commitStageMetric({ kind: "stage", axis: "X", label: "X" }, "12");
`, context);
assert.deepEqual(context.stageEditOrder, ["send", "begin"]);
assert.deepEqual(JSON.parse(JSON.stringify(context.stageCommands.at(-1).arguments.position)),
  { X: 12, Y: 2, Z: 3 });
vm.runInContext(`
  state.live = { runtime: { session_id: "stage-test" } };
  state.stageReadback = { session_id: "stage-test", observed_at: Date.now() / 1000,
    position: { X: 1, Y: 2, Z: 3 } };
`, context);
const pendingStage = { expected: { kind: "stage", axis: "X", value: 12 } };
const commandedStage = { state: { value: { xy_stage: { position: { X: 12, Y: 2, Z: 3 } } } } };
context.pendingStage = pendingStage;
context.commandedStage = commandedStage;
assert.equal(vm.runInContext("pendingMetricEditMatchesLive(pendingStage, commandedStage)", context), false);
vm.runInContext("state.stageReadback.position.X = 12", context);
assert.equal(vm.runInContext("pendingMetricEditMatchesLive(pendingStage, commandedStage)", context), true);
vm.runInContext(`
  pendingMetricEdit = { ...pendingStage, startedAt: Date.now() };
  refreshStageCardReadback();
`, context);
assert.equal(vm.runInContext("pendingMetricEdit", context), null);

context.testNode = element();
vm.runInContext(`
  state.conversationAtLatest = false;
  renderConversation = () => { throw new Error("conversation rebuilt during typewriter tick"); };
  state.typewriter.set("message", { target: "abcdef", count: 0, node: testNode });
  advanceTypewriter();
`, context);
assert.equal(context.testNode.children[0].textContent, "abcd");
assert.equal(context.testNode.children[1].className, "typewriter-cursor");

vm.runInContext("advanceTypewriter()", context);
assert.equal(context.testNode.children[0].textContent, "abcdef");
assert.equal(context.testNode.children.length, 1);
assert.equal(vm.runInContext("state.typewriter.size", context), 0);

context.testScene = { available: true, revision: "current-scene" };
vm.runInContext(`
  state.live = { scene: testScene, runtime: { session_id: "session-1" } };
  handleRealtimeMessage({ type: "live_state", live: { state: { temperature: 27 } } });
`, context);
assert.equal(vm.runInContext("state.live.scene === testScene", context), true);
assert.equal(vm.runInContext("state.live.state.temperature", context), 27);
assert.equal(vm.runInContext("state.liveRenderNeedsMatrix", context), false);
assert.equal(frames.length, 1);

const renderScene = {
  available: true,
  session_id: "session-1",
  dashboard_live_sequence: 4,
  frame: {
    source: "state",
    index: 2,
    count: 8,
    summary: { active_mask_sha256: "mask-1", matrix_values_sha256: "values-1", active_count: 1 },
  },
  droplets: [{ id: 1, position: [3, 4], shape_size: 1 }],
};
const sameRenderScene = JSON.parse(JSON.stringify(renderScene));
const movedRenderScene = JSON.parse(JSON.stringify(renderScene));
movedRenderScene.droplets[0].position = [3, 5];
context.testRenderScene = renderScene;
context.testSameRenderScene = sameRenderScene;
context.testMovedRenderScene = movedRenderScene;
assert.equal(vm.runInContext("matrixSceneRenderIdentity(testRenderScene) === matrixSceneRenderIdentity(testSameRenderScene)", context), true);
context.testNewSequenceScene = JSON.parse(JSON.stringify(renderScene));
context.testNewSequenceScene.dashboard_live_sequence = 5;
assert.equal(vm.runInContext("matrixSceneRenderIdentity(testRenderScene) === matrixSceneRenderIdentity(testNewSequenceScene)", context), true);
assert.equal(vm.runInContext("matrixSceneRenderIdentity(testRenderScene) === matrixSceneRenderIdentity(testMovedRenderScene)", context), false);
context.testProgressOnlyScene = JSON.parse(JSON.stringify(renderScene));
context.testProgressOnlyScene.executor = { current_frame: 7, frames_executed: 7, is_executing: true };
context.testProgressOnlyScene.timeline = { control: { paused: true, paused_at: 123 } };
assert.equal(vm.runInContext("matrixSceneRenderIdentity(testRenderScene) === matrixSceneRenderIdentity(testProgressOnlyScene)", context), true);
context.testChangedFrameScene = JSON.parse(JSON.stringify(context.testProgressOnlyScene));
context.testChangedFrameScene.frame.index = 3;
assert.equal(vm.runInContext("matrixSceneRenderIdentity(testRenderScene) === matrixSceneRenderIdentity(testChangedFrameScene)", context), false);
context.idleWrites = [];
context.savedScenes = [];
vm.runInContext(`
  matrixSceneMatchesRuntimeSession = () => true;
  window.requestIdleCallback = (callback) => idleWrites.push(callback);
  window.localStorage = { setItem: (_key, value) => savedScenes.push(JSON.parse(value)) };
  state.lastPhysicalCacheWriteAt = 0;
  persistMatrixScene(testRenderScene, { updated_at: "first" });
  persistMatrixScene(testMovedRenderScene, { updated_at: "latest" });
`, context);
assert.equal(context.idleWrites.length, 1);
assert.equal(context.savedScenes.length, 0);
context.idleWrites.shift()();
assert.equal(context.savedScenes.length, 1);
assert.equal(context.savedScenes[0].updated_at, "latest");
let pathReads = 0;
const repeatedScene = JSON.parse(JSON.stringify(renderScene));
Object.defineProperty(repeatedScene.droplets[0], "path", {
  get() { pathReads += 1; return [[3, 4], [3, 5]]; },
});
context.testRepeatedScene = repeatedScene;
vm.runInContext("matrixSceneRenderIdentity(testRepeatedScene); matrixSceneRenderIdentity(testRepeatedScene)", context);
assert.equal(pathReads, 1);
context.testChangedDropletPathScene = JSON.parse(JSON.stringify(renderScene));
context.testChangedDropletPathScene.droplets[0].path = [[3, 4], [3, 5]];
assert.equal(vm.runInContext("matrixSceneRenderIdentity(testRenderScene) === matrixSceneRenderIdentity(testChangedDropletPathScene)", context), false);
context.testPathScene = { available: true, revision: "same", plan: { revision: "same", actions: [] } };
context.testChangedPathScene = JSON.parse(JSON.stringify(context.testPathScene));
context.testChangedPathScene.plan.actions = [{ id: "move", paths: [{ path: [[0, 0], [1, 1]] }] }];
assert.equal(vm.runInContext("matrixSceneRenderIdentity(testPathScene) === matrixSceneRenderIdentity(testChangedPathScene)", context), false);
context.testBentPathScene = JSON.parse(JSON.stringify(context.testChangedPathScene));
context.testChangedPathScene.plan.actions[0].paths[0].path = [[0, 0], [0, 1], [1, 1]];
context.testBentPathScene.plan.actions[0].paths[0].path = [[0, 0], [1, 0], [1, 1]];
assert.equal(vm.runInContext("matrixSceneRenderIdentity(testChangedPathScene) === matrixSceneRenderIdentity(testBentPathScene)", context), false);
context.testPublishedPathScene = JSON.parse(JSON.stringify(context.testChangedPathScene));
context.testPublishedPathScene.plan.path_revision = "path-a";
Object.defineProperty(context.testPublishedPathScene.plan.actions[0].paths[0], "path", {
  get() { throw new Error("published path revision must avoid geometry scan"); },
});
assert.equal(vm.runInContext("matrixPathRevision(testPublishedPathScene)", context), "::path-a");
context.testNewPublishedPathScene = JSON.parse(JSON.stringify(context.testBentPathScene));
context.testNewPublishedPathScene.plan.path_revision = "path-b";
assert.notEqual(vm.runInContext("matrixPathRevision(testPublishedPathScene)", context),
  vm.runInContext("matrixPathRevision(testNewPublishedPathScene)", context));
context.testMeshGeom = { originX: 0, originY: 0, cell: 2 };
context.testMeshCanvas = { width: 200, height: 200 };
assert.equal(vm.runInContext(`matrixMeshRenderIdentity(testRenderScene, testRenderScene.frame.summary, testMeshGeom, testMeshCanvas)
  === matrixMeshRenderIdentity(testMovedRenderScene, testMovedRenderScene.frame.summary, testMeshGeom, testMeshCanvas)`, context), true);
context.testChangedMatrixScene = JSON.parse(JSON.stringify(renderScene));
context.testChangedMatrixScene.frame.summary.matrix_values_sha256 = "values-2";
assert.equal(vm.runInContext(`matrixMeshRenderIdentity(testRenderScene, testRenderScene.frame.summary, testMeshGeom, testMeshCanvas)
  === matrixMeshRenderIdentity(testChangedMatrixScene, testChangedMatrixScene.frame.summary, testMeshGeom, testMeshCanvas)`, context), false);
context.testRangeScene = JSON.parse(JSON.stringify(renderScene));
delete context.testRangeScene.frame.summary.matrix_values_sha256;
context.testRangeScene.frame.summary.values = { "40": { rows: { "2": [[1, 2]] } } };
context.testChangedRangeScene = JSON.parse(JSON.stringify(context.testRangeScene));
context.testChangedRangeScene.frame.summary.values = { "80": { rows: { "2": [[1, 2]] } } };
assert.equal(vm.runInContext(`matrixMeshRenderIdentity(testRangeScene, testRangeScene.frame.summary, testMeshGeom, testMeshCanvas)
  === matrixMeshRenderIdentity(testChangedRangeScene, testChangedRangeScene.frame.summary, testMeshGeom, testMeshCanvas)`, context), false);
assert.equal(vm.runInContext("matrixSceneRenderIdentity(testRangeScene) === matrixSceneRenderIdentity(testChangedRangeScene)", context), false);

context.testActions = [{ id: "move", paths: [{ droplet_id: 1, path: [[0, 0], [1, 1]] }] }];
context.testGeom = { width: 100, height: 100, originX: 0, originY: 0, cell: 1 };
context.testCtx = { canvas: { width: 100, height: 100 }, save() {}, restore() {}, drawImage() {} };
context.strokeCount = 0;
vm.runInContext(`
  matrixPathActions = () => testActions;
  visibleMatrixPathActions = () => testActions;
  matrixPathRevision = () => "revision-1";
  drawMatrixPathStroke = () => { strokeCount += 1; };
  drawMatrixPaths(testCtx, testGeom, {}, []);
  drawMatrixPaths(testCtx, testGeom, {}, []);
`, context);
assert.equal(context.strokeCount, 1);
vm.runInContext(`
  state.matrixPaths.hoveredActionId = "move";
  drawMatrixPaths(testCtx, testGeom, {}, []);
`, context);
assert.equal(context.strokeCount, 2);

vm.runInContext(`
  state.live = { runtime: { session_id: "test-session" }, state: { value: { xy_stage: { position: {} } } } };
  handleRealtimeMessage({ type: 'stage_readback', readback: {
    session_id: 'test-session', observed_at: Date.now() / 1000,
    position: { X: 10, Y: 20, Z: 30 },
  }});
  beginStageMotionFromCommand({ position: { X: 90, Y: 100, Z: 110 }, source: "matrix" });
`, context);
assert.equal(vm.runInContext("state.stageMotion.active", context), false);
assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext("rawLiveStagePosition()", context))), { X: 10, Y: 20, Z: 30 });
assert.equal(vm.runInContext("state.stageMotion.active", context), false);
vm.runInContext("handleStageMotionMessage({ phase: 'queued', target_position: { X: 90, Y: 100, Z: 110 } })", context);
assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext("rawLiveStagePosition()", context))), { X: 10, Y: 20, Z: 30 });
vm.runInContext(`
  renderMatrixPanel = () => {};
  renderStateGrid = () => {};
  state.live = { state: { value: { xy_stage: { position: { X: 90, Y: 100, Z: 110 } } } } };
  syncStageMotionWithLive();
`, context);
assert.equal(vm.runInContext("rawLiveStagePosition()", context), null);

vm.runInContext(`
  state.live.state.stage_observed_at = 20;
  handleRealtimeMessage({ type: "live_state", live: {
    state: { value: { xy_stage: { position: { X: 10, Y: 20, Z: 30 } }, temperature: 38 },
      stage_observed_at: 19 }
  } });
`, context);
assert.equal(vm.runInContext("rawLiveStagePosition()", context), null);
assert.equal(vm.runInContext("state.live.state.value.temperature", context), 38);

vm.runInContext(`
  state.live.runtime = { session_id: "test-session" };
  handleRealtimeMessage({ type: "stage_readback", readback: {
    session_id: "old-session", observed_at: Date.now() / 1000,
    position: { X: 900, Y: 900, Z: 900 },
  }});
`, context);
assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext("rawLiveStagePosition()", context))),
  { X: 10, Y: 20, Z: 30 });
vm.runInContext(`
  state.stageReadback.observed_at -= 0.01;
  handleRealtimeMessage({ type: "stage_readback", readback: {
    session_id: "test-session", observed_at: Date.now() / 1000,
    position: { X: 11, Y: 21, Z: 31 },
  }});
`, context);
assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext("rawLiveStagePosition()", context))),
  { X: 11, Y: 21, Z: 31 });
context.stageCardRefreshes = 0;
vm.runInContext(`
  const originalStageCardRefresh = refreshStageCardReadback;
  const originalStatePanelVisible = isStatePanelVisible;
  refreshStageCardReadback = () => { stageCardRefreshes += 1; };
  isStatePanelVisible = () => true;
  state.stageReadback.observed_at -= 0.01;
  handleRealtimeMessage({ type: "stage_readback", readback: {
    session_id: "test-session", observed_at: Date.now() / 1000,
    position: { X: 11, Y: 21, Z: 31 },
  }});
  refreshStageCardReadback = originalStageCardRefresh;
  isStatePanelVisible = originalStatePanelVisible;
`, context);
assert.equal(context.stageCardRefreshes, 1);
vm.runInContext(`
  state.stageReadback.observed_at -= 0.01;
  handleRealtimeMessage({ type: "stage_readback", readback: {
    session_id: "test-session", read_started_at: Date.now() / 1000 - 1.2,
    observed_at: Date.now() / 1000,
    position: { X: 999, Y: 999, Z: 999 },
  }});
`, context);
assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext("rawLiveStagePosition()", context))),
  { X: 11, Y: 21, Z: 31 });
vm.runInContext(`
  state.live.state.stage_observed_at = Date.now() / 1000 + 10;
  state.stageReadback.observed_at -= 0.01;
  handleRealtimeMessage({ type: "stage_readback", readback: {
    session_id: "test-session", observed_at: Date.now() / 1000,
    position: { X: 12, Y: 22, Z: 32 },
  }});
`, context);
assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext("rawLiveStagePosition()", context))),
  { X: 12, Y: 22, Z: 32 });
vm.runInContext(`
  handleRealtimeMessage({ type: "stage_readback", readback: {
    session_id: "test-session", observed_at: state.stageReadback.observed_at - 0.01,
    position: { X: 999, Y: 999, Z: 999 },
  }});
`, context);
assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext("rawLiveStagePosition()", context))),
  { X: 12, Y: 22, Z: 32 });
vm.runInContext(`
  handleRealtimeMessage({ type: "stage_readback", readback: {
    session_id: "test-session", observed_at: Date.now() / 1000,
    position: { X: 12, Y: 22 },
  }});
`, context);
assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext("rawLiveStagePosition()", context))),
  { X: 12, Y: 22, Z: 32 });
vm.runInContext("state.stageReadback.observed_at -= 16", context);
assert.equal(vm.runInContext("rawLiveStagePosition()", context), null);
vm.runInContext(`
  handleRealtimeMessage({ type: "live_state", live: {
    runtime: { session_id: "next-session" }, state: { value: {} },
  }});
`, context);
assert.equal(vm.runInContext("state.stageReadback", context), null);

context.overlayClears = [];
context.mainPaints = 0;
context.matrixCanvas = {
  width: 800, height: 600,
  closest: () => ({}),
  getContext: () => ({ drawImage: () => { context.mainPaints += 1; } }),
};
context.overlayCanvas = {
  width: 800, height: 600,
  getContext: () => ({
    setTransform() {},
    clearRect: (...bounds) => context.overlayClears.push(bounds),
  }),
};
context.matrixMeta = { textContent: "plan 1/1 active 0" };
context.document.getElementById = (id) => ({
  matrixScene: context.matrixCanvas,
  matrixFoV: context.overlayCanvas,
  matrixMeta: context.matrixMeta,
}[id] || null);
vm.runInContext(`
  const fixtureScene = { available: true, matrix: {} };
  state.live.scene = fixtureScene;
  Object.assign(state.matrixStaticLayer, {
    scene: fixtureScene, sourceScene: fixtureScene, summary: fixtureScene.matrix,
    frameIndex: undefined, pixelWidth: 800, pixelHeight: 600,
    geom: { width: 800, height: 600, cell: 8 },
  });
  drawMicroscopeFoV = () => ({ row: 2, col: 3 });
  matrixContinuousCellCenter = () => ({ x: 100, y: 120 });
  renderMatrixSceneNow(fixtureScene, { stageOnly: true });
  renderMatrixSceneNow({ ...fixtureScene, matrix: {} }, { stageOnly: true });
`, context);
assert.equal(context.mainPaints, 0);
assert.equal(context.overlayClears.length, 1);
assert.ok(context.overlayClears[0][2] < context.matrixCanvas.width);

context.meshRects = [];
context.meshCtx = {
  save() {}, restore() {},
  fillRect: (...rect) => context.meshRects.push(rect),
};
vm.runInContext(`
  drawMatrixRangeRows(meshCtx,
    { rows: 10, cols: 10, cell: 2, originX: 0, originY: 0, width: 20, height: 20 },
    { 2: [[1, 4]] }, "#fff", "#fff");
`, context);
assert.deepEqual(context.meshRects, [[14, 2, 2, 8]]);
context.meshRects.length = 0;
vm.runInContext(`
  drawMatrixRangeRows(meshCtx,
    { rows: 10, cols: 10, cell: 2, originX: 0, originY: 0, width: 10, height: 6 },
    { 2: [[1, 4]], 8: [[1, 4]] }, "#fff", "#fff");
`, context);
assert.deepEqual(context.meshRects, [[2, 2, 2, 4]]);

context.scenePaints = 0;
context.sceneFrames = [];
vm.runInContext(`
  requestAnimationFrame = (callback) => sceneFrames.push(callback);
  state.live = { runtime: { session_id: "session-1" } };
  state.matrixLastLiveRenderIdentity = "";
  mergeLiveWithMatrixCache = (live) => live;
  clearStageReadbackOnSessionChange = () => {};
  syncStageMotionWithLive = () => {};
  bootstrapTimelineLiveFromScene = () => {};
  setText = () => {};
  shouldRenderMatrixPanel = () => true;
  matrixSceneForTimeline = (scene) => scene;
  schedulePlanTimelineRender = () => {};
  renderMatrixPanel = (live) => {
    scenePaints += 1;
    state.matrixLastLiveRenderIdentity = matrixSceneRenderIdentity(live.scene);
  };
  applyLiveScene({ scene: testRenderScene });
  applyLiveScene({ scene: testNewSequenceScene });
  applyLiveScene({ scene: testMovedRenderScene });
`, context);
assert.equal(context.scenePaints, 0);
assert.equal(context.sceneFrames.length, 1);
context.sceneFrames.shift()();
assert.equal(context.scenePaints, 1);
vm.runInContext("applyLiveScene({ scene: testMovedRenderScene })", context);
context.sceneFrames.shift()();
assert.equal(context.scenePaints, 1);
vm.runInContext("applyLiveScene({ scene: testRenderScene })", context);
context.sceneFrames.shift()();
assert.equal(context.scenePaints, 2);

vm.runInContext(`
  state.matrixLastLiveRenderIdentity = "";
  state.contextViewerListenersBound = true;
  state.streamerLevels.panelOpen = false;
  configureDirectStreamer = () => true;
  updateTemperatureHistory = () => {};
  updateStreamerOverlayControl = () => {};
  isStatePanelVisible = () => false;
  ensureStreamerLevelsLiveLoop = () => {};
  renderLive();
  applyLiveScene({ scene: testMovedRenderScene });
`, context);
assert.equal(context.scenePaints, 2);
assert.equal(context.sceneFrames.length, 1);
context.sceneFrames.shift()();
assert.equal(context.scenePaints, 3);

vm.runInContext(`
  testStops = [
    { startTime: 10, endTime: 20, active: false },
    { startTime: 18, endTime: 25, active: false },
    { startTime: 30, endTime: null, active: true },
  ];
`, context);
for (const time of [9, 10, 11, 19, 20, 24, 25, 30, 31]) {
  assert.equal(vm.runInContext(`timelineTimeIsStoppedInIntervals(${time}, timelineMergedStopIntervals(testStops))`, context),
    vm.runInContext(`timelineTimeIsStoppedWithMarkers(${time}, testStops)`, context));
}

console.log("Live UI updates passed");
