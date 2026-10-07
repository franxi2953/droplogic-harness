import assert from "node:assert/strict";
import http from "node:http";
import { mkdir, readFile } from "node:fs/promises";
import { dirname, extname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const output = resolve(root, "runtime/ui-tests");
const mime = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css" };
const server = http.createServer(async (request, response) => {
  try {
    const file = resolve(root, "frontend", new URL(request.url, "http://localhost").pathname.slice(1) || "index.html");
    const data = await readFile(file);
    response.writeHead(200, { "Content-Type": mime[extname(file)] || "application/octet-stream" });
    response.end(data);
  } catch { response.writeHead(404); response.end("not found"); }
});
await new Promise((done) => server.listen(0, "127.0.0.1", done));
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1500, height: 940 } });
const errors = [];
page.on("pageerror", (error) => errors.push(String(error)));
await page.addInitScript(() => {
  const status = {
    run_id: "lineage-test", now: "Idle", agent_busy: false, agent_queue_length: 0,
    mcp: { running: false }, ai: { configured: false, profiles: [] }, speech: { enabled: false },
    goal: { objective: "", status: "none", active: false }, runs: [], event_wakeups: [],
  };
  window.testSentMessages = [];
  class FakeWebSocket {
    static OPEN = 1;
    constructor() { this.readyState = 1; queueMicrotask(() => this.onopen?.()); }
    send(raw) {
      const message = JSON.parse(raw);
      window.testSentMessages.push(message);
      if (message.type === "get_status") this.onmessage?.({ data: JSON.stringify({ type: "status", status }) });
    }
    close() { this.readyState = 3; this.onclose?.(); }
  }
  window.WebSocket = FakeWebSocket;
});

const droplets = [
 {id:1,name:"Buffer",active:true,position:[60,60],shape:[[0,0],[0,1],[1,0],[1,1]],description:"Buffer source"},
 {id:2,name:"Salt",active:true,position:[82,82],shape:[[0,0]]},
];
async function dropletPoint(id=1) {
 return page.evaluate(id=>{renderMatrixPanel(state.live);const box=state.matrixSceneHitboxes.find(b=>Number(b.droplet.id)===id);const r=document.querySelector('#matrixScene').getBoundingClientRect();const cell=box.cells[0];return {x:r.left+cell.x+cell.w/2,y:r.top+cell.y+cell.h/2};},id);
}
async function drag({wait=340,dx=70,dy=0}={}) {
 const pos=await dropletPoint();await page.mouse.move(pos.x,pos.y);await page.mouse.down();await page.waitForTimeout(wait);await page.mouse.move(pos.x+dx,pos.y+dy,{steps:8});await page.mouse.up();
}
const commands=()=>page.evaluate(()=>testSentMessages.filter(m=>/^matrix_/.test(m.type)));
try {
 await page.goto(`http://127.0.0.1:${server.address().port}/`,{waitUntil:"domcontentloaded"});
 await page.evaluate(droplets=>{state.timeline.followLive=true;state.live={scene:{available:true,matrix:{shape:[128,128],active_count:5},droplets,droplet_catalog:droplets}};renderMatrixPanel(state.live);},droplets);
 let pos=await dropletPoint();await page.mouse.click(pos.x,pos.y);
 await page.waitForSelector('.lineage-node.selected[data-droplet-id="1"]');
 assert.equal(await page.locator('#matrixLineagePanel').evaluate(n=>n.open),true);
 let zoom=await page.locator('#lineageZoomLabel').textContent();await page.locator('#matrixLineageList').hover();await page.mouse.wheel(0,-350);await page.waitForTimeout(100);assert.notEqual(await page.locator('#lineageZoomLabel').textContent(),zoom);
 // Live metadata refresh preserves the user's graph zoom.
 zoom=await page.locator('#lineageZoomLabel').textContent();await page.evaluate(()=>{state.live.scene.droplet_catalog[0].description="Updated metadata";DropletLineage.render(state.live.scene);});await page.waitForFunction(()=>!document.querySelector('#matrixLineageList').hasAttribute('aria-busy'));assert.equal(await page.locator('#lineageZoomLabel').textContent(),zoom);
 // Middle drag pans a zoomed family without changing its selected droplet.
 await page.mouse.wheel(0,-1100);await page.waitForTimeout(100);
 await page.locator('#matrixLineageList').evaluate(n=>{n.scrollLeft=200;});
 const panBefore=await page.locator('#matrixLineageList').evaluate(n=>n.scrollLeft);
 const graphRect=await page.locator('#matrixLineageList').boundingBox();
 await page.mouse.move(graphRect.x+100,graphRect.y+100);await page.mouse.down({button:'middle'});await page.mouse.move(graphRect.x+160,graphRect.y+100);await page.mouse.up({button:'middle'});
 assert.ok(await page.locator('#matrixLineageList').evaluate(n=>n.scrollLeft)<panBefore,'Middle drag must pan');
 await page.keyboard.press('Escape');assert.equal((await commands()).length,0);
 // A rapid drag is never interpreted as a move.
 await drag({wait:0});assert.equal(await page.locator('#matrixMoveConfirm').isVisible(),false);assert.equal((await commands()).length,0);
 await drag();assert.equal(await page.locator('#matrixMoveConfirm').isVisible(),true);assert.equal((await commands()).length,0);await page.keyboard.press('Delete');assert.equal(await page.locator('#matrixMoveConfirm').isVisible(),false);assert.equal((await commands()).length,0);
 await drag();await page.keyboard.press('Escape');assert.equal((await commands()).length,0);
 await drag();const pending=await page.evaluate(()=>matrixMovePreviewState(state.live.scene,state.live.scene.droplets).targets.map(t=>({droplet_id:t.droplet_id,target:t.target})));await page.screenshot({path:resolve(output,'matrix-move-confirm.png')});await page.keyboard.press('Enter');assert.deepEqual((await commands()).map(m=>m.targets),[pending]);
 await page.evaluate(()=>{state.matrixCommands.planning=false;cancelMatrixDropletMove();});
 // Invalid/occupied target cannot be confirmed.
 await page.evaluate(()=>{setMatrixSelectedDropletIds([1]);state.matrixMovePreview.hover={row:82,col:82};state.matrixMoveConfirmation=true;renderMatrixMoveConfirmation();});await page.keyboard.press('Enter');assert.equal((await commands()).length,1);assert.equal(await page.locator('#matrixMoveConfirmOk').isDisabled(),true);await page.keyboard.press('Escape');
 // Stable reading position + expanded tool result while messages arrive.
 await page.evaluate(()=>{state.status={run_id:'lineage-test',mcp:{running:false},ai:{profiles:[]}};state.selectedRunId='lineage-test';state.runHistoryLoading=false;resetRunEvents(Array.from({length:90},(_,i)=>({type:i===60?'mcp_tool_result':'agent_message',t:i,ts:new Date(1700000000000+i*1000).toISOString(),text:`Message ${i}: `+'Read this sentence carefully. '.repeat(12),result:i===60?'Long tool body. '.repeat(2000):undefined,tool:'test'})));state.conversationVisibleLimit=40;state.conversationAtLatest=true;state.lastRenderedConversationKey='';renderConversation();});
 const conversation=page.locator('#conversation');await conversation.evaluate(n=>{n.scrollTop=450;});await page.waitForTimeout(100);
 const before=await page.evaluate(()=>conversationReadingAnchor());assert.ok(before);
 await page.evaluate(()=>{for(let i=90;i<110;i++) appendEvent({type:'agent_message',t:i,ts:new Date(1700000000000+i*1000).toISOString(),text:'Incoming '+i});renderConversation();});
 const after=await page.evaluate(()=>conversationReadingAnchor());assert.equal(after.key,before.key);assert.ok(Math.abs(after.offset-before.offset)<1,JSON.stringify({before,after}));
 const jump=await page.locator('#jumpToBottom').boundingBox(), viewport=await page.locator('.conversation-viewport').boundingBox();assert.ok(jump.x<viewport.x+25&&jump.y+jump.height<=viewport.y+viewport.height);
 await page.locator('#conversation .conversation-expand').first().click();const expanded=await page.locator('#conversation .conversation-expand').count();await page.evaluate(()=>{appendEvent({type:'ui_error',t:111,message:'Trigger full render'});});assert.equal(await page.locator('#conversation .conversation-expand').count(),expanded);
 const expandedAnchor=await page.evaluate(()=>conversationReadingAnchor());
 await page.evaluate(()=>{appendEvent({type:'agent_message',t:112,text:'Another incoming message'});renderConversation();});
 const expandedAfter=await page.evaluate(()=>conversationReadingAnchor());assert.equal(expandedAfter.key,expandedAnchor.key);assert.ok(Math.abs(expandedAfter.offset-expandedAnchor.offset)<1);
 // Supplemental data cannot reset live messages or apply to a different history request.
 await page.evaluate(()=>{state.historyLoadId='current';state.ws.onmessage({data:JSON.stringify({type:'run_history_supplement',run_id:'lineage-test',history_load_id:'obsolete',events:[],temperature_history:{samples:[]},runs:[{run_id:'wrong'}]})});});
 assert.equal(await page.evaluate(()=>state.runs.some(r=>r.run_id==='wrong')),false);
 const liveCount=await page.evaluate(()=>state.events.length);
 await page.evaluate(()=>state.ws.onmessage({data:JSON.stringify({type:'run_history_supplement',run_id:'lineage-test',history_load_id:'current',events:[],timeline_photo_events:[],temperature_history:{samples:[]},runs:[]})}));assert.equal(await page.evaluate(()=>state.events.length),liveCount);
 
 await page.screenshot({path:resolve(output,'conversation-reading.png')});
 // Recent loading has an actual animated indicator.
 await page.evaluate(()=>beginRunHistoryLoad('new-id'));assert.equal(await page.locator('.conversation-loading-bar').isVisible(),true);
 // No blank canvas can cover a perfectly valid stream while source snapshots load.
 await page.evaluate(()=>{state.streamerLevels.black=20;state.streamerLevels.processedReady=false;state.streamerView.directActive=true;state.streamerLevels.snapshotImage=null;updateStreamerLevelsDisplayMode();renderStreamerProcessedFrame();});assert.equal(await page.locator('#streamerCanvas').isVisible(),false);
 // A processed canvas is only allowed to cover the live image for the exact
 // snapshot it was rendered from; a newer snapshot exposes the live image
 // until processing catches up.
 await page.evaluate(()=>{
   const image=new Image();
   image.src='data:image/svg+xml,'+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect width="4" height="4" fill="white"/></svg>');
   state.streamerLevels.snapshotImage=image;
   state.streamerLevels.snapshotSourceKey='synthetic-1';
   state.streamerLevels.black=20;
   state.streamerLevels.white=220;
   state.streamerLevels.processedReady=false;
   state.streamerLevels.processedSourceKey='';
 });
 await page.waitForFunction(()=>state.streamerLevels.snapshotImage?.complete&&state.streamerLevels.snapshotImage.naturalWidth>0);
 assert.equal(await page.evaluate(()=>renderStreamerProcessedFrame()),true);
 assert.equal(await page.locator('#streamerCanvas').isVisible(),true);
 await page.evaluate(()=>{state.streamerLevels.snapshotSourceKey='synthetic-2';updateStreamerLevelsDisplayMode();});
 assert.equal(await page.locator('#streamerCanvas').isVisible(),false);
 assert.deepEqual(errors,[]);console.log('Dashboard controls, reading anchors and loading Playwright checks passed');
} finally {await browser.close();server.close();}
