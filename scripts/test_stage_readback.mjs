import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const frontend = resolve(dirname(fileURLToPath(import.meta.url)), "../frontend/app.js");
const context = {
  console,
  document: { addEventListener() {} },
  window: { addEventListener() {} },
};
vm.createContext(context);
vm.runInContext(readFileSync(frontend, "utf8"), context);

const valid = (started, observed, now, session = "current", last = 0) => {
  context.readback = { session_id: session, read_started_at: started, observed_at: observed };
  context.now = now;
  context.last = last;
  return vm.runInContext('stageReadbackIsCurrent(readback, "current", last, now)', context);
};

assert.equal(valid(99.8, 99.81, 100.1), true);  // 300 ms transport delay
assert.equal(valid(98, 98.01, 100.1), false);  // genuinely stale
assert.equal(valid(99.8, 99.81, 100.1, "old"), false);
assert.equal(valid(99.8, 99.81, 100.1, "current", 99.9), false);
assert.equal(valid(100.2, 100.21, 100.1), false);  // future timestamp
console.log("Stage readback validation passed");
