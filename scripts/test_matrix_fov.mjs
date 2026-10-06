import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const context = {
  console,
  document: { addEventListener() {} },
  window: { addEventListener() {} },
};
vm.createContext(context);
vm.runInContext(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../frontend/app.js"), "utf8"), context);

const streamer = {
  frame_shape: [720, 960, 3],
  electrode_width_px: 375,
  electrode_height_px: 375,
  electrode_spacing_x_px: 5,
  electrode_spacing_y_px: 5,
};
context.streamer = streamer;
context.center = { row: 10, col: 20 };
context.geom = { rows: 128, originX: 0, originY: 0, gridWidth: 1280, gridHeight: 1280, cell: 10 };

const fov = vm.runInContext("microscopeFoVGeometry(geom, center, streamer)", context);
// Matrix rows are horizontal and columns vertical, matching the live
// visualizer electrode overlay.
assert.ok(Math.abs(fov.width - 960 / 380 * 10) < 1e-9);
assert.ok(Math.abs(fov.height - 720 / 380 * 10) < 1e-9);
assert.equal(fov.center.x, 1175);
assert.equal(fov.center.y, 205);

// BoxMini's real microscope frame is reported as [height, width, channels].
// Keep the dashboard mapping tied to the physical pitch rather than a square
// approximation, which is where zoom made the old circular marker misleading.
context.streamer = { ...streamer, frame_shape: [2048, 2448, 3] };
const boxMiniFov = vm.runInContext("microscopeFoVGeometry(geom, center, streamer)", context);
assert.ok(Math.abs(boxMiniFov.width - 2448 / 380 * 10) < 1e-9);
assert.ok(Math.abs(boxMiniFov.height - 2048 / 380 * 10) < 1e-9);
context.streamer = streamer;

context.geom = { ...context.geom, originX: -300, originY: 50, cell: 40, gridWidth: 5120, gridHeight: 5120 };
const zoomed = vm.runInContext("microscopeFoVGeometry(geom, center, streamer)", context);
assert.ok(Math.abs(zoomed.width - fov.width * 4) < 1e-9);
assert.ok(Math.abs(zoomed.height - fov.height * 4) < 1e-9);
assert.equal(zoomed.center.x, -300 + 117.5 * 40);
assert.equal(zoomed.center.y, 50 + 20.5 * 40);

context.streamer = { ...streamer, frame_shape: null };
assert.equal(vm.runInContext("microscopeFoVGeometry(geom, center, streamer)", context), null);
context.streamer = { ...streamer, electrode_spacing_x_px: undefined };
assert.equal(vm.runInContext("microscopeFoVGeometry(geom, center, streamer)", context), null);
context.streamer = { ...streamer, source: "camera" };
assert.equal(vm.runInContext("microscopeFoVGeometry(geom, center, streamer)", context), null);

context.streamer = streamer;
context.geom = { rows: 128, originX: 0, originY: 0, gridWidth: 1280, gridHeight: 1280, cell: 10 };
context.rectangles = [];
context.drawContext = {
  save() {}, restore() {}, clip() {}, fill() {}, stroke() {}, setLineDash() {},
  beginPath() {}, moveTo() {}, lineTo() {}, fillText() {},
};
vm.runInContext(`
  state.live = { visualizers: { streamer } };
  currentStagePosition = () => ({ X: 10, Y: 20 });
  roundedRect = (_ctx, x, y, width, height) => rectangles.push({ x, y, width, height });
  drawMicroscopeFoV(drawContext, geom, {
    coordinate_mapping: {
      chip_origin: { X: 0, Y: 0 },
      inter_row: [1, 0],
      inter_column: [0, 1],
    },
  });
`, context);
assert.equal(context.rectangles.length, 2);
assert.ok(Math.abs(context.rectangles[1].width - fov.width) < 1e-9);
assert.ok(Math.abs(context.rectangles[1].height - fov.height) < 1e-9);

console.log("Matrix FoV geometry passed");
