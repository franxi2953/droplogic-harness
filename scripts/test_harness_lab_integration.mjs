// Synthetic geometry only: no WebSocket, MCP, model or hardware connection.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {dirname, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import vm from 'node:vm';

const context = vm.createContext({
  console,
  document: {addEventListener() {}},
  window: {addEventListener() {}},
});
vm.runInContext(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), '../frontend/app.js'), 'utf8'), context);
const run = (code) => JSON.parse(JSON.stringify(vm.runInContext(code, context)));
vm.runInContext(`
  state.live = {scene: {available: true, matrix: {shape: [32, 32]}, droplets: [
    {id: 1, active: true, cells: [[10,10],[10,11],[11,10],[11,11]]},
    {id: 2, active: true, cells: [[20,20],[20,21],[21,20],[21,21]]},
  ]}};
  state.timeline.followLive = true;
  state.matrixCommands.planning = false;
  globalThis.sent = [];
  send = message => sent.push(message);
  closeMatrixPrimitive = () => { state.matrixPrimitive = null; };
`, context);
const split = {kind:'split', sourceId:1, steps:[[3,0]], simultaneous:true};
context.operation = split;
assert.equal(run('state.matrixPrimitive = operation; matrixPrimitivePreview().valid'), true);
assert.deepEqual(run('matrixPrimitivePreview().groups.map(group => group.cells.length)'), [2,2]);
assert.equal(run('state.matrixPrimitive.steps = [[1,1]]; matrixPrimitivePreview().valid'), false);
vm.runInContext(`
  state.matrixPrimitive.steps = [[3,0]];
  state.timeline.followLive = false;
  confirmMatrixPrimitive();
`, context);
assert.equal(run('sent.length'), 0, 'Historical views cannot plan operations');
vm.runInContext('state.timeline.followLive = true; confirmMatrixPrimitive()', context);
assert.deepEqual(run('sent.pop()'), {
  type:'mcp_tool', tool:'plan_isometric_split',
  arguments:{droplet_id:1, steps:[[3,0]], simultaneous:true},
});
vm.runInContext(`state.matrixPrimitive = {
  kind:'extraction', sourceId:1, splitSize:[1,1], splitOffset:[0,0],
  splitAnchor:'edge_center', halo:2, travel:[0,8],
}`, context);
assert.equal(run('matrixPrimitivePreview().valid'), true);
vm.runInContext('confirmMatrixPrimitive()', context);
assert.equal(run('sent.pop().tool'), 'plan_reservoir_extraction');
vm.runInContext('state.matrixPrimitive = {kind:"merge", sourceId:1, targetId:1}', context);
assert.equal(run('matrixPrimitivePreview().valid'), false, 'Cannot merge a droplet with itself');
vm.runInContext('state.matrixPrimitive.targetId = 2; confirmMatrixPrimitive()', context);
assert.deepEqual(run('sent.pop()'), {
  type:'mcp_tool', tool:'plan_merge', arguments:{droplet_ids:[1], target:2},
});
vm.runInContext(`
  state.status = {agent_queue_length:2};
  state.events = [
    {type:'agent_queued', prompt:'First'},
    {type:'agent_queued', prompt:'Second'},
    {type:'agent_dequeued', prompt:'First'},
    {type:'agent_queued', prompt:'Third'},
  ];
`, context);
assert.deepEqual(run('pendingAgentQueue()'), ['Second','Third']);
vm.runInContext('state.status.agent_queue = [{prompt:"Authoritative queue"}]', context);
assert.deepEqual(run('pendingAgentQueue()'), ['Authoritative queue']);
console.log('Matrix primitive planning guards, payloads and queued messages passed');
