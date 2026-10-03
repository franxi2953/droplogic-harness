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
};
vm.createContext(context);
vm.runInContext(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../frontend/app.js"), "utf8"), context);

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
  state.live = { state: { value: { xy_stage: { position: { X: 10, Y: 20, Z: 30 } } } } };
  beginStageMotionFromCommand({ position: { X: 90, Y: 100, Z: 110 }, source: "matrix" });
`, context);
assert.equal(vm.runInContext("state.stageMotion.active", context), false);
assert.equal(vm.runInContext("rawLiveStagePosition()", context), null);
assert.equal(vm.runInContext("stageMotionPosition()", context), null);
vm.runInContext("handleStageMotionMessage({ phase: 'queued', target_position: { X: 90, Y: 100, Z: 110 } })", context);
assert.equal(vm.runInContext("rawLiveStagePosition()", context), null);
vm.runInContext(`
  state.live = { state: { value: { xy_stage: { position: { X: 90, Y: 100, Z: 110 } } } } };
  syncStageMotionWithLive();
`, context);
assert.equal(vm.runInContext("rawLiveStagePosition()", context), null);

context.stageRefreshes = 0;
vm.runInContext(`
  state.live = { runtime: { session_id: "session-1" }, state: { value: { xy_stage: { position: {} } } } };
  refreshStageReadbackView = () => { stageRefreshes += 1; };
  handleRealtimeMessage({ type: "stage_readback", readback: {
    session_id: "session-1", position: { X: 12, Y: 23, Z: 34 },
    read_started_at: Date.now() / 1000 - 0.01, observed_at: Date.now() / 1000,
  } });
`, context);
assert.equal(vm.runInContext("state.stageReadback.position.X", context), 12);
assert.equal(context.stageRefreshes, 1);
context.testFoVGeom = { width: 100, originX: 0, originY: 0, cell: 10, rows: 10, cols: 10 };
context.testStreamer = {
  source: "microscope", frame_shape: [800, 1200],
  electrode_width_px: 100, electrode_height_px: 100,
  electrode_spacing_x_px: 20, electrode_spacing_y_px: 20,
};
assert.ok(vm.runInContext("microscopeFoVGeometry(testFoVGeom, {row: 5, col: 5}, testStreamer)", context));

console.log("Live UI updates passed");
