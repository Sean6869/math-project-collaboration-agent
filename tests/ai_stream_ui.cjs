const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { chromium } = require('playwright');

(async () => {
 const server = spawn(process.env.TEST_PYTHON, ['tests/classroom_ui_server.py', '--stream-ui']);
 let browser, log = '';
 server.stderr.on('data', data => log += data);
 try {
  const base = await new Promise((resolve, reject) => {
   server.stdout.on('data', data => { if (String(data).startsWith('http://')) resolve(String(data).trim()); });
   server.on('exit', code => reject(Error(`Server exited ${code}: ${log}`)));
  });
  browser = await chromium.launch({ headless: true, channel: 'msedge' });
  const context = await browser.newContext();
  await context.request.post(base + '/api/login', { data: { role: 'student', classId: 'default', groupId: 1, studentCode: '9512' } });
  const page = await context.newPage(), errors = [];
  page.on('pageerror', error => errors.push(error.message));
  // A terminal event is delivered successfully, but reading beyond it fails.
  await page.addInitScript(() => {
   const fetch = window.fetch.bind(window);
   window.fetch = async (...args) => {
    const response = await fetch(...args);
    if (!String(args[0]).endsWith('/api/ai/chat/stream') || !response.ok) return response;
    const text = await response.text();
    window.streamReads = 0;
    return new Response(new ReadableStream({
     pull(controller) {
      if (++window.streamReads === 1) controller.enqueue(new TextEncoder().encode(text));
      else controller.error(new TypeError('network error'));
     }
    }, { highWaterMark: 0 }), { headers: { 'Content-Type': 'text/event-stream' } });
   };
  });
  let blockState = false, extraReads = 0;
  page.on('request', request => { if (request.url().endsWith('/api/ai/chat/stream')) blockState = true; });
  await page.route('**/api/state', route => {
   if (blockState) { extraReads++; return route.abort('failed'); }
   return route.continue();
  });
  for (const suffix of ['', '?assistant=interdisciplinary']) {
   blockState = false;
   await page.goto(base + '/student/ai.html' + suffix);
   await page.locator('#aiPrompt').fill('帮我理解这个任务');
   await page.locator('#sendAi').click();
   await page.locator('[data-save-ai]').waitFor({ timeout: 4000 });
   assert((await page.locator('.ai-message.assistant').innerText()).includes('先核对数量与单位。'));
   assert.equal(await page.evaluate(() => window.streamReads), 1);
   assert.equal(extraReads, 0, 'Saved replies must not depend on a second state request');
   assert.equal(await page.locator('.ai-recent-item').count(), 1);
   blockState = false;
   await page.reload();
   await page.locator('[data-save-ai]').waitFor();
   assert.equal(await page.locator('.ai-message.assistant').count(), 1);
  }
  // Old stored image URLs cannot turn into executable or external links.
  const legacy = (await (await context.request.get(base + '/api/state')).json()).state;
  const math = legacy.freeAi.conversations.find(item => item.assistant === 'math');
  math.messages.push({role: 'assistant', kind: 'image', content: '旧图片',
   file: {id: 'legacyimage', url: 'javascript:window.unsafeImageLink=true'}});
  const legacyState = route => route.fulfill({contentType: 'application/json', body: JSON.stringify({state: legacy})});
  await page.route('**/api/state', legacyState);
  await page.goto(base + '/student/ai.html?conversation=' + encodeURIComponent(math.id));
  assert.equal(await page.locator('.ai-generated-image img').getAttribute('src'), '/api/ai/files/legacyimage');
  assert.equal(await page.locator('.ai-generated-image a').getAttribute('href'), '/api/ai/files/legacyimage');
  await page.unroute('**/api/state', legacyState);
  // Genuine provider errors stay visible and preserve the user's question.
  await page.route('**/api/ai/chat/stream', route => route.fulfill({
   contentType: 'text/event-stream', body: 'data: {"type":"error","message":"服务暂时不可用"}\n\n'
  }));
  await page.locator('#aiPrompt').fill('保留这个问题');
  await page.locator('#sendAi').click();
  await page.waitForFunction(() => !document.querySelector('#sendAi').disabled);
  assert.equal(await page.locator('.toast').innerText(), '服务暂时不可用');
  assert.equal(await page.locator('#aiPrompt').inputValue(), '保留这个问题');
  const state = (await (await context.request.get(base + '/api/state')).json()).state;
  assert.equal(state.freeAi.usage, 2);
  assert.deepEqual(errors, []);
  console.log('PASS: both assistants finish before socket close, need no extra state read, persist once and preserve real errors');
 } finally {
  await browser?.close();
  server.stdin.end();
 }
})().catch(error => { console.error(error); process.exitCode = 1; });
