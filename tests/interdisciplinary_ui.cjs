const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { chromium } = require('playwright');

(async () => {
 const server = spawn(process.env.TEST_PYTHON, ['tests/classroom_ui_server.py', '--camera-ui']);
 let browser, errors = '';
 server.stderr.on('data', data => errors += data);
 try {
  const base = await new Promise((resolve, reject) => {
   server.stdout.on('data', data => { if (String(data).startsWith('http://')) resolve(String(data).trim()); });
   server.on('exit', code => reject(Error(`Server exited ${code}: ${errors}`)));
  });
  browser = await chromium.launch({ headless: true, channel: 'msedge' });
  const context = await browser.newContext({ viewport: { width: 1100, height: 720 } });
  await context.request.post(base + '/api/login', { data: { role: 'student', classId: 'default', groupId: 1, studentCode: '9512' } });
  const page = await context.newPage(), pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.goto(base + '/student/ai.html?assistant=interdisciplinary');
  await page.getByRole('heading', { name: '迈谱跨学科助手', exact: true }).waitFor();
  assert.equal(await page.locator('#aiImageMode').count(), 0);
  assert((await page.locator('#aiBoundaries').innerText()).includes('小小采购员'));
  await page.locator('#aiPrompt').fill('怎样设计项目海报？');
  await page.locator('#sendAi').click();
  await page.locator('[data-save-ai]').waitFor();
  assert.equal(await page.locator('.ai-recent-item').count(), 1);
  await page.locator('[data-save-ai]').click();
  await page.locator('#aiResourceContent').fill('本组决定比较两种海报构图。');
  await page.locator('#saveAiResource').click();
  await page.locator('.modal-mask').waitFor({ state: 'detached' });
  await page.getByRole('link', { name: '转交数学助手', exact: true }).click();
  await page.getByRole('heading', { name: '数学迈谱助手', exact: true }).waitFor();
  assert.equal(await page.locator('#aiPrompt').inputValue(), '怎样设计项目海报？');
  assert.equal(await page.locator('.ai-recent-item').count(), 0);
  await page.locator('#sendAi').click();
  await page.locator('[data-save-ai]').waitFor();
  assert.equal(await page.locator('.ai-recent-item').count(), 1);
  await page.locator('.ai-assistant-tabs a').nth(1).click();
  await page.locator('[data-save-ai]').waitFor();
  assert.equal(await page.locator('.ai-recent-item').count(), 1);
  for (const viewport of [{ width: 1100, height: 720 }, { width: 720, height: 1100 }]) {
   await page.setViewportSize(viewport);
   assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Tablet layout overflows');
  }
  await page.goto(base + '/student/workspace.html');
  await page.locator('.ai-resource summary').click();
  assert((await page.locator('.ai-resource').innerText()).includes('本组决定比较两种海报构图。'));
  assert.deepEqual(pageErrors, []);
  console.log('PASS: assistant switching, independent history, question handoff, edited resource save, tablet layout');
 } finally {
  await browser?.close();
  server.stdin.end();
 }
})().catch(error => { console.error(error); process.exitCode = 1; });
