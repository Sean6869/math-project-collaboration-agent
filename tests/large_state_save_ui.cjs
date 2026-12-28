const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { chromium } = require('playwright');

(async () => {
 const server = spawn(process.env.TEST_PYTHON, ['tests/classroom_ui_server.py', '--large-state']);
 let browser, log = '';
 server.stderr.on('data', data => log += data);
 try {
  const base = await new Promise((resolve, reject) => {
   server.stdout.on('data', data => { if (String(data).startsWith('http://')) resolve(String(data).trim()); });
   server.on('exit', code => reject(Error(`Server exited ${code}: ${log}`)));
  });
  browser = await chromium.launch({ headless: true, channel: 'msedge' });
  const context = await browser.newContext({ viewport: { width: 1100, height: 720 } });
  await context.request.post(base + '/api/login', { data: { role: 'student', classId: 'default', groupId: 1, studentCode: '9512' } });
  const page = await context.newPage(), errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const readState = async () => (await (await context.request.get(base + '/api/state')).json()).state;
  assert(Buffer.byteLength(JSON.stringify(await readState())) > 65536, 'Fixture must exceed keepalive body limit');
  await page.goto(base + '/student/stage1-materials.html');
  for (const key of ['goal', 'materials', 'rules']) await page.locator('#prep-' + key).uncheck();
  await page.locator('#savePrep').click();
  await page.waitForFunction(() => document.querySelector('#saveStateIndicator')?.textContent !== '正在保存……');
  assert.match(await page.locator('#saveStateIndicator').innerText(), /已保存到服务器/,
   'Large project must save: ' + await page.locator('.toast').innerText());
  assert.deepEqual((await readState()).preparationChecks, { goal: false, materials: false, rules: false });
  await page.reload();
  for (const key of ['goal', 'materials', 'rules']) assert.equal(await page.locator('#prep-' + key).isChecked(), false);
  // Reverting a change must also remove the earlier autosaved draft.
  const goal = page.locator('#prep-goal');
  await goal.check();
  await page.waitForFunction(() => Object.keys(localStorage).some(key => key.startsWith('mpt:draft:v3:')));
  await goal.uncheck();
  await page.reload();
  assert.equal(await goal.isChecked(), false, 'An undone check must not reappear on reload');
  for (const key of ['goal', 'materials', 'rules']) await page.locator('#prep-' + key).check();
  await page.waitForFunction(() => Object.keys(localStorage).some(key => key.startsWith('mpt:draft:v3:')));
  await page.reload();
  for (const key of ['goal', 'materials', 'rules']) assert(await page.locator('#prep-' + key).isChecked(), 'Pending checks survive reload');
  await page.locator('#savePrep').click();
  await page.waitForFunction(() => document.querySelector('#saveStateIndicator')?.textContent === '已保存到服务器');
  assert.deepEqual((await readState()).preparationChecks, { goal: true, materials: true, rules: true });
  // A second page uses the same save function, including failed-request recovery.
  await page.goto(base + '/student/workspace.html');
  await page.locator('[data-work="problem"]').fill('本组的新问题');
  await page.route('**/api/state', route => route.request().method() === 'PUT'
   ? route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: '服务暂不可用' }) }) : route.continue());
  await page.locator('#saveWorkspace').click();
  await page.waitForFunction(() => document.querySelector('#retryStateSave'));
  assert.equal(await page.locator('.toast').innerText(), '服务暂不可用');
  assert.equal(await page.locator('[data-work="problem"]').inputValue(), '本组的新问题');
  await page.unroute('**/api/state');
  await page.locator('#retryStateSave').click();
  await page.waitForFunction(() => document.querySelector('#saveStateIndicator')?.textContent === '已保存到服务器');
  assert.equal((await readState()).workspace.problem, '本组的新问题');
  const forbidden = await context.request.put(base + '/api/state', {
   data: { state: { ...await readState(), product: { claim: '提前填写未开放阶段的成果' } } }
  });
  assert.equal(forbidden.status(), 409, 'Future-stage edits must remain blocked');
  await page.locator('[data-work="problem"]').fill('退出前的临时草稿');
  await page.locator('[data-logout]').click();
  await page.waitForURL(base + '/?current');
  assert.equal(await page.evaluate(() => Object.keys(localStorage).some(key => key.startsWith('mpt:draft:'))), false);
  assert.deepEqual(errors, []);
  console.log('PASS: >64KiB real HTTP saves, refreshed checks, cross-page save and failed-save retry');
 } finally {
  await browser?.close();
  server.stdin.end();
 }
})().catch(error => { console.error(error); process.exitCode = 1; });
