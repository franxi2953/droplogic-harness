import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { mkdir } from 'node:fs/promises';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const python = process.env.TEST_PYTHON || 'python3';
const code = String.raw`
import asyncio, json, sys, tempfile
from pathlib import Path
from backend.config import load_config
from backend.settings import toml_document
from backend.server import CockpitApp
async def main():
    with tempfile.TemporaryDirectory(prefix='settings-ui-') as temp:
        p=Path(temp)/'config.toml'
        doc={'host':'127.0.0.1', 'port':18887, 'paths':{'root':str(Path(temp)/'data')},
             'ai':{'enabled':False, 'active_profile':'model', 'api_keys':{'shared':'private-test-key'},
                   'profiles':[{'id':'model','label':'Test model','model':'fixture','base_url':'https://unit.invalid/v1','wire_api':'responses','api_key_id':'shared'}]},
             'researcher':{'enabled':False}, 'speech':{'enabled':False},
             'protocol_webhook':{'url':'https://hooks.example.invalid/progress','secret':'test-hook-secret'}}
        p.write_text(toml_document(doc))
        app=CockpitApp(load_config(str(p),apply_environment=False))
        from backend.telegram_bridge import TelegramBridge
        TelegramBridge.start = lambda self: None  # UI fixture never polls Telegram.
        async def no_hardware(*args,**kwargs):
            raise RuntimeError('UI tests must not start hardware')
        app.mcp.start=no_hardware
        async def test_connection(candidate,message):
            return {'ok':True,'message':'Isolated fixture connection'}
        app.test_settings_connection=test_connection
        await app.run()
asyncio.run(main())
`;
const server = spawn(python, ['-u', '-c', code], {cwd:root, stdio:['ignore','pipe','pipe']});
let startup=''; server.stdout.on('data', data=>startup+=data); server.stderr.on('data', data=>startup+=data);
const browser = await chromium.launch({headless:true});
const page = await browser.newPage({viewport:{width:1440,height:960}});
page.setDefaultTimeout(12000);
const errors=[]; page.on('pageerror', error=>errors.push(String(error)));
async function openDetails(label) {
  const summary = page.locator('#settingsForm summary').filter({hasText: label}).first();
  if (await summary.locator('..').getAttribute('open') === null) await summary.click();
}
async function openAI() {
  await page.locator('[data-settings-tab="ai"]').click();
  await openDetails('Shared API keys');
  await openDetails('Model profiles');
  const profile = page.locator('.settings-profile').first();
  if (await profile.getAttribute('open') === null) await profile.locator('summary').first().click();
}
const input = (path) => page.locator(`[data-setting-path='${JSON.stringify(path)}']`);
try {
  const deadline=Date.now()+12000;
  while (!startup.includes('DropLogic Harness:') && Date.now()<deadline && server.exitCode==null) await new Promise(r=>setTimeout(r,100));
  assert.ok(startup.includes('DropLogic Harness:'),startup);
  await page.goto('http://127.0.0.1:18887/',{waitUntil:'domcontentloaded'});
  await page.locator('.menu-category').filter({hasText:'Tools'}).locator('summary').click();
  await page.locator('#settingsBtn').click();
  await openAI();
  await input(['ai','api_keys','shared']).waitFor(); console.log('Settings loaded');
  assert.equal(await input(['ai','api_keys','shared']).inputValue(),'');
  assert.equal(await input(['ai','api_keys','shared']).getAttribute('type'),'password');
  assert.match(await input(['ai','api_keys','shared']).getAttribute('placeholder'),/Configured/);
  await input(['ai','api_keys','shared']).locator('..').locator('[data-reveal-setting]').click();
  await page.waitForFunction(()=>document.querySelector('[data-setting-path=\'["ai","api_keys","shared"]\']')?.value==='private-test-key');
  assert.equal(await input(['ai','api_keys','shared']).getAttribute('type'),'text');
  await input(['ai','api_keys','shared']).locator('..').locator('[data-reveal-setting]').click();
  assert.equal(await input(['ai','api_keys','shared']).getAttribute('type'),'password');
  await input(['ai','api_keys','shared']).fill('changed-private-key');
  await input(['ai','profiles',0,'model']).fill('new-fixture-model');
  await page.locator('[data-test-settings="api"]').click();
  await page.locator('[data-test-result="model"]').filter({hasText:'Connected'}).waitFor();
  console.log('Saving settings'); await page.locator('#settingsSave').click();
  await page.waitForFunction(()=>document.querySelector('#settingsSave').disabled===false);
  await openAI();
  assert.equal(await input(['ai','profiles',0,'model']).inputValue(),'new-fixture-model');
  assert.equal(await input(['ai','api_keys','shared']).inputValue(),'');
  await input(['ai','api_keys','shared']).locator('..').locator('[data-reveal-setting]').click();
  await page.waitForFunction(()=>document.querySelector('[data-setting-path=\'["ai","api_keys","shared"]\']')?.value==='changed-private-key');
  // Revealing then saving without editing must retain, rather than clear, it.
  console.log('Saving settings'); await page.locator('#settingsSave').click();
  await page.waitForFunction(()=>document.querySelector('#settingsSave').disabled===false);
  await openAI();
  await page.locator('[data-add-profile]').click();
  assert.equal(await page.locator('.settings-profile').count(),2);
  await openDetails('Model profiles');
  if (await page.locator('.settings-profile').filter({has: page.locator('[data-remove-profile="1"]')}).getAttribute('open') === null)
    await page.locator('.settings-profile').filter({has: page.locator('[data-remove-profile="1"]')}).locator('summary').first().click();
  await page.locator('[data-remove-profile="1"]').click();
  assert.equal(await page.locator('.settings-profile').count(),1);
  await page.locator('[data-settings-tab="notifications"]').click();
  await page.locator('[data-test-settings="webhook"]').click();
  await page.locator('[data-test-result="webhook"]').filter({hasText:'Connected'}).waitFor();
  await input(['protocol_webhook','enabled']).selectOption('true');
  await openDetails('Delivery and image limits');
  await input(['protocol_webhook','handoff_reminder_seconds']).fill('120');
  console.log('Saving settings'); await page.locator('#settingsSave').click();
  await page.waitForFunction(()=>document.querySelector('#settingsSave').disabled===false);
  assert.equal(await input(['protocol_webhook','enabled']).inputValue(),'true');
  await page.locator('[data-settings-tab="notifications"]').click();
  await input(['telegram','chat_id']).fill('123');
  await input(['telegram','bot_token']).fill('fixture-bot-token');
  await input(['telegram','enabled']).selectOption('true');
  await page.locator('[data-test-settings="telegram"]').click();
  await page.locator('[data-test-result="telegram"]').filter({hasText:'Connected'}).waitFor();
  await page.locator('#settingsSave').click();
  await page.waitForFunction(()=>document.querySelector('#settingsSave').disabled===false);
  assert.equal(await input(['telegram','bot_token']).inputValue(), '');
  assert.match(await input(['telegram','bot_token']).getAttribute('placeholder'), /Configured/);
  assert.equal(await input(['telegram','enabled']).inputValue(), 'true');
  await page.locator('#settingsClose').click();
  assert.equal(await page.locator('#settingsOverlay').isVisible(),false);
  assert.equal(await page.locator('#settingsForm input').count(),0);
  await page.locator('.menu-category').filter({hasText:'Tools'}).locator('summary').click();
  await page.locator('#settingsBtn').click();
  await openAI();
  await input(['ai','profiles',0,'model']).waitFor();
  await openAI();
  assert.equal(await input(['ai','profiles',0,'model']).inputValue(),'new-fixture-model');
  await page.locator('[data-settings-tab="notifications"]').click();
  await mkdir(resolve(root,'runtime/ui-tests'),{recursive:true});
  await page.screenshot({path:resolve(root,'runtime/ui-tests/settings.png')});
  await page.setViewportSize({width:720,height:900});
  assert.equal(await page.evaluate(()=>document.querySelector('.settings-panel').scrollWidth>document.querySelector('.settings-panel').clientWidth+2),false);
  await page.screenshot({path:resolve(root,'runtime/ui-tests/settings-small.png')});
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('#settingsOverlay').isVisible(),false);
  assert.deepEqual(errors,[]);
  console.log('Settings UI passed: masked secrets, reveal/hide, save/apply, profiles, tests, Telegram configuration, responsive layout.');
} catch (error) { console.error(startup); console.error(errors); await mkdir(resolve(root,'runtime/ui-tests'),{recursive:true}); await page.screenshot({path:resolve(root,'runtime/ui-tests/settings-error.png')}); throw error;
} finally {
  await browser.close(); server.kill('SIGTERM');
}
