/* Real HTTP/SQLite/browser regression for cross-device workflow and uploads. */
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {spawn}=require('node:child_process'),{once}=require('node:events'),{chromium}=require('playwright');
const root=path.resolve(__dirname,'..');
(async()=>{
 const temp=path.join(root,'.test-tmp');fs.mkdirSync(temp,{recursive:true});
 const child=spawn(process.env.MPT_TEST_PYTHON||'python',['-u','tests/state_ui_server.py'],{cwd:root,windowsHide:true,stdio:['pipe','pipe','pipe'],env:{...process.env,TMP:temp,TEMP:temp,DESMOS_API_KEY:'test-desmos-key'}});
 let browser,log='';child.stderr.on('data',part=>log+=part);
 try{
  const base=await new Promise((resolve,reject)=>{let output='';const timer=setTimeout(()=>reject(Error('Server startup timeout: '+log)),20000);child.stdout.on('data',part=>{output+=part;const match=output.match(/http:\/\/127\.0\.0\.1:\d+/);if(match){clearTimeout(timer);resolve(match[0])}});child.once('exit',()=>reject(Error(log)))});
  browser=await chromium.launch({headless:true,...(fs.existsSync(chromium.executablePath())?{}:{channel:'msedge'})});
  const student=await browser.newContext(),teacher=await browser.newContext();
  assert((await student.request.post(base+'/api/login',{data:{role:'student',classId:'default',groupId:1,studentCode:'9512'}})).ok());
  assert((await teacher.request.post(base+'/api/login',{data:{role:'teacher',username:'state_teacher',password:'StateTeacher#2026'}})).ok());
  const createdProject=await (await teacher.request.post(base+'/api/projects',{data:{action:'create',name:'状态测试项目'}})).json();
  const published=await teacher.request.post(base+'/api/lesson-plan/publish',{data:{plan:{title:'状态测试项目',lessons:[{title:'状态测试项目'}]},selectedLesson:1,revision:0,reviewed:true}});
  assert(published.ok(),await published.text());
  assert((await student.request.post(base+'/api/projects',{data:{action:'select',projectId:createdProject.projectId}})).ok());
  const page=await student.newPage(),errors=[];page.setDefaultTimeout(12000);page.on('pageerror',error=>errors.push(error.message));
  const getState=async request=>(await (await request.get(base+'/api/state')).json()).state;
  const putState=async(request,state)=>{const response=await request.put(base+'/api/state',{data:{state}});assert(response.ok(),await response.text());return (await response.json()).state};
  const setStage=async target=>{
   const {currentStage}=await getState(teacher.request);
   const action=currentStage<target?'advance':'rewind';
   for(let i=0;i<Math.abs(target-currentStage);i++){
    const state=await getState(teacher.request);
    const res=await teacher.request.post(base+'/api/classroom/'+action,{data:{revision:state._classRevision}});
    assert(res.ok(),await res.text());
   }
  };
  const waitPut=async action=>{const response=page.waitForResponse(item=>item.url()===base+'/api/state'&&item.request().method()==='PUT');await action();assert((await response).ok())};

  const stageOneHintResponse=await student.request.post(base+'/api/hints',{data:{action:'ask',newThread:true,done:'已经阅读项目名称和课堂材料',type:'任务理解',issue:'现在应该先做什么'}});assert(stageOneHintResponse.ok(),await stageOneHintResponse.text());const stageOneHint=await stageOneHintResponse.json();assert(stageOneHint.reply.includes('阶段1'));assert(!stageOneHint.reply.includes('阶段2'));assert(!stageOneHint.reply.includes('任务理解表'));assert((await student.request.post(base+'/api/hints',{data:{action:'resolve',threadId:stageOneHint.threadId}})).ok());await page.goto(base+'/student/stage2-understanding.html');await page.waitForURL(base+'/student/dashboard.html');

  for(const action of ['save','submit']){const response=await student.request.post(base+'/api/group/members',{data:{action,members:['甲','乙']}});assert(response.ok(),await response.text())}
  await setStage(5); // Seed work across all five stages only after they are open.
  let state=await getState(student.request);
  Object.assign(state,{preparationChecks:{goal:true,materials:true,rules:true},firstThoughts:{0:'比较价格',1:'预算限制'},questionTree:['核心问题','子问题一','子问题二'],graphConfig:{a:0,b:3,c:0,min:0,max:30,note:'边界核验'},checklist:{0:true,1:true,2:true,3:true,4:true,5:true},evidence:[{text:'预算计算',source:'小组计算',verified:true}],viewpoints:[{who:'方案A',claim:'方案甲',basis:'成本计算',risk:'样本少'},{who:'方案B',claim:'方案乙',basis:'实测数据',risk:'时间短'}],product:{audience:'同学',title:'采购建议',claim:'方案甲更稳妥',limitations:'仅适用于当前预算',evidenceValidation:'用预算计算和实测数据交叉核验',rehearsal:'预演完成',rehearsalRoles:[],rehearsalIssues:[],rehearsalChecks:[true,true,true,true],reflection:'数学工作\n提示帮助\n迁移计划'}});
  Object.assign(state.workspace??={}, {problem:'怎样购买最合适',known:'价格和预算',unknown:'采购数量',constraints:'总价不超过90',variables:'x为数量',relation:'总价=3x',model:'3x≤90'});
  state=await putState(student.request,state);assert.equal(state.versions.length,1);
  state.workspace.model='优惠后总价=2.5x';state=await putState(student.request,state);assert.equal(state.versions.length,2);
  assert.deepEqual(state.stageTaskStatus,Array.from({length:5},()=>[true,true,true,true]));

  await setStage(3);await page.goto(base+'/student/stage3.html');
  await page.route('**/api/stages/submit',route=>route.fulfill({status:500,contentType:'application/json',body:'{"error":"测试提交失败"}'}));
  await page.locator('#submitStage').click();await page.waitForFunction(()=>document.querySelector('.toast').textContent.includes('提交失败'));
  assert.equal((await getState(student.request)).stageSubmitted[3],false);await page.unroute('**/api/stages/submit');
  const submitted=page.waitForResponse(item=>item.url()===base+'/api/stages/submit'&&item.request().method()==='POST');await page.locator('#submitStage').click();assert((await submitted).ok());
  await page.waitForFunction(()=>document.querySelector('#submitStage').textContent==='已提交阶段产出');
  let overview=await getState(teacher.request);assert(overview.groups[0].currentSubmitted);assert.equal(overview.groups[0].submitted,1);

  await setStage(4);await page.goto(base+'/student/stage3-compare.html?stage=4');
  await page.getByRole('heading',{name:'协作探究 · 比较两种方案'}).waitFor();
  await page.route('**/api/ai/compare',route=>{
   assert.equal(route.request().postDataJSON().stage,4);
   return route.fulfill({json:{answer:'先核对样本范围，再比较预算边界。',model:'test'}});
  });
  await page.locator('#aiCompareNew').click();await page.locator('#compareReply').filter({hasText:'先核对样本范围'}).waitFor();await page.unroute('**/api/ai/compare');
  await page.goto(base+'/student/stage4-discussion.html');await page.locator('#discussionMember').waitFor();
  assert.deepEqual(await page.locator('#discussionMember option').allTextContents(),['甲','乙']);
  await page.locator('#discussionMember').selectOption({label:'乙'});await page.locator('#discussionClaim').fill('我质疑的是样本量；我的依据是只有两次测量。');await waitPut(()=>page.locator('#saveDiscussion').click());
  assert(page.url().endsWith('/student/stage4-discussion.html'));
  const discussion=page.locator('article.task').filter({hasText:'我质疑的是样本量'});await discussion.waitFor();
  assert((await discussion.boundingBox()).width>300);assert.equal(await discussion.locator('b').textContent(),'乙');

  await page.goto(base+'/student/stage4-evidence.html');
  const image=await page.evaluate(()=>{const canvas=document.createElement('canvas');canvas.width=2400;canvas.height=1800;const context=canvas.getContext('2d'),data=context.createImageData(canvas.width,canvas.height);let seed=123456789;for(let i=0;i<data.data.length;i+=4){seed^=seed<<13;seed^=seed>>>17;seed^=seed<<5;data.data[i]=seed&255;data.data[i+1]=(seed>>>8)&255;data.data[i+2]=(seed>>>16)&255;data.data[i+3]=255}context.putImageData(data,0,0);return canvas.toDataURL('image/png').split(',')[1]});
  const buffer=Buffer.from(image,'base64');
  for(const name of ['photo-one.png','photo-two.png']){
   await page.locator('#newRecord').click();
   await page.locator('#recordFile').setInputFiles({name,mimeType:'image/png',buffer});
   await waitPut(()=>page.locator('#saveRecord').click());await page.locator('#saveRecord').waitFor({state:'detached'});
  }
  state=await getState(student.request);const uploaded=state.evidence.slice(-2);assert.equal(uploaded.length,2);assert(uploaded.every(item=>item.file.size<buffer.length));assert(uploaded.every(item=>item.file.name.endsWith('.jpg')));
  const teacherHelp=await student.request.post(base+'/api/hints',{data:{action:'teacher',newThread:true,type:'证据核验',issue:'不知道该核对哪一项数据'}});
  assert(teacherHelp.ok(),await teacherHelp.text());const helpThreadId=(await teacherHelp.json()).threadId;
  const inbox=await teacher.newPage();await inbox.goto(base+'/teacher/queue.html');
  await inbox.locator('[data-help-response]').first().click();
  await inbox.locator('#responseHandling').selectOption('handled');
  await inbox.locator('#responseText').fill('请核对预算总额和采购数量。');
  await inbox.locator('#saveResponse').click();await inbox.locator('#saveResponse').waitFor({state:'detached'});
  await inbox.locator('[data-help-response]').first().click();
  assert.equal(await inbox.locator('#responseHandling').inputValue(),'handled');await inbox.close();
  const otherHelp=await student.request.post(base+'/api/hints',{data:{action:'ask',newThread:true,done:'已列出价格',type:'任务理解',issue:'检查单位'}});
  assert(otherHelp.ok(),await otherHelp.text());const otherId=(await otherHelp.json()).threadId;
  await page.goto(base+'/student/help.html?new');await page.locator('#helpDone').waitFor();
  assert.equal(await page.locator('#helpResolved').count(),0);
  await page.goto(base+'/student/help.html?thread='+helpThreadId);
  await page.locator('.help-conversation').filter({hasText:'请核对预算总额'}).waitFor();
  const closed=page.waitForResponse(r=>r.url().endsWith('/api/classroom/help-feedback'));
  await page.locator('#helpResolved').click();assert((await closed).ok());
  state=await getState(student.request);
  assert.equal(state.helpThreads.find(t=>t.id===helpThreadId).status,'resolved');
  assert.equal(state.activeHelpThread.id,otherId);

  await page.route('https://www.desmos.com/api/v1.12/calculator.js**',route=>route.fulfill({status:200,contentType:'application/javascript',body:`{const shot='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M/wHwAF/gL+3YQ3WQAAAABJRU5ErkJggg==';const create=tool=>(element)=>{element.dataset.initiallyEmpty=String(!element.firstElementChild);element.dataset.mockTool=tool;element.append(Object.assign(document.createElement('div'),{className:'dcg-calculator-api-container'}));let state={expressions:{list:[{id:'1',latex:'y=x'}]}};return{getState:()=>state,setState:value=>{state=value;window.__restoredDesmos=true},updateSettings:settings=>{element.dataset.mockLanguage=settings.language},screenshot:()=>shot,destroy:()=>element.replaceChildren()}};window.Desmos={enabledFeatures:{GraphingCalculator:true,ScientificCalculator:true,FourFunctionCalculator:true,GeometryCalculator:true,Calculator3D:true},GraphingCalculator:create('graph'),ScientificCalculator:create('scientific'),FourFunctionCalculator:create('four'),Geometry:create('geometry'),Calculator3D:create('threeD')}};`}));
  async function verifyTools(){
   await page.locator('#desmosCalculator[data-desmos-ready="true"]').waitFor();
   assert.equal(await page.locator('button[data-desmos-tool]').count(),5);
   for(const tool of ['scientific','four','geometry','threeD','graph']){
    const button=page.locator('button[data-desmos-tool="'+tool+'"]');
    if(!await button.isVisible())await page.locator('.desmos-tool-switch summary').click();
    await button.click();
    await page.locator('#desmosCalculator[data-desmos-ready="true"][data-mock-tool="'+tool+'"]').waitFor();
   }
   assert.equal(await page.locator('#desmosCalculator').getAttribute('data-mock-language'),'zh-CN');
  }
  await page.goto(base+'/student/stage3-graph.html');await page.locator('#desmosCalculator[data-desmos-ready="true"]').waitFor();assert.equal(await page.locator('h1').textContent(),'用算式、图或表完成表示并检查');assert.equal(await page.title(),'模型表征与检验 · 迈谱 Maple');await verifyTools();
  await page.locator('#mathNote').fill('用交点检验预算边界，并核对定义域。');await waitPut(()=>page.locator('#saveMathTool').click());state=await getState(student.request);assert(state.mathTools.states.graph);assert.equal(state.mathTools.note,'用交点检验预算边界，并核对定义域。');assert.equal(state.mathTools.screenshots.length,1);await page.getByText('预览',{exact:true}).click();await page.locator('.math-shot-preview').waitFor();await page.locator('[data-close]').click();
  const mathStateBefore=await getState(student.request);await page.goto(base+'/student/math-tools.html');await verifyTools();await page.locator('#captureMathLab').click();await page.getByText('当前工具截图已保存',{exact:true}).waitFor();assert.equal(await page.locator('.math-shot').count(),1);assert.equal(await page.locator('#scientificExpression,#mathLearningFrame,#mathCalculatorImage,[data-math-lab-save],#mathProjectReference,.math-model-tool').count(),0);const sdkUrl=await page.locator('script[src*="desmos.com/api/v1.12/calculator.js"]').getAttribute('src');assert(sdkUrl.includes('apiKey=test-desmos-key'));assert(sdkUrl.includes('lang=zh-CN'));
  const mathStateAfter=await getState(student.request);assert.deepEqual(mathStateAfter.workspace,mathStateBefore.workspace);assert.deepEqual(mathStateAfter.evidence,mathStateBefore.evidence);
  await page.unroute('https://www.desmos.com/api/v1.12/calculator.js**');await page.route('https://www.desmos.com/api/v1.12/calculator.js**',route=>route.fulfill({status:200,contentType:'application/javascript',body:'window.Desmos={enabledFeatures:{GraphingCalculator:false},GraphingCalculator:()=>{}};'}));await page.goto(base+'/student/math-tools.html');await page.getByText('数学工具暂时不可用',{exact:true}).waitFor();assert.equal(await page.locator('.desmos-status.error').count(),1);

  await setStage(5);await page.goto(base+'/student/stage5-product.html');await page.locator('[data-p="evidenceValidation"]').waitFor();assert.equal(await page.locator('[data-w="problem"]').count(),1);assert.equal(await page.locator('[data-w="model"]').count(),1);await page.locator('[data-p="title"]').fill('更新后的成果');await waitPut(()=>page.locator('#saveProduct').click());assert(page.url().endsWith('/student/stage5-product.html'));assert.equal((await getState(student.request)).product.title,'更新后的成果');
  await page.goto(base+'/student/stage5-rehearsal.html');await page.locator('[data-rehearsal-role]').first().waitFor();assert.equal(await page.locator('[data-rehearsal-role]').count(),2);assert.equal(await page.locator('#issueTime').count(),0);const rehearsalColumns=await page.locator('.rehearsal-layout>.card').evaluateAll(cards=>cards.slice(0,2).map(card=>card.getBoundingClientRect().height));assert(Math.abs(rehearsalColumns[0]-rehearsalColumns[1])<1);await page.locator('[data-rehearsal-role="0"]').fill('介绍问题与模型');await page.locator('#issueProblem').fill('统计图缺少单位');await page.locator('#issueSolution').fill('补充单位并复核数据');await waitPut(()=>page.locator('#addRehearsalIssue').click());await page.waitForFunction(()=>document.body.textContent.includes('统计图缺少单位'));
  state=await getState(student.request);assert.equal(state.product.rehearsalIssues.length,1);assert(state.product.rehearsalIssues[0].time.includes('T'));
  const stage5Submit=await student.request.post(base+'/api/stages/submit',{data:{stage:5}});assert(stage5Submit.ok(),await stage5Submit.text());state=await getState(student.request);assert.equal(state.stageSubmitted[5],true);const lockedTitle=state.product.title;
  await page.goto(base+'/student/stage5-product.html');await page.locator('[data-p="title"][readonly]').waitFor();const staleDraftKey=await page.evaluate(async()=>{
   const session=await (await fetch('/api/session')).json();
   const key=['mpt:draft:v3',session.teacherId||session.role,session.projectId,session.groupId,location.pathname].join(':');
   localStorage.setItem(key,JSON.stringify({time:Date.now(),fields:[{key:'{"p":"title"}:0',value:'第二名学生复测修改'}]}));return key;
  });await page.reload();await page.locator('[data-p="title"][readonly]').waitFor();assert.equal(await page.locator('[data-p="title"]').inputValue(),lockedTitle);assert.equal(await page.locator('#saveProduct').count(),0);assert.equal(await page.evaluate(key=>localStorage.getItem(key),staleDraftKey),null);
  const illegalState=structuredClone(state);illegalState.product.title='第二名学生复测修改';const illegalSave=await student.request.put(base+'/api/state',{data:{state:illegalState}});assert.equal(illegalSave.status(),409);assert.equal((await getState(student.request)).product.title,lockedTitle);
  await page.goto(base+'/student/workspace.html');assert.equal(await page.locator('.tabs a[href="history.html"]').count(),0);
  await page.goto(base+'/student/history.html');await page.locator('#historyRows').waitFor();await page.locator('.version-compare').waitFor();
  await page.goto(base+'/student/math-visualizations.html');await page.locator('.math-viz-frame').waitFor();const vizFrame=page.frameLocator('.math-viz-frame');await vizFrame.locator('#countBadge').waitFor();assert.equal(await vizFrame.locator('#countBadge').textContent(),'推荐5个');assert.equal(await page.locator('.math-viz-credit').count(),0);await vizFrame.frameLocator('.thumb iframe').first().locator('h1').waitFor();await vizFrame.locator('#moreTools').click();assert.equal(await vizFrame.locator('#countBadge').textContent(),'127个工具');
  await vizFrame.locator('[data-view="sidebar"]').click();await vizFrame.getByText('合并同类项归类器',{exact:true}).click();const combineFrame=vizFrame.frameLocator('#previewFrame');await combineFrame.locator('h1').waitFor();let term=combineFrame.locator('.terms-pool .term-card').first(),termData=JSON.parse(decodeURIComponent(await term.getAttribute('data-term')));await term.evaluate((card,type)=>{const target=document.querySelector(`[data-bucket-type="${CSS.escape(type)}"]`),transfer=new DataTransfer(),event=name=>new DragEvent(name,{bubbles:true,cancelable:true,dataTransfer:transfer});card.dispatchEvent(event('dragstart'));target.dispatchEvent(event('dragover'));target.dispatchEvent(event('drop'))},termData.type);await combineFrame.locator(`[data-bucket-type="${termData.type}"] .bucket-terms`).getByText(termData.text,{exact:true}).waitFor();
  await combineFrame.getByText('重新归类',{exact:true}).click();term=combineFrame.locator('.terms-pool .term-card').first();termData=JSON.parse(decodeURIComponent(await term.getAttribute('data-term')));await term.evaluate((card,type)=>{const target=document.querySelector(`[data-bucket-type="${CSS.escape(type)}"]`),start=card.getBoundingClientRect(),end=target.getBoundingClientRect(),event=(name,x,y)=>new PointerEvent(name,{bubbles:true,cancelable:true,pointerId:7,pointerType:'touch',clientX:x,clientY:y});card.setPointerCapture=()=>{};card.dispatchEvent(event('pointerdown',start.x+start.width/2,start.y+start.height/2));document.body.dispatchEvent(event('pointermove',end.x+end.width/2,end.y+end.height/2));document.body.dispatchEvent(event('pointerup',end.x+end.width/2,end.y+end.height/2))},termData.type);await combineFrame.locator(`[data-bucket-type="${termData.type}"] .bucket-terms`).getByText(termData.text,{exact:true}).waitFor();

  for(const viewport of [{width:390,height:844},{width:820,height:1180}]){await page.setViewportSize(viewport);for(const file of ['stage4-evidence.html','math-tools.html','math-visualizations.html','stage5-rehearsal.html']){await page.goto(base+'/student/'+file);await page.locator('.main').waitFor();assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+2),`${file} overflows at ${viewport.width}px`)}}
  await page.setViewportSize({width:1440,height:900});
  await page.goto(base+'/?current');await page.getByText('选择项目',{exact:true}).waitFor();await page.locator('[data-project-id]').filter({hasText:'状态测试项目'}).waitFor();const teacherPortal=await teacher.newPage();await teacherPortal.goto(base+'/?current');await teacherPortal.getByText('选择项目',{exact:true}).waitFor();await teacherPortal.close();
  for(const [role,context] of [['student',student],['teacher',teacher]]){const audit=await context.newPage();audit.on('pageerror',error=>errors.push(error.message));for(const file of fs.readdirSync(path.join(root,role)).filter(name=>name.endsWith('.html'))){await audit.goto(base+'/'+role+'/'+file);await audit.waitForFunction(()=>document.querySelector('#root')?.innerHTML.length>0);assert.equal(await audit.getByText('平台暂时不可用',{exact:true}).count(),0,role+'/'+file)}await audit.close()}
  assert.deepEqual(errors,[]);console.log('PASS: atomic teacher sync, stage 4 context, speaker records, no save redirects, compressed multi-photo upload, independent math tools, rehearsal records, process review, phone/tablet layout');
 }finally{if(browser)await browser.close();const exited=once(child,'exit');child.stdin.end();await exited}
})().catch(error=>{console.error(error);process.exitCode=1});
