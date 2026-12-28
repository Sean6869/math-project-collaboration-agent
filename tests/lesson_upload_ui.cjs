const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),{spawn}=require('node:child_process');
const {chromium}=require('playwright');
(async()=>{
 const root=path.resolve(__dirname,'..'),server=spawn(process.env.TEST_PYTHON||'python',['tests/classroom_ui_server.py'],{cwd:root,stdio:['pipe','pipe','pipe']});
 let errors='',browser;server.stderr.on('data',data=>errors+=data);
 const base=await new Promise((resolve,reject)=>{server.stdout.on('data',data=>{const match=String(data).match(/http:\/\/127\.0\.0\.1:\d+/);if(match)resolve(match[0])});server.on('exit',code=>reject(Error(`server ${code}: ${errors}`)))});
 try{
  browser=await chromium.launch({headless:true,...(fs.existsSync(chromium.executablePath())?{}:{channel:'msedge'})});
  const context=await browser.newContext(),page=await context.newPage();
  page.setDefaultTimeout(8000);
  assert((await context.request.post(base+'/api/login',{data:{role:'teacher',username:'ui_teacher',password:'ClassroomTeacher#2026'}})).ok());
  await page.goto(base+'/teacher/project.html');
  // Send 11 documents through a proxy with a smaller request limit than the application.
  const files=Array.from({length:11},(_,i)=>({name:'材料'+i+'.pdf',mimeType:'application/pdf',buffer:Buffer.alloc(i===3?1100000:128,i)}));
  const picker=page.locator('#resourceFile'),upload=page.locator('#resourceUpload'),rows=page.locator('#resourceList [data-resource]');
  await picker.setInputFiles(files);
  for(const width of [390,768,1100,1440]){
   await page.setViewportSize({width,height:900});
   const sizes=await page.locator('#resourceSource .file-upload-actions .btn').evaluateAll(buttons=>buttons.map(el=>[el.offsetWidth,el.offsetHeight]));
   assert.equal(sizes.length,3);assert(sizes.every(([w,h])=>w===sizes[0][0]&&h===sizes[0][1]&&h<=48),JSON.stringify({width,sizes}));
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
  }
  const firstRequest=page.waitForRequest('**/api/lesson-plan/resources');
  let rejected=0,interrupt=false;
  await page.route('**/api/lesson-plan/resources',route=>{
   if(route.request().postDataBuffer().length>400*1024){rejected++;return route.fulfill({status:413,body:'too large'})}
   if(interrupt&&route.request().postDataJSON().name==='材料1.pdf')return route.fulfill({status:503,body:'busy'});
   return route.continue();
  });
  await upload.click();await firstRequest;
  assert(await page.locator('#saveProject').isDisabled());
  await page.waitForSelector('#resourceUpload:enabled');assert(await page.locator('#saveProject').isEnabled());
  assert(rejected>0);assert.equal(await rows.count(),11);
  const id=await page.getByRole('checkbox',{name:'随本课时发布 材料3.pdf'}).getAttribute('data-resource');
  const download=await context.request.get(base+'/api/lesson-plan/material?id='+id);
  assert((await download.body()).equals(files[3].buffer));
  assert.equal(await page.locator('[data-camera-for="resourceFile"] [role="status"]').textContent(),'');
  interrupt=true;await picker.setInputFiles(files.slice(0,3));await upload.click();await page.waitForSelector('#resourceUpload:enabled');
  assert.equal(await rows.count(),12);assert.equal(await picker.evaluate(el=>el.files.length),2);
  interrupt=false;await upload.click();await page.waitForSelector('#resourceUpload:enabled');assert.equal(await rows.count(),14);
  // Native camera capture appends to the selected document.
  await page.evaluate(()=>Object.defineProperty(navigator,'mediaDevices',{value:undefined}));
  await picker.setInputFiles(files[0]);
  const choosing=page.waitForEvent('filechooser');
  await page.locator('#resourceSource [data-open-camera]').click();
  const camera=await choosing;
  assert.equal(await camera.element().getAttribute('capture'),'environment');
  const pixel=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=','base64');
  await camera.setFiles({name:'随拍.png',mimeType:'image/png',buffer:pixel});
  await upload.click();await page.waitForSelector('#resourceUpload:enabled');
  assert.equal(await rows.count(),16);
  // The server saved the publication but its response never reached the page.
  await page.route('**/api/lesson-plan/publish',async route=>{
   const response=await route.fetch();assert(response.ok());await route.abort('failed');
  });
  await page.locator('#saveProject').click();await page.locator('#planSaveStatus').filter({hasText:'已发布'}).waitFor();
  assert.equal((await (await context.request.get(base+'/api/lesson-plan')).json()).published.supportResources.length,16);
  // A competing tab saved the same title and period. Its revision cannot confirm our own write.
  await page.unroute('**/api/lesson-plan/publish');
  await page.route('**/api/lesson-plan/publish',async route=>{
   const body=route.request().postDataJSON();body.requestId='another-tab';
   body.plan.lessons[0].projectInfo.projectSummary='另一页面提交的内容';
   assert((await route.fetch({postData:body})).ok());await route.abort('failed');
  });
  await page.locator('#pc-projectSummary').fill('当前页面的修改');
  await page.locator('#saveProject').click();
  await page.locator('#planSaveStatus').filter({hasText:'保存失败'}).waitFor();
  assert.equal(await page.locator('#pc-projectSummary').inputValue(),'当前页面的修改');
  page.on('dialog',dialog=>dialog.accept());
  await page.goto(base+'/teacher/knowledge.html');
  const saved=page.waitForResponse(async r=>r.url().endsWith('/api/files')&&r.request().method()==='POST'&&r.status()===200);
  await page.locator('#knowledgeFile').setInputFiles({name:'教学.md',mimeType:'text/markdown',buffer:Buffer.alloc(1200000,65)});
  const knowledge=(await (await saved).json()).file;
  assert.equal(knowledge.size,1200000);
  assert.equal((await context.request.get(base+'/api/files/'+knowledge.id)).status(),200);
  console.log('PASS: 11 files, 413 recovery, byte equality, failed batch continuation, button sizing, camera and PDF');
 }finally{
  if(browser)await browser.close();
  server.stdin.end();await new Promise(resolve=>server.on('exit',resolve));
 }
})().catch(error=>{console.error(error);process.exitCode=1});
