import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const frontend = resolve(dirname(fileURLToPath(import.meta.url)), "../frontend");
const context = {
  console,
  document: { addEventListener() {} },
  window: { addEventListener() {} },
};
vm.createContext(context);
for (const file of ["js/state-panel.js", "app.js"]) {
  vm.runInContext(readFileSync(resolve(frontend, file), "utf8"), context);
}

function position(live) {
  context.live = live;
  return vm.runInContext("state.live = live; currentStagePosition()", context);
}

const loaded = { runtime: { session_id: "session-1", system: { loaded: true } } };
assert.equal(position({ ...loaded, state: { value: { xy_stage: { position: { X: 100, Y: 200, Z: 300 } } } } }).X, 100);

const missing = { ...loaded, state: { value: { xy_stage: { motion_params: { dMaxV: 5000 } } } } };
const complete = { ...loaded, state: { value: { xy_stage: { position: { X: 100, Y: 200, Z: 300 }, motion_params: { dMaxV: 5000 } } } } };
context.live = complete;
const completeKey = vm.runInContext("stateGridRenderKey(live)", context);
context.live = missing;
assert.equal(vm.runInContext("stateGridRenderKey(live)", context), completeKey);
assert.deepEqual({ ...position(missing) }, { X: 100, Y: 200, Z: 300 });
assert.deepEqual({ ...vm.runInContext("stageForDisplay(live).position", context) }, { X: 100, Y: 200, Z: 300 });

const partial = { ...loaded, state: { value: { xy_stage: { position: { X: 110, Y: null } } } } };
assert.deepEqual({ ...position(partial) }, { X: 100, Y: 200, Z: 300 });
assert.deepEqual({ ...position(missing) }, { X: 100, Y: 200, Z: 300 });
vm.runInContext("lastObservedStageAt = Date.now() - STAGE_POSITION_HOLD_MS - 1", context);
assert.deepEqual({ ...position(missing) }, {});

const newSession = { runtime: { session_id: "session-2", system: { loaded: true } }, state: { value: {} } };
assert.deepEqual({ ...position(newSession) }, {});
assert.deepEqual({ ...position({ ...newSession, state: { value: { xy_stage: { position: { X: 7, Y: 8 } } } } }) }, { X: 7, Y: 8 });
assert.deepEqual({ ...position({ runtime: { session_id: "session-2", system: { loaded: false } }, state: { value: {} } }) }, {});

console.log("Stage position continuity passed");
