'use strict';
// All state is in this page. Credentials, commands and review data are never persisted.
const $ = id => document.getElementById(id);
const view = $('view'), nav = $('nav'), sheet = $('sheet'), signal = $('signal');
const icons = {
  home:'M3 4h7v6H3zM14 4h7v6h-7zM3 14h7v6H3zM14 14h7v6h-7z',
  expand:'M4 10V4h6M14 4h6v6M20 14v6h-6M10 20H4v-6',
  pc:'M3 4h18v13H3zM8 21h8M12 17v4', phone:'M6 2h12v20H6zM11 18h2',
  reviews:'M2 12Q12 -3 22 12Q12 27 2 12ZM15 12A3 3 0 1 1 9 12A3 3 0 1 1 15 12',
  cloud:'M7 19a5 5 0 0 1-1-10a7 7 0 0 1 13 1a4.5 4.5 0 0 1-1 9Z',
  velo:'M3 7l9-5 9 5v10l-9 5-9-5ZM3 7l9 5 9-5M12 12v10M8 4.3l9 5',
  earnings:'M3 3v18h18M7 16v-3M12 16V9M17 16V5',
  history:'M3 10a9 9 0 1 1 1 7M3 4v6h6M12 8v5l3 2',
  scripts:'M12 4H5v16h14v-7M10 14l1-4 8-8 3 3-8 8ZM17 4l3 3',
  single:'M3 4h18v16H3ZM10 9l5 3-5 3Z',
  batch:'M3 6h15v14H3zM7 3h14v13M9 10l4 3-4 3z',
  captions:'M2 4h20v16H2ZM10 10H7v4h3M17 10h-3v4h3',
  upload:'M12 16V3M6 9l6-6 6 6M4 15v6h16v-6',
  more:'M4 11h2v2H4ZM11 11h2v2h-2ZM18 11h2v2h-2Z',
  next:'M9 5l7 7-7 7', back:'M15 5l-7 7 7 7', close:'M5 5l14 14M19 5L5 19',
  check:'M4 12l5 5L20 6', refresh:'M3 11a9 9 0 0 1 15-6l3 4m0-6v6h-6m6 4a9 9 0 0 1-15 6l-3-4m0 6v-6h6',
  bell:'M10 20q2 4 4 0M4 17h16l-2-4V9a6 6 0 1 0-12 0v4ZM12 3V2',
  pair:'M9 15l6-6M7 10l-3 3a5 5 0 0 0 7 7l3-3M10 7l3-3a5 5 0 0 1 7 7l-3 3',
  search:'M17 17l5 5M18 10a8 8 0 1 1-16 0a8 8 0 1 1 16 0'
};
function icon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns,'svg'), path = document.createElementNS(ns,'path');
  Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':'1.8',
    'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'}).forEach(([k,v])=>svg.setAttribute(k,v));
  path.setAttribute('d',icons[name] || icons.single); svg.append(path); return svg;
}
function el(tag, cls, ...children) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  for (const v of children.flat()) if (v !== null && v !== undefined && v !== false) n.append(v);
  return n;
}
const div=(cls,...v)=>el('div',cls,...v), stack=(...v)=>div('stack',...v), row=(...v)=>div('row',...v);
const text=(v,c='sub')=>el('p',c,v), title=v=>el('h2','',v), empty=v=>text(v,'blank');
const tile=(id,c='')=>el('span','tile '+c,icon(id));
function btn(label, action, cls='', glyph='') {
  const b=el('button',cls,glyph && icon(glyph),label);
  b.type='button'; b.addEventListener('click',action); return b;
}
function glyph(name, label, action) {
  const b=btn('',action,'icon',name); b.setAttribute('aria-label',label); return b;
}
function field(name, type='text') {
  const i=el('input'); i.type=type; i.placeholder=name; i.setAttribute('aria-label',name); return i;
}
function item(id,label,summary,action) {
  return btn(div('flex',el('strong','',label),summary&&el('small','',summary)),action,'item',id);
}
function optionSelect(choices, label) {
  const select=el('select'); select.setAttribute('aria-label',label);
  choices.forEach(x=>select.add(new Option(x.label,String(x.value)))); return select;
}
const pages={home:'工作台',velo:'選品',reviews:'審片',cloud:'控制台',more:'更多',earnings:'業績',history:'執行紀錄',task:'工作進度'};
const titles={scripts:'腳本生成',single:'單支影片',batch:'持續生成',captions:'字幕製作',upload:'蝦皮上架'};
const startNotes={scripts:'從雲端控制台讀取待處理商品。',single:'從待製作清單生成一支影片。',batch:'持續處理符合條件的商品，可在工作詳情中停止。',captions:'讀取已完成的影片，在電腦處理字幕。',upload:'選擇手機、數量與配樂後再確認上架。正式執行會清理所選手機的 Movies、DCIM/Camera 和舊讚，並公開發布。'};
const dataPages=['cloud','velo','earnings','reviews'];
let epoch=0, screen='login', auth=false, devices=[], email='', pc=null, state=null, online=false;
let config={}, jobId='', lastRender='', polling=false, active=null, latest=0, serial=0, noticeTimer;
let pendingRead=null, listing=null, selected=new Map(), consumed=new Set(), gis, registration;
const connected=()=>Boolean(auth && online && pc && navigator.onLine && Date.now()-latest<20000);
function notify(message='',kind='',duration=0) {
  clearTimeout(noticeTimer);
  signal.hidden=!message; signal.textContent=message; signal.className=kind;
  if(duration) noticeTimer=setTimeout(()=>notify(),duration);
}
// Review controls only live for this device session. Close before showing another dialog.
let reviewRun=null,reviewVideo=null,reviewSound={rate:1,volume:1,muted:false};
function closeReviewVideo(){
  const v=reviewVideo;if(!v)return;
  reviewVideo=null;
  v.pause();v.removeAttribute('src');v.load();
}
function dismiss() {
  reviewRun=null;closeReviewVideo();
  sheet.classList.toggle('reviewSheet',false);
  if(sheet.open)sheet.close();
  sheet.replaceChildren();
}
function leaveSheet(){
  const run=reviewRun;
  dismiss();
  if(run?.dirty&&run.n===serial&&screen==='reviews')loadData(run.start,run.query,run.filter);
}
function modal(name,...nodes) {
  dismiss();
  const head=title(name);head.id='sheet-title';
  sheet.append(div('row head',head,glyph('close','關閉',leaveSheet)),stack(...nodes));
  sheet.showModal(); sheet.scrollTop=0;
}
sheet.addEventListener('cancel',e=>{e.preventDefault();leaveSheet();});
function confirmAction(heading, explanation, action, caption='確認', risk=false) {
  modal(heading,text(explanation,'pre'),btn(caption,()=>{dismiss();action();},risk?'danger':'primary'),btn('取消',dismiss));
}
class HttpError extends Error {
  constructor(status, detail){super(detail);this.status=status;}
}
async function api(path, body, timeout=13000) {
  const ctrl=new AbortController(), timer=setTimeout(()=>ctrl.abort(),timeout);
  try {
    const headers={'X-Muse-Remote':'1'};
    if(body)headers['Content-Type']='application/json';
    const res=await fetch('/api/remote/'+path,{method:body?'POST':'GET',body:body?JSON.stringify(body):undefined,
      headers,cache:'no-store',credentials:'same-origin',redirect:'error',signal:ctrl.signal});
    const data=await res.json().catch(()=>null);
    if(!res.ok)throw new HttpError(res.status,typeof data?.detail==='string'?data.detail:'暫時無法完成，請再確認連線。');
    if(!data)throw new Error();
    return data;
  } finally {clearTimeout(timer);}
}
function clearSession() {
  closeProjection();
  epoch++; serial++; auth=false; online=false; devices=[]; email=''; state=pc=listing=active=pendingRead=null;
  selected.clear(); consumed.clear(); expectedPlan=''; latest=0; lastRender=''; screen='login';
  updateCadence();
  nav.hidden=true; $('device').replaceChildren(); dismiss(); view.replaceChildren(); notify();
}
function expired(error) {
  if(error?.status!==401)return false;
  clearSession(); loginView(); notify('登入已過期，請重新登入。','warn'); return true;
}
const message=e=>e instanceof HttpError?e.message:'連線未完成，請檢查網路。';
const seenAt=t=>t?new Date(t*1000).toLocaleTimeString('zh-TW',{hour:'2-digit',minute:'2-digit',hour12:false}):'';
function deviceButton() {
  const b=btn(pc?(connected()?'已連線':'未連線'):'選擇電腦',chooseDevice,'pill '+(connected()?'ok':'warn'),'pc');
  $('device').replaceChildren(b);
}
function googleButton() {
  const holder=div('');holder.id='google';
  if(!gis)gis=new Promise((resolve,reject)=>{
    const s=el('script');s.src='https://accounts.google.com/gsi/client';s.async=true;
    s.onload=resolve;s.onerror=reject;document.head.append(s);
  });
  const token=epoch;
  gis.then(()=>{
    if(token!==epoch||!holder.isConnected)return;
    const id=window.google.accounts.id;
    id.initialize({client_id:config.client_id,auto_select:false,callback:r=>{
      if(epoch===token && !auth && r.credential)login({credential:r.credential});
    }});
    id.renderButton(holder,{theme:'filled_black',size:'large',shape:'pill',text:'signin_with',locale:'zh_TW',width:Math.min(320,holder.clientWidth)});
  }).catch(()=>{holder.replaceChildren(text('Google 登入暫時無法載入，仍可使用配對碼。'));});
  return holder;
}
function loginView() {
  const code=field('請輸入 10 位配對碼','text');
  code.className='code'; code.inputMode='numeric';code.autocomplete='one-time-code';code.maxLength=22;
  const submit=btn('連接電腦',()=>{},'primary','pair');submit.type='submit';
  const form=el('form','panel stack',title('電腦配對碼'),
    text('在電腦工作台點「手機遠端」→「開啟遠端並取得配對碼」。代碼限用一次，5 分鐘內有效。'),code,submit);
  form.onsubmit=e=>{
    e.preventDefault();const value=code.value.replace(/[\s-]/g,'');
    if(!/^\d{10}$/.test(value)){notify('請輸入電腦顯示的 10 位數字。','warn');code.focus();return;}
    code.value='';login({code:value});
  };
  const art=el('img','motion');art.src='/mobile/motion.svg';art.alt='';
  const google=config.client_id;
  view.replaceChildren(div('login stack',art,el('h1','','行動工作台'),text('從手機安排製片、審片，掌握每台電腦的進度。'),
    google&&googleButton(),google&&div('separator','或使用配對碼'),form,
    text('電腦工作台需保持開啟。離線時不會排程或補送指令。','muted'),btn('加入 iPhone 主畫面',installGuide,'ghost','phone')));
}
let signingIn=false;
async function login(payload) {
  if(signingIn)return;
  if(!navigator.onLine){notify('請先連上網路。','warn');return;}
  signingIn=true;const token=epoch;
  try {
    notify('正在確認登入…');
    await api('login',payload);
    if(epoch!==token)return;
    await enter();
  }catch(e){if(epoch===token)notify(message(e),'warn');}
  finally {signingIn=false;}
}
async function logout() {
  if(active){notify('請先等目前的操作回覆。','warn');return;}
  if(projection)endProjection();
  try {
    await api('logout',{});
    window.google?.accounts?.id?.disableAutoSelect();clearSession();loginView();
  }catch(e){if(!expired(e))notify('登出尚未確認，請連線後重新登出。','warn');}
}
async function enter() {
  const token=epoch;
  const d=await api('devices');if(token!==epoch)return;
  clearSession(); auth=true; devices=d.devices||[];email=d.email||'';
  pick(devices.find(x=>x.online)||devices[0]||null);
}
function pick(device) {
  epoch++;serial++;dismiss();reviewSound={rate:1,volume:1,muted:false};pc=device;state=null;online=false;latest=0;active=null;selected.clear();consumed.clear();expectedPlan='';
  notify();deviceButton();go('home');if(pc)poll();
}
async function chooseDevice() {
  if(active){notify('正在等待電腦確認，請稍候。','warn');return;}
  const token=epoch;
  modal('選擇電腦',text('正在更新裝置清單…'));
  try {
    const d=await api('devices');if(token!==epoch||!sheet.open)return;
    devices=d.devices||[];
    modal('選擇電腦',text(d.email||'目前以配對碼連線'),
      devices.length?devices.map(x=>btn(div('flex',el('strong','',x.name),el('small','',x.online?'在線':'離線'+(x.seen?' · 最後連線 '+seenAt(x.seen):''))),
        ()=>pick(x),'item'+(x.id===pc?.id?' selected':''),x.id===pc?.id?'check':'pc')):empty('請在電腦工作台開啟「手機遠端」。'),
      btn('登出',()=>{dismiss();requestLogout();},'ghost'));
  }catch(e){if(token===epoch&&!expired(e)){dismiss();notify(message(e),'warn');}}
}
function requestLogout(){confirmAction('登出行動工作台','這台手機會停止查看工作進度。電腦上的任務會繼續。',logout,'登出');}
async function boot() {
  try {config=await api('config');await enter();}
  catch(e){
    if(e.status===401){clearSession();loginView();}
    else view.replaceChildren(stack(empty('無法連線到工作台。請確認網路後再試。'),btn('重新連線',boot,'primary','refresh')));
  }
}

function networkLost() {
  if(!auth)return;
  online=false;latest=0; deviceButton();
  if(!active)notify('目前無法連線。已保留上次進度，離線不會送出操作。','warn');
  renderState();
}
async function poll() {
  if(!auth||!pc||document.hidden||polling)return;
  if(!navigator.onLine){networkLost();return;}
  const token=epoch;
  polling=true;
  try {
    const next=await api('state/'+encodeURIComponent(pc.id),undefined,9500);
    if(token!==epoch)return;
    const recovered=!online && next.online;
    online=next.online===true;
    latest=Date.now();
    if(next.state)state=next.state;
    pc.seen=next.seen;pc.online=online;
    if(recovered&&!active&&signal.textContent.startsWith('目前無法連線'))notify();
    deviceButton(); renderState();
  }catch(e){
    if(token!==epoch||expired(e))return;
    if([403,404].includes(e.status)){pick(null);notify('這台電腦已解除連線，請重新選擇或配對。','warn');}
    else networkLost();
  }finally {polling=false;}
}
// POST only once. On a lost response, query this exact ID, never create a replacement.
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const uuid=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),(x,i)=>
  (i===6?(x&15)|64:i===8?(x&63)|128:x).toString(16).padStart(2,'0')).join('');
const readOnly=action=>dataPages.includes(action);
function canSend(){
  if(active){notify('正在等候電腦回覆，請稍候。','warn');return false;}
  if(!connected()){notify('請確認電腦在線。未送出或排程任何操作。','warn',6500);poll();return false;}
  return true;
}
async function command(action,args) {
  if(!canSend())return;
  const id=uuid(), token=epoch, start=Date.now(), isRead=readOnly(action)||action==='produce_list';
  active=id;
  let completed=false;
  notify(isRead?'正在向電腦讀取資料…':'正在送出操作…');
  try {
    try {await api('command',{device:pc.id,id,action,args});}
    catch(e) {
      if(token!==epoch||expired(e))return;
      if(e.status && e.status<500){notify(message(e),'warn');return;}
      notify('尚未收到回覆，正在查詢原操作，不會重送。','warn');
    }
    while(token===epoch && Date.now()-start<110000){
      await sleep(Date.now()-start<9000?1100:2800);
      if(token!==epoch)return;
      const remaining=110000-(Date.now()-start);
      if(remaining<=0)break;
      let reply;
      try {reply=await api('result/'+id,undefined,Math.min(13000,remaining));}
      catch(e){
        if(token!==epoch||expired(e))return;
        if(!navigator.onLine || e.status===403)break;
        if(e.status===404&&Date.now()-start>30000)break;
        continue;
      }
      if(token!==epoch)return;
      if(reply.status==='done' && reply.result) {
        const r=reply.result;
        if(!r.ok){notify(r.message||'電腦未完成操作，請核對目前進度。','warn');return;}
        completed=true;
        notify(isRead?'':(r.message||'電腦已回應，請查看最新進度。'),'good',5000);
        return r;
      }
      if(reply.status==='expired'||reply.status==='unknown')break;
      notify(reply.status==='claimed'?'電腦已接收，等待處理回覆…':'等待電腦接收…');
    }
    if(token===epoch)notify(isRead?'未取得資料，稍後可重新讀取。':'尚未確認操作結果，請先查看電腦進度。系統不會重送。','warn');
  }finally {
    if(token===epoch&&active===id){
      active=null;
      const next=pendingRead;
      pendingRead=null;
      poll();
      // Only the last visible data page may read. Never replay the completed operation.
      if(next?.epoch===epoch && next.serial===serial && next.key===screen && readOnly(screen)){
        if(isRead||completed)loadData(next.page,next.query,next.filter);
        else view.replaceChildren(stack(empty('請先核對上方操作結果，再讀取這一頁。'),
          btn('讀取資料',()=>go(next.key),'primary')));
      }
    }
  }
}
function go(page,id='') {
  if(!auth)return;
  // A second tap must not invalidate the read whose result this page still needs.
  if(active && screen===page && readOnly(page))return;
  closeProjection();
  pendingRead=null;
  if(screen!==page||page==='velo'){selected.clear();listing=null;}
  screen=page;jobId=id;lastRender='';serial++;dismiss();scrollTo(0,0);
  updateCadence();
  nav.hidden=false;
  nav.replaceChildren(...['home','velo','reviews','cloud','more'].map(key=>{
    const b=btn(pages[key],()=>go(key),'',key);
    if(key===page || (key==='home'&&(page==='task'||page==='picker')) || (key==='more'&&['history','earnings'].includes(page)))b.setAttribute('aria-current','page');
    return b;
  }));
  if(readOnly(page))loadData();
  else if(page==='picker')loadPicker();
  else if(page==='projection')startProjection();
  else if(page==='more')more();
  else renderState();
}
const allJobs=()=>Array.isArray(state?.jobs)?state.jobs:[];
function renderState(){
  updateCadence();
  if(projection&&!connected())endProjection('電腦連線中斷，已停止投影。');
  if(!['home','task','history'].includes(screen))return;
  const job=allJobs().find(x=>x.id===jobId);
  const key=JSON.stringify([screen,connected(),screen==='task'?job:screen==='history'?state?.history:allJobs(),!!state,canPlan()]);
  if(lastRender===key)return;
  lastRender=key;
  if(screen==='home')dashboard();
  else if(screen==='history')historyPage();
  else taskPage(job);
}
// Render the same batch the PC is running. No independent counter, command or local storage.
let pollClock, pollPeriod = 0;
function updateCadence(){
  const watching = auth && pc && !document.hidden && connected() &&
    (screen==='home' || screen==='task') && allJobs().some(j=>
      j.action==='produce' && j.busy && (screen==='home' || j.id===jobId));
  const interval=watching ? 1000 : 4000;
  if(interval===pollPeriod)return;
  if(pollPeriod)clearInterval(pollClock);
  pollPeriod=interval;
  pollClock=setInterval(poll,interval);
}
function batchInfo(job){
  const p=job.production;
  return job.action==='produce' && p?.total>0 && Array.isArray(p.rows) ? p : null;
}
function batchMeter(p){
  const ratio=Math.floor(100*p.completed/p.total);
  const fill=el('span','film-fill');
  fill.style.width=ratio+'%';
  const rail=div('film-meter',fill);
  rail.setAttribute('role','progressbar');
  rail.setAttribute('aria-label','本批已完成');
  rail.setAttribute('aria-valuemin','0');
  rail.setAttribute('aria-valuemax',String(p.total));
  rail.setAttribute('aria-valuenow',String(p.completed));
  return rail;
}
function batchTone(job,p){
  return job.busy && connected() ? ' is-live' :
    !job.busy && p.completed===p.total ? ' is-done' : '';
}
function batchCard(job,p){
  const label=connected()?(needsComputer(job)?'需在電腦確認':job.status):'上次進度';
  const count=el('strong','',p.completed+' / '+p.total+' 支');
  const state=el('span','tag',el('i','dot'),label);
  return btn(div('flex',row(div('tight',icon('batch'),job.name),state),
      row(count,el('span','sub','剩餘 '+p.remaining+' 支'),icon('next')),batchMeter(p)),
    ()=>go('task',job.id),'film-mini'+batchTone(job,p));
}
function batchStats(job,p){
  const tone=batchTone(job,p);
  const pct=Math.floor(100*p.completed/p.total);
  const stat=(label,value,skin='')=>div('film-stat',el('span','',label),el('b',value?skin:'',value));
  return div('film-stats'+tone,
    row(div('tight',el('i','dot'),connected()?(needsComputer(job)?'需在電腦確認':job.status):'離線 · 上次進度'),
        el('span','film-mode',p.stages?.length===3?'全部步驟':(p.stages||[]).map(k=>filmNames[k]).join(' · '))),
    row(div('film-count',el('b','',p.completed),el('span','','/ '+p.total+' 支完成')),
        el('strong','film-percent',pct+'%')),
    batchMeter(p),
    div('film-numbers',stat('剩餘',p.remaining),stat('失敗',p.failed,'film-red'),
        stat('待核對',p.review,'warn'),stat('略過',p.skipped,'warn')));
}
const filmNames={script:'腳本',video:'影片',caption:'字幕'};
const filmLights={done:'完成',running:'進行中',failed:'失敗',pending:'待處理'};
function filmLamp(name,value){
  const kind=Object.prototype.hasOwnProperty.call(filmLights,value)?value:'pending';
  const mark=kind==='done'?icon('check'):kind==='failed'?el('b','','!'):el('i','dot');
  return div('film-light '+kind, mark, filmNames[name],el('span','film-sr',filmLights[kind]));
}
function filmPhoto(source){
  const holder=div('film-photo',icon('velo'));
  const url=secureUrl(source);
  if(!url){holder.title='沒有商品圖';return holder;}
  const image=el('img');
  image.alt='商品縮圖';
  image.decoding='async';
  image.loading='lazy';
  image.referrerPolicy='no-referrer';
  image.onerror=()=>{image.remove();holder.title='無法載入商品圖';};
  image.onload=()=>image.classList.add('ready');
  holder.append(image);
  image.src=url;
  return holder;
}
function paintFilm(holder,item,i,live,stages){
  const signature=JSON.stringify([item,live,stages]);
  if(holder._signature===signature)return;
  holder._signature=signature;
  if(!holder.firstChild || holder._image!==item.image){
    const photo=filmPhoto(item.image);
    holder._image=item.image;
    if(holder.firstChild)holder.firstChild.replaceWith(photo);
    else holder.append(photo);
  }
  const step=Object.keys(filmNames).find(k=>item[k]==='running');
  const captions={failed:'失敗',skipped:'已略過',review:'待核對',complete:'已完成'};
  const kind=Object.prototype.hasOwnProperty.call(captions,item.result)?item.result:step && live?'running':'pending';
  const label=captions[kind] || (step && live ? filmNames[step]+'製作中' : item.status || '待處理');
  const line=div('film-title',el('span','film-id',String(i+1).padStart(2,'0')),el('strong','',item.title||'未命名商品'));
  const tag=div('film-label '+kind,label,item.code && el('span','film-code',item.code));
  const info=div('film-info',line,tag);
  const lamps=div('film-lights',...Object.keys(filmNames).map(k=>
    filmLamp(k, !live && item[k]==='running'?'pending':item[k])));
  if(holder.children.length===1)holder.append(info,lamps);
  else {holder.children[1].replaceWith(info);holder.children[2].replaceWith(lamps);}
}
// Stable nodes keep scrolling, decoded images and error placeholders across polls.
// A different batch or device always starts with a new list.
function filmPage(job,p){
  let content=view.querySelector('.film-page');
  if(!content || content._batch!==job.id || content._epoch!==epoch){
    content=stack(backHeading(job.name),div('film-summary'),row(title('商品進度'),el('small','','依製片順序')),
      div('film-list'),div('film-log'));
    content.classList.add('film-page');
    content._batch=job.id;content._epoch=epoch;
    view.replaceChildren(content);
  }
  const summary=content.querySelector('.film-summary');
  const stateKey=JSON.stringify([job.busy,job.status,connected(),p.completed,p.total,p.remaining,p.failed,p.review,p.skipped,p.stages]);
  if(stateKey!==summary._key){
    summary._key=stateKey;summary.replaceChildren(batchStats(job,p));
  }
  const list=content.querySelector('.film-list');
  p.rows.forEach((item,i)=>{
    let holder=list.children[i];
    if(!holder){holder=div('film-item');list.append(holder);}
    paintFilm(holder,item,i,job.busy&&connected(),p.stages);
  });
  while(list.children.length>p.rows.length)list.lastChild.remove();
  const log=content.querySelector('.film-log');
  const logKey=JSON.stringify(job.lines);
  if(logKey!==log._key){
    log._key=logKey;
    const opened=!!log.querySelector('details[open]');
    log.replaceChildren();
    if(job.lines?.length){
      const details=el('details','panel',el('summary','','詳細執行紀錄'),div('lines',...job.lines.map(x=>text(x,'pre'))));
      details.open=opened;log.append(details);
    }
  }
}

// A plan loads the PC's products and asks for a quote. It cannot approve a charge.
const currentFilm=()=>allJobs().find(j=>j.action==='produce' && j.busy);
const canPlan=()=>state?.capabilities?.produce===true;
const needsComputer=job=>job.action==='produce' && job.busy && !job.prompt && job.status==='等待操作';
const updatePC='請先更新電腦工作台至 1.5.126';
let expectedPlan='';
function filmShortcut(){
  const live=currentFilm();
  const detail=live?(needsComputer(live)?'需在電腦確認':live.prompt?'查看費用與明細':'查看製片進度'):'腳本 → 影片 → 字幕';
  const primary=btn([tile('batch'),div('flex',el('strong','','一鍵製片'),el('small','',detail)),icon('next')],openPicker,'make-start');
  primary.disabled=!connected()||(!live&&!canPlan());
  const shortcut=id=>{
    const b=btn([tile(id),titles[id]],()=>startJob(id),id==='upload'?'make-upload':'');
    b.disabled=!connected();return b;
  };
  const tools=el('details','make-tools',el('summary','',div('tight',icon('scripts'),'分步操作'),icon('next')),
    div('shortcuts',...['scripts','single','batch','captions'].map(shortcut)));
  tools.open=!!view.querySelector('.make-tools[open]');
  return div('make-starts',div('make-buttons',primary,shortcut('upload')),
    connected()&&!canPlan()&&text(updatePC,'warn'),tools);
}
function openPicker(){
  const live=currentFilm();
  if(live){go('task',live.id);return;}
  if(!canSend())return;
  if(!canPlan()){notify(updatePC,'warn');return;}
  go('picker');
}
async function loadPicker(){
  const now=serial, token=epoch;
  const here=()=>screen==='picker' && serial===now && token===epoch;
  const heading=row(div('tight',glyph('back','返回',()=>go('home')),el('h1','','一鍵製片')),
                    el('span','make-device',pc.name));
  const again=()=>btn('重新讀取',openPicker,'soft','refresh');
  view.replaceChildren(stack(heading,empty('正在從電腦讀取 Notion 商品與製片狀態…')));
  const reply=await command('produce_list',{});
  if(!here())return;
  if(currentFilm()){go('task',currentFilm().id);return;}
  const data=reply?.data;
  if(!Array.isArray(data?.rows)||!data.rows.length){
    const msg=data?.rows?.length===0?'目前沒有可製片的商品。':signal.textContent||'未能讀取清單，請確認電腦的 Notion 連線。';
    view.replaceChildren(stack(heading,empty(msg),again()));return;
  }
  const rows=data.rows, picked=new Set(), stages=Object.keys(filmNames);
  let cursor=data.next;
  while(cursor){
    view.replaceChildren(stack(heading,empty('已讀取 '+rows.length+' 項，正在讀取其餘商品…')));
    const page=await command('produce_list',{cursor});
    if(!here())return;
    if(currentFilm()){go('task',currentFilm().id);return;}
    if(!Array.isArray(page?.data?.rows)){
      view.replaceChildren(stack(heading,empty(signal.textContent||'清單未讀完，請重新讀取。'),again()));return;
    }
    rows.push(...page.data.rows);
    cursor=page.data.next;
  }
  let split=false, duration=data.duration===8?8:15, estimating=false;
  const stageChecks=stages.map(key=>{const box=field(filmNames[key],'checkbox');box.checked=true;
    box.onchange=redraw;return box;});
  const steps=()=>stages.filter((k,i)=>!split||stageChecks[i].checked);
  const modes=div('make-segments'), durations=div('make-segments');
  const choices=div('make-steps',...stages.map((key,i)=>el('label','selectable',stageChecks[i],filmNames[key])));
  const note=text('','muted'), warning=text('Groq 額度不足時，字幕可能需要等待。可先取消勾選字幕，稍後再補。','warn');
  const options=div('panel make-options',row(el('strong','','製片模式'),modes),
    choices,row(el('strong','','新腳本片長'),durations),note,warning);
  const amount=field('前幾支','number');
  amount.inputMode='numeric';amount.min='1';amount.max=rows.length;amount.value=Math.min(5,rows.length);
  const hint=text('','warn');
  function selectFirst(){
    const n=Number(amount.value);
    if(!Number.isInteger(n)||n<1||n>rows.length){hint.hidden=false;hint.textContent='請輸入 1 至 '+rows.length+' 的整數。';amount.focus();return;}
    choose(n);
  }
  amount.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();selectFirst();}};
  const menu=div('make-bulk',div('tight',el('span','','前'),amount,el('span','','支'),btn('選取',selectFirst,'soft')),
    btn('全選',()=>choose(rows.length),'ghost'),btn('清空',()=>choose(0),'ghost'));
  const total=el('strong'), reason=el('small'), estimate=btn('查看費用',plan,'primary','next');
  const bottom=div('pricebar row make-bar',div('flex',total,reason),estimate);
  total.setAttribute('aria-live','polite');
  const list=div('film-list');
  const boxes=rows.map((r,i)=>{
    const box=field(r.title||'商品 '+(i+1),'checkbox');
    box.onchange=()=>{if(box.checked)picked.add(r.id);else picked.delete(r.id);redraw();};
    const name=div('film-title',el('span','film-id',String(i+1).padStart(2,'0')),el('strong','',r.title||'未命名商品'));
    list.append(el('label','selectable make-item',box,filmPhoto(r.image),div('flex',name,r.status&&text(r.status,'film-label')),
      div('film-lights',...stages.map(k=>filmLamp(k,r[k])))));
    return box;
  });
  function choose(n){
    picked.clear();boxes.forEach((box,i)=>{box.checked=i<n;if(box.checked)picked.add(rows[i].id);});
    redraw();
  }
  function segment(label,on,change){
    const b=btn(label,change);b.setAttribute('aria-pressed',String(on));return b;
  }
  function optionsChanged(){
    modes.replaceChildren(...[false,true].map(v=>segment(v?'分階段':'全自動',v===split,()=>{split=v;optionsChanged();})));
    durations.replaceChildren(...[8,15].map(v=>segment(v+' 秒',duration===v,()=>{duration=v;optionsChanged();})));
    choices.hidden=!split;
    note.textContent=(split?'依勾選的步驟製作。':'腳本 → 影片 → 字幕。')+
      (duration===8?'新片加字幕後輪播兩次。':'已建立的腳本沿用原片長。');
    redraw();
  }
  function redraw(){
    hint.hidden=true;
    warning.hidden=!(data.groq_warning && steps().includes('caption'));
    total.textContent='已選 '+picked.size+' / '+rows.length+' 件';
    reason.textContent=!steps().length?'請至少勾選一個步驟':!picked.size?'請先選擇商品':'確認費用後才開始';
    estimate.disabled=!picked.size||!steps().length||estimating;
  }
  async function plan(){
    if(!here()||estimating||!picked.size||!steps().length)return;
    const live=currentFilm();
    if(live){go('task',live.id);return;}
    if(!canSend())return;
    if(!canPlan()){notify(updatePC,'warn');return;}
    estimating=true;redraw();
    const ids=rows.filter(r=>picked.has(r.id)).map(r=>r.id);
    const request={ids,mode:split?'staged':'auto',duration,stages:steps()};
    view.replaceChildren(stack(heading,empty('正在核對 '+ids.length+' 件商品與費用…\n確認後才會送出製片。')));
    const response=await command('produce_plan',request);
    if(!here())return;
    const id=response?.data?.job || currentFilm()?.id;
    if(id){expectedPlan=id;go('task',id);return;}
    view.replaceChildren(stack(heading,empty(signal.textContent||'尚未取得費用，請先查看工作進度。'),
      btn('查看工作進度',()=>go('home'),'primary','home')));
  }
  optionsChanged();
  view.replaceChildren(stack(heading,options,row(title('選擇商品'),el('small','',rows.length+' 件可選')),menu,hint,list,bottom));
}
// Quote and response are confined to the exact account, device, job and prompt viewed.
function showQuote(job){
  const p=job.prompt, token=epoch, page=serial;
  const key=JSON.stringify([job.id,p.id,job.lines]);
  const sent=consumed.has(p.id);
  const risk='確認後會送出本批製片，可能扣除付費額度。';
  const available=()=>{
    const fresh=currentFilm();
    return token===epoch && page===serial && screen==='task' && jobId===job.id &&
      fresh?.id===job.id && fresh.prompt?.kind==='produce_quote' && !consumed.has(p.id) &&
      key===JSON.stringify([fresh.id,fresh.prompt.id,fresh.lines]);
  };
  async function answer(value){
    if(token!==epoch || serial!==page)return;
    if(!available()){notify('費用或任務已變更，請查看最新進度。','warn');return;}
    if(!canSend())return;
    consumed.add(p.id);
    lastRender='';renderState();
    await command('answer',{job:job.id,prompt:p.id,value});
  }
  const submit=btn('確認開始製片',()=>{
    if(!available()||!canSend())return;
    confirmAction('確認送出這批製片？',pc.name+'\n'+risk,()=>answer('y'),'確認送出');
  },'primary','check');
  const content=stack(backHeading(job.name),
    div('panel make-quote stack',title(p.label),text(pc.name,'muted'),
      ...(job.lines||[]).map(l=>text(l,'pre')),text(risk,'warn')));
  if(sent)content.append(empty('請核對電腦處理結果，手機不會重送這次回應。'));
  else if(!connected())content.append(empty('電腦離線，連線後再確認。'));
  else if(!job.lines?.length)content.append(empty('沒有收到費用明細，請在電腦確認。'));
  else content.append(div('make-actions',btn('取消',()=>answer('n')),submit));
  view.replaceChildren(content);
}

function dashboard(){
  if(!pc){
    view.replaceChildren(stack(el('h1','','連接電腦'),empty('請在電腦工作台開啟「手機遠端」，再從這裡選擇電腦。'),
      btn('選擇電腦',chooseDevice,'primary','pc'),btn('登出',requestLogout,'ghost')));return;
  }
  const jobs=allJobs(), live=jobs.filter(x=>x.busy), pending=live.filter(x=>x.prompt||needsComputer(x));
  const dot=el('span','tag '+(connected()?'ok':'warn'),el('i','dot'),connected()?'電腦在線':!latest&&!state?'正在確認連線':'電腦離線');
  const hero=div('hero',dot,el('h1','single',pc.name),text(connected()?live.length+' 項進行中　·　'+pending.length+' 項待回應':pc.seen?'最後連線 '+seenAt(pc.seen):'請保持電腦工作台開啟'),
    btn('切換電腦',chooseDevice,'ghost','pc'));
  const shortcuts=filmShortcut();
  const cards=[...jobs].sort((a,b)=>Number(!!b.prompt)-Number(!!a.prompt)||Number(b.busy)-Number(a.busy)).map(job=>{
    const p=batchInfo(job);
    if(p)return batchCard(job,p);
    const content=div('flex',row(el('strong','',job.name),el('span','tag '+(job.prompt?'warn':''),job.prompt?'待回應':job.status)),
      el('small','clamp',needsComputer(job)?'需在電腦確認':job.prompt?.label||job.summary), progress(job));
    return btn([tile(job.action),content,icon('next')],()=>go('task',job.id),'item');
  });
  const watch=btn([tile('phone','teal'),div('flex',el('strong','','手機投影'),el('small','','唯讀 · 查看手機畫面')),icon('next')],
    ()=>go('projection'),'item projection-entry');
  watch.disabled=!connected();
  view.replaceChildren(stack(hero,watch,title('開始工作'),shortcuts,
    row(title('工作進度'),btn('執行紀錄',()=>go('history'),'ghost','history')),
    cards.length?cards:empty(connected()?'目前沒有工作。\n選擇上方功能，從這台電腦開始。':'連線後會在這裡顯示工作進度。'),
    !connected()&&btn('重新整理',poll,'soft','refresh')));
}
function progress(job) {
  if(!job.busy||!Number.isFinite(job.progress)||job.progress<0)return null;
  const p=el('progress');p.max=100;p.value=job.progress;p.setAttribute('aria-label','完成 '+job.progress+'%');return p;
}
function startJob(job) {
  if(!canSend())return;
  const existing=allJobs().find(x=>x.action===job&&x.busy);
  if(existing){go('task',existing.id);return;}
  const token=epoch;
  confirmAction('開始'+titles[job]+'？',pc.name+'\n'+startNotes[job]+'\n\n需要確認時，可在手機或電腦回應，不會自動代答。',async()=>{
    if(token!==epoch)return;
    const reply=await command('start',{job});
    if(reply&&screen==='home'){lastRender='';poll();}
  },'開始工作');
}
// Projection has its own short-lived reads. No taps or capture data enter the work queue.
let projection=null;
const projectionUrl='/api/remote/projection';
const projectionPost={
  method:'POST',cache:'no-store',credentials:'same-origin',redirect:'error',
  headers:{'X-Muse-Remote':'1','Content-Type':'application/json'}
};
function cancelCapture(watch){
  const pending=watch.pending;
  if(!pending)return;
  watch.pending=null;
  pending.ctrl.abort();
  fetch(projectionUrl+'/stop',{...projectionPost,keepalive:true,
    body:JSON.stringify({device:watch.device,view:pending.id})}).catch(()=>{});
}
function clearFrames(watch){
  for(const {canvas} of watch.cards.values())canvas.width=canvas.height=0;
  watch.cards.clear();
}
function closeProjection(){
  const watch=projection;
  if(!watch)return;
  projection=null;
  clearTimeout(watch.timer);
  cancelCapture(watch);
  clearFrames(watch);
}
function endProjection(reason='已結束觀看'){
  closeProjection();
  if(screen!=='projection')return;
  view.replaceChildren(stack(el('h1','','手機投影'),empty(reason),
    btn('重新觀看',()=>startProjection(),'primary','refresh'),btn('回到工作台',()=>go('home'),'ghost','back')));
}
function startProjection(focus='',phones=[]){
  closeProjection();
  if(screen!=='projection'||document.hidden||!connected()){
    endProjection('請確認電腦已連線再觀看。');
    return;
  }
  const watch=projection={device:pc.id,focus,cards:new Map(),
    caption:text('正在讀取手機畫面…','muted'),tabs:div('projection-tabs'),
    grid:div('projection-grid'+(focus?' enlarged':'')),time:el('span','','等待畫面')};
  const heading=div('projection-heading',
    row(div('',div('tight',el('h1','','手機投影'),el('span','tag ok',icon('reviews'),'唯讀')),watch.caption),
      btn('結束觀看',()=>endProjection(),'projection-stop')),
    text('此功能目前只有投影，暫時無法操作','projection-note'));
  const footer=div('projection-footer',icon('pc'),el('span','single flex',pc.name),watch.time);
  watch.tabs.hidden=!focus;
  view.replaceChildren(div('stack projection',heading,watch.tabs,watch.grid,footer));
  if(phones.length)projectionLayout(watch,phones);
  else watch.grid.replaceChildren(empty('正在連接電腦，取得手機畫面…'));
  scrollTo(0,0);
  readProjection(watch);
}
function projectionLayout(watch,phones){
  const {focus,tabs,grid}=watch;
  const layout=JSON.stringify(phones);
  if(watch.layout===layout)return;
  watch.layout=layout;
  watch.phones=phones;
  clearFrames(watch);
  watch.caption.textContent=phones.length+' 台連線 · '+(focus?'每秒更新':'每 3 秒更新');
  if(focus){
    tabs.replaceChildren(btn('總覽',()=>startProjection('',watch.phones),'','home'),
      ...phones.map(p=>{
        const b=btn(p.order+' 號',()=>startProjection(p.id,watch.phones),p.id===focus?'selected':'');
        b.setAttribute('aria-pressed',String(p.id===focus));
        b.disabled=p.id===focus;
        return b;
      }));
    const current=tabs.querySelector('.selected');
    if(current)tabs.scrollLeft=current.offsetLeft-(tabs.clientWidth-current.offsetWidth-tabs.firstElementChild.offsetWidth)/2;
  }
  const visible=phones.filter(p=>!focus||p.id===focus);
  if(!visible.length){
    grid.replaceChildren(empty(focus?'這台手機已離線，可切換其他手機或回總覽。':'目前沒有連接的手機。'));
    return;
  }
  grid.replaceChildren(...visible.map(p=>{
    const number=p.order+' 號機',name=p.name&&p.name.replace(/\s/g,'')!==number.replace(/\s/g,'')?p.name:'';
    const canvas=el('canvas'),hint=el('span','','取得畫面中…'),status=div('projection-status');
    canvas.width=canvas.height=0;canvas.hidden=true;
    const head=div('projection-name',el('strong','',number),name&&el('span','single',name),!focus&&icon('expand'));
    const body=[head,div('projection-frame',canvas,hint),status];
    const node=focus?el('section','projection-card',body):btn(body,()=>startProjection(p.id,watch.phones),'projection-card');
    if(!focus)node.setAttribute('aria-label','放大 '+number+' '+name);
    watch.cards.set(p.id,{canvas,hint,status});
    return node;
  }));
}
function projectionProgress(order){
  for(const job of allJobs()){
    if(!job.busy||job.action!=='upload'||!Array.isArray(job.phones))continue;
    const phone=job.phones.find(p=>Number(/^(\d+)\s*號機/.exec(p.label)?.[1])===order);
    if(!phone)continue;
    const count=/^已上架\s*(\d+)\s*\/\s*(\d+)/.exec(phone.detail);
    return count&&Number(count[2])?'已上架 '+count[1]+' / '+count[2]:phone.status;
  }
}
async function decodeProjection(jpeg){
  const bytes=Uint8Array.fromBase64?Uint8Array.fromBase64(jpeg):Uint8Array.from(atob(jpeg),c=>c.charCodeAt(0));
  const blob=new Blob([bytes],{type:'image/jpeg'});
  if(window.createImageBitmap)return createImageBitmap(blob);
  // Older mobile browsers expose Image.decode only. Release the transient URL after decoding.
  const image=new Image(),url=URL.createObjectURL(blob);
  try{image.src=url;await image.decode();return image;}
  finally{URL.revokeObjectURL(url);}
}
async function paintProjection(watch,p){
  const card=watch.cards.get(p.id);
  if(!card)return;
  const {canvas,hint,status}=card;
  let bitmap,painted=false;
  try {
    if(p.image){
      bitmap=await decodeProjection(p.image);
      if(watch!==projection)return;
      canvas.width=bitmap.width;canvas.height=bitmap.height;
      canvas.getContext('2d').drawImage(bitmap,0,0);
      painted=true;
    }
  }catch{/* A failed capture must not hide other phones. */}
  finally{bitmap?.close?.();}
  if(watch!==projection)return;
  if(!painted)canvas.width=canvas.height=0;
  canvas.hidden=!painted;
  hint.hidden=painted;hint.textContent='未取得畫面';
  const progress=projectionProgress(p.order);
  status.replaceChildren(el('i',painted?'dot':'dot missing'),el('span','single',progress||(painted?'畫面已更新':'等待更新')));
  return painted;
}
async function readProjection(watch){
  if(watch!==projection)return;
  if(document.hidden||pc?.id!==watch.device||!connected()){endProjection('電腦連線中斷，已停止投影。');return;}
  const started=performance.now(),id=uuid(),ctrl=new AbortController();
  watch.pending={id,ctrl};
  watch.timer=setTimeout(()=>cancelCapture(watch),15000);
  try{
    const res=await fetch(projectionUrl,{...projectionPost,signal:ctrl.signal,
      body:JSON.stringify({device:watch.device,view:id,focus:watch.focus})});
    const data=await res.json().catch(()=>null);
    if(watch!==projection)return;
    if(ctrl.signal.aborted)throw new Error();
    clearTimeout(watch.timer);watch.pending=null;
    if(!res.ok)throw new HttpError(res.status,typeof data?.detail==='string'?data.detail:'無法取得投影，請確認電腦連線及版本。');
    if(!Array.isArray(data?.phones))throw new Error();
    // Retain only labels and IDs between reads. JPEG data never enters the DOM or storage.
    projectionLayout(watch,data.phones.map(({id,order,name})=>({id,order,name})));
    const painted=await Promise.all(data.phones.map(p=>paintProjection(watch,p)));
    if(watch!==projection)return;
    watch.time.textContent=painted.some(Boolean)?'最近更新 '+new Date().toLocaleTimeString('zh-TW',{hour12:false}):'等待畫面';
  }catch(e){
    if(watch!==projection||expired(e))return;
    endProjection(ctrl.signal.aborted?'取得畫面逾時，請確認電腦連線後重新觀看。':message(e));
  }finally{
    if(watch===projection){
      clearTimeout(watch.timer);
      watch.pending=null;
      const interval=watch.focus?1000:3000;
      watch.timer=setTimeout(()=>readProjection(watch),Math.max(0,interval-(performance.now()-started)));
    }
  }
}
function backHeading(name,page='home'){
  return row(div('tight',glyph('back','返回',()=>go(page)),el('h1','',name)),glyph('refresh','重新整理',poll));
}
function historyPage(){
  const rows=state?.history||[];
  view.replaceChildren(stack(backHeading(pages.history,'more'),rows.length?rows.map(h=>div('panel',
    row(el('strong','',h.name),el('span','tag',h.status)),text(h.time,'muted'),h.detail&&text(h.detail,'pre gap sub'))):empty('目前沒有執行紀錄。')));
}
function taskPage(job) {
  if(!job&&expectedPlan&&expectedPlan===jobId){
    view.replaceChildren(stack(backHeading('一鍵製片'),empty('已請電腦估算費用，尚未取得明細。可回工作台查看本批進度。'),btn('回到工作台',()=>go('home'),'soft')));
    return;
  }
  if(job&&job.id===expectedPlan)expectedPlan='';
  if(!job){view.replaceChildren(stack(backHeading('工作進度'),empty('這項工作已離開清單，請查看執行紀錄。'),btn('查看執行紀錄',()=>go('history'),'primary')));return;}
  if(job.action==='produce' && job.busy && job.prompt?.kind==='produce_quote'){
    showQuote(job);return;
  }
  const batch=batchInfo(job);
  if(batch){filmPage(job,batch);return;}
  // Preserve unfinished input while refreshing progress in the background.
  const previous=$('prompt'), prompt=job.prompt;
  const content=stack(backHeading(job.name),div('panel stack',row(title(job.status),job.busy&&job.progress>=0&&text(job.progress+'%','tint')),
    text(job.summary,'pre sub'),progress(job)));
  if(needsComputer(job))content.append(text('需在電腦確認，請在該台工作台查看費用。','warn'));
  if(prompt&&job.busy){
    if(previous?.dataset.id===prompt.id && previous.dataset.online===String(connected()) &&
       previous.dataset.choices===JSON.stringify(prompt.options) && !consumed.has(prompt.id))content.append(previous);
    else content.append(promptPanel(job,prompt));
  }
  if(job.busy && job.action==='upload' && typeof job.hold==='boolean'){
    const toggle=btn(job.hold?'解除暫停':'下一支前暫停',
      ()=>command(job.hold?'resume':'pause',{job:job.id}),job.hold?'primary':'soft');
    toggle.disabled=!connected();
    content.append(div('panel stack',text(job.hold?
      '各手機會先完成手上這一支。解除暫停後，才會接續下一支。':
      '暫停後，各手機會先完成手上這一支，再停在下一支之前。'),toggle));
  }
  const controls={check:'重新檢查',resume:'繼續未發布項目',end:'結束該機'};
  const phones=job.phones||[];
  if(phones.length)content.append(title('分機進度'));
  phones.forEach(p=>{
    const actions=div('wrap');
    (p.controls||[]).filter(c=>controls[c]).forEach(control=>{
      actions.append(btn(controls[control],()=>{
        if(!canSend())return;
        const send=()=>command('phone',{job:job.id,phone:p.id,control});
        if(control==='check')send();
        else confirmAction(controls[control]+'？',p.label+'\n'+p.detail+'\n\n'+(control==='resume'?'接續原批次，可能清理手機和公開發布。':'只結束這支手機的剩餘工作。'),send,controls[control],true);
      },control==='end'?'danger':'soft'));
    });
    content.append(div('panel stack',row(el('strong','',p.label),el('span','tag',p.status)),text(p.detail,'pre sub'),actions));
  });
  if(job.lines?.length){
    const details=el('details','panel',el('summary','','詳細執行紀錄'),div('lines',...job.lines.map(x=>text(x,'pre'))));
    details.open=Boolean(view.querySelector('details[open]')); content.append(details);
  }
  if(job.busy&&['batch','upload'].includes(job.action)){
    content.append(btn('停止這項工作',()=>confirmAction('停止'+job.name+'？','目前已送出的項目可能仍在處理。請先核對結果，勿重送。',()=>command('cancel',{job:job.id}),'停止工作',true),'danger'));
  }
  view.replaceChildren(content);
}

function promptPanel(job,p) {
  const panel=div('panel prompt stack',text('需要你的回應','warn'),el('h3','pre',p.label));
  panel.id='prompt';panel.dataset.id=p.id;panel.dataset.online=String(connected());
  panel.dataset.choices=JSON.stringify(p.options);
  if(consumed.has(p.id)){panel.append(text('已回應，等待電腦更新進度。'));return panel;}
  const options=p.options||[];
  const send=async value=>{
    const now=allJobs().find(x=>x.id===job.id);
    if(now?.prompt?.id!==p.id||consumed.has(p.id)){notify('問題已更新，請查看最新進度。','warn');return;}
    const reply=await command('answer',{job:job.id,prompt:p.id,value:String(value)});
    if(reply){consumed.add(p.id);lastRender='';renderState();}
  };
  if(!connected()){panel.append(text('目前離線，請重新連線後回應。'));return panel;}
  if(p.kind==='confirm'){
    const details=(job.lines||[]).join('\n');
    if(details)panel.append(text(details,'sub pre'));
    const warning=job.action==='upload'?'可能清理所選手機的相簿、舊讚及公開發布。':job.action==='single'||job.action==='batch'?'生成影片可能使用付費額度。':'';
    panel.append(div('wrap',btn('取消',()=>send('n')),btn('確認執行',()=>{
      if(canSend())confirmAction(job.name,p.label+'\n\n'+details+'\n'+warning,()=>send('y'),'確認執行');
    },'primary')));
  }else if(options.length && (p.multi||p.kind==='phone_select')){
    const picks=div('checklist'), inputs=[];
    for(const opt of options){
      const box=field(opt.label,'checkbox');box.value=String(opt.value);inputs.push(box);
      picks.append(el('label','selectable',box,opt.label));
    }
    const submit=btn('確認選擇',()=>{
      const values=inputs.filter(x=>x.checked).map(x=>x.value);
      if(!values.length){notify('請至少選一項。','warn',3500);return;}
      send(values.join(','));
    },'primary');
    picks.onchange=()=>{submit.textContent='確認選擇（'+inputs.filter(x=>x.checked).length+'）';};
    panel.append(picks,submit);
  }else if(options.length){
    for(const opt of options)panel.append(btn(opt.label,()=>send(opt.value),'item'));
  }else if(['clip_count','allocation_count','device_count','cooldown','text'].includes(p.kind)){
    const input=field(p.kind==='cooldown'?'輸入天數':p.kind==='text'?'輸入數字':'輸入數量');input.inputMode='numeric';input.maxLength=9;
    const presets=p.kind==='cooldown'?[30,60,90]:[1,2,10,30,50];
    const submit=btn('下一步',()=>{
      if(!/^\d+$/.test(input.value)){notify('請輸入數字。','warn',3500);input.focus();return;}
      send(input.value);
    },'primary');
    if(p.kind!=='text')panel.append(div('wrap',presets.map(n=>btn(String(n),()=>{input.value=String(n);},'soft'))));
    panel.append(div('field',input,submit));
    if(p.kind==='text')panel.append(btn('使用預設值',()=>send(''),'soft'));
  }else panel.append(text('請在電腦工作台回答這個問題，完成後手機會更新進度。'));
  return panel;
}
function secureUrl(value) {
  try {const u=new URL(value);if(u.protocol==='https:'&&!u.username&&!u.password)return u.href;}
  catch{}return '';
}
function picture(value,cls){
  const url=secureUrl(value); if(!url)return null;
  const img=el('img',cls);img.alt='商品圖片';img.loading='lazy';img.referrerPolicy='no-referrer';
  img.onerror=()=>img.replaceWith(text('無法載入圖片','muted'));img.src=url;return img;
}
async function loadData(page=1,query='',filter='') {
  const key=screen, n=++serial;
  if(!dataPages.includes(key))return;
  const heading=el('h1','title',key==='velo'?'Velo 商品池':key==='cloud'?'雲端控制台':pages[key]);
  const retry=btn('重新讀取',async()=>{await poll();if(n===serial)loadData(page,query,filter);},'soft','refresh');
  if(active){
    pendingRead={epoch,serial:n,key,page,query,filter};
    view.replaceChildren(stack(heading,empty('前一項操作結束後，會自動讀取這一頁。')));return;
  }
  if(!connected()){
    view.replaceChildren(stack(heading,empty('請先確認電腦工作台在線。'),retry));return;
  }
  view.replaceChildren(stack(heading,empty('正在向電腦讀取資料…')));
  const outcome=await command(key,{page,query,filter});
  if(n!==serial)return;
  if(!outcome?.data){view.replaceChildren(stack(heading,empty('目前無法讀取。請查看上方提示。'),retry));return;}
  listing=outcome.data;
  const {filters=[],items=[],summary='',pages:count,total}=listing;
  const area=stack(row(heading,glyph('refresh','重新整理',()=>loadData(page,query,filter))));
  const search=field('搜尋'+pages[key],'search');search.value=query;search.maxLength=512;
  const find=btn('搜尋',()=>{},'soft');find.type='submit';
  const form=el('form','field',search,find);
  const apply=(q,f)=>{selected.clear();loadData(1,q,f);};
  form.onsubmit=e=>{e.preventDefault();apply(search.value.trim(),filter);};
  area.append(form);
  if(filters.length>1){
    const select=optionSelect(filters,'篩選分類');select.value=filter;
    select.onchange=()=>apply(query,select.value);area.append(select);
  }
  if(summary)area.append(text(summary,'panel pre'));
  area.append(row(text('共 '+total+' 筆'),text(count?'第 '+listing.page+' / '+count+' 頁':'')));
  if(key==='reviews'&&(items.some(reviewable)||listing.page<count)){
    area.append(btn('連續審片',()=>{
      if(n!==serial||active)return;
      reviewRun={n,query,filter,start:listing.page,page:listing.page,more:listing.page<count,
        queue:items.filter(reviewable),reasons:listing.reasons||[],seen:new Set(),done:0,skipped:0};
      advanceReviews(reviewRun);
    },'primary','reviews'));
  }
  const products=key==='velo';
  const list=div(products?'grid':'stack');
  if(!items.length)area.append(empty(query||filter?'目前沒有符合條件的項目。':'目前沒有資料。'));
  const updateCount=()=>{
    const counter=$('count'),submit=$('import');
    if(counter)counter.textContent='已選 '+selected.size+' 項';
    if(submit)submit.disabled=!selected.size;
  };
  for(const x of items){
    if(products){
      const cover=div('cover',picture(x.image,'')||tile('velo'));
      const card=btn([cover,el('span','clamp',x.title),el('small','clamp',x.subtitle||x.status||x.detail)],()=>{
        if(selected.has(x.id))selected.delete(x.id);
        else {
          if(selected.size>=50){notify('一次最多可匯入 50 項。','warn',3800);return;}
          selected.set(x.id,x.title);
        }
        mark();updateCount();
      },'item product');
      const tick=div('tick');cover.append(tick);
      function mark(){
        const active=selected.has(x.id);
        card.setAttribute('aria-pressed',String(active));card.classList.toggle('selected',active);
        tick.replaceChildren();if(active)tick.append(icon('check'));
      }
      mark();list.append(card);
    }else{
      const copy=div('flex',el('h3','',x.title),el('small','',x.subtitle),x.status&&el('span','tag line',x.status));
      list.append(btn([picture(x.image,'thumb'),copy,icon('next')],()=>details(x,key,n),'item'));
    }
  }
  area.append(list);
  if(count>1){
    const prev=btn('上一頁',()=>loadData(page-1,query,filter)),next=btn('下一頁',()=>loadData(page+1,query,filter));
    prev.disabled=page<=1;next.disabled=page>=count;area.append(row(prev,text(page+' / '+count),next));
  }
  if(products){
    const counter=el('strong');counter.id='count';
    const submit=btn('匯入 Notion',()=>{
      if(!canSend()||!selected.size)return;
      const ids=Array.from(selected.keys());
      confirmAction('匯入 '+ids.length+' 項商品？','會將以下商品加入目前電腦連接的 Notion 控制台。\n\n'+[...selected.values()].join('\n'),async()=>{
        if(n!==serial)return;
        const response=await command('import',{ids});if(!response||n!==serial)return;
        selected.clear();view.replaceChildren(stack(heading,text(response.message||'電腦已處理匯入，請查看雲端控制台。','panel pre'),btn('查看雲端控制台',()=>go('cloud'),'primary'),retry));
      },'確認匯入');
    },'primary');submit.id='import';
    area.append(div('pricebar row',counter,submit));
  }
  view.replaceChildren(area);updateCount();scrollTo(0,0);
}
// Keep the current search and page. Only the desktop can accept a decision.
const reviewable=x=>x.can_review===true&&x.id&&secureUrl(x.video);
const liveRun=run=>run===reviewRun&&run.n===serial&&screen==='reviews';
const reviewCount=run=>'已處理 '+run.done+' 支 · 略過 '+run.skipped+' 支';
function runSheet(run,...nodes){
  modal('連續審片',...nodes);
  reviewRun=run;
}
function endRun(run,message){
  runSheet(run,text(message,'pre'),text(reviewCount(run)),btn('返回清單',leaveSheet,'primary'));
}
async function advanceReviews(run){
  if(!liveRun(run))return;
  run.current=null;
  for(;;){
    const next=run.queue.find(x=>!run.seen.has(x.id));
    if(next){
      run.current=next;
      details(next,'reviews',run.n,run);
      return;
    }
    if(!run.more){
      endRun(run,[run.message,'本輪已到清單末尾。略過的影片仍在待審清單。'].filter(Boolean).join('\n'));
      return;
    }
    // Accepted items leave the list. Refill the same page before moving forward.
    const page=run.page+(run.shifted?0:1);
    runSheet(run,text('正在讀取下一支…'),text(reviewCount(run)));
    const reply=await command('reviews',{page,query:run.query,filter:run.filter});
    if(!liveRun(run))return;
    const data=reply?.data;
    if(!data){endRun(run,signal.textContent||'未取得下一頁，請回清單重新讀取。');return;}
    run.page=data.page;run.more=data.page<data.pages;run.shifted=false;
    run.queue=data.items.filter(reviewable);
    run.reasons=data.reasons||[];
  }
}
function reviewControls(video){
  // Keep native controls for timeline, pause and fullscreen, including on iPhone.
  const prefs=reviewSound;
  const rates=[0.5,1,1.5,2];
  const speed=optionSelect(rates.map(value=>({label:value+'×',value})),'播放速度');
  speed.value=String(prefs.rate);
  video.loop=true;
  video.defaultPlaybackRate=video.playbackRate=prefs.rate;
  speed.onchange=()=>{prefs.rate=video.defaultPlaybackRate=video.playbackRate=Number(speed.value);};
  video.addEventListener('ratechange',()=>{
    if(video!==reviewVideo||video.playbackRate<=0)return;
    prefs.rate=video.playbackRate;
    // The browser's own speed menu may also offer other values.
    if(!Array.from(speed.options).some(x=>Number(x.value)===prefs.rate))
      speed.add(new Option(prefs.rate+'×',String(prefs.rate)));
    speed.value=String(prefs.rate);
  });
  const jump=by=>{
    if(Number.isFinite(video.duration))
      video.currentTime=Math.max(0,Math.min(video.duration,video.currentTime+by));
  };
  const back=btn('倒退 1 秒',()=>jump(-1)),forward=btn('快轉 1 秒',()=>jump(1));
  back.disabled=forward.disabled=true;
  video.addEventListener('durationchange',()=>{
    back.disabled=forward.disabled=!Number.isFinite(video.duration)||video.duration<=0;
  });
  video.addEventListener('keydown',e=>{
    if(e.key==='ArrowLeft'||e.key==='ArrowRight'){
      e.preventDefault();jump(e.key==='ArrowLeft'?-1:1);
    }
  });

  // Detect writable volume on this unplayed element. Safari can delegate it to hardware.
  let writable=false;
  try{video.volume=0.5;writable=video.volume===0.5;if(writable)video.volume=prefs.volume;}catch{}
  video.muted=prefs.muted;
  const level=field('音量','range'),percent=el('span','muted');
  level.min=0;level.max=100;
  const mute=btn('',()=>{
    if(writable&&video.volume===0){video.volume=1;video.muted=false;}
    else video.muted=!video.muted;
    audioChanged();
  });
  function audioChanged(){
    const silent=video.muted||(writable&&video.volume===0);
    mute.textContent=silent?'取消靜音':'靜音';
    mute.classList.toggle('soft',silent);
    if(writable){
      level.value=String(Math.round(video.volume*100));
      percent.textContent=level.value+'%';
      level.style.setProperty('--level',level.value+'%');
      prefs.volume=video.volume;
    }
    prefs.muted=video.muted;
  }
  level.oninput=()=>{video.volume=Number(level.value)/100;video.muted=false;audioChanged();};
  video.addEventListener('volumechange',()=>{if(video===reviewVideo)audioChanged();});
  audioChanged();
  const sound=writable?row(mute,level,percent):row(mute,text('使用手機音量鍵調整音量','muted'));
  return div('reviewTools',div('reviewSteps',back,forward,speed),sound);
}
function details(x,key,n,run=null){
  const media=secureUrl(x.video),nodes=[];
  let preview=null;
  if(media){
    const video=el('video');video.controls=true;video.playsInline=true;video.preload='metadata';
    nodes.push(video);
    const tools=key==='reviews'?reviewControls(video):null;
    if(tools){preview=video;nodes.push(tools);}
    video.addEventListener('error',()=>{
      if(video===reviewVideo)closeReviewVideo();
      tools?.remove();
      video.replaceWith(text('影片無法播放，請改用電腦審片。','warn'));
    });
    video.src=media;
  }
  if(run)nodes.push(text([run.message,reviewCount(run)].filter(Boolean).join(' · '),'muted'));
  const actionsAt=nodes.length;
  const pic=picture(x.image,'productImage');if(pic)nodes.push(pic);
  if(x.status)nodes.push(el('span','tag',x.status));
  if(x.subtitle)nodes.push(text(x.subtitle,'sub pre'));
  if(x.detail)nodes.push(text(x.detail,'pre'));
  if(key==='reviews'&&media&&x.can_review===true){
    const reasons=run?run.reasons:listing.reasons||[];
    const current=()=>n===serial&&(!run||(liveRun(run)&&run.current===x));
    const decide=async(decision,reason)=>{
      if(!current())return;
      if(run)run.dirty=true;
      const result=await command('review',{id:x.id,decision,reason});
      if(!current())return;
      if(run){
        if(result?.ok!==true){
          endRun(run,signal.textContent||'未確認審片結果，請回清單核對。');
          return;
        }
        run.seen.add(x.id);run.done++;run.shifted=true;
        run.message=result.message;
        advanceReviews(run);
      }else if(result){
        view.replaceChildren(stack(title('審片'),text(result.message||'電腦已處理這支影片。','panel pre'),btn('繼續審片',()=>go('reviews'),'primary')));
      }
    };
    function ask(heading,explanation,action,caption,risk=false){
      if(!current())return;
      if(!canSend()){
        const warning=sheet.querySelector('.reviewWarning')||text('','warn reviewWarning');
        warning.textContent=signal.textContent;
        sheet.lastElementChild.prepend(warning);sheet.scrollTop=0;
        return;
      }
      sheet.querySelector('.reviewWarning')?.remove();
      if(!run){confirmAction(heading,explanation,action,caption,risk);return;}
      // Keep the paused video and selection if the reviewer cancels.
      preview.pause();
      const content=sheet.lastElementChild,scroll=sheet.scrollTop;
      content.hidden=true;
      const panel=stack(title(heading),text(explanation,'pre'),
        btn(caption,e=>{
          if(!current()||!e.currentTarget.isConnected)return;
          panel.replaceChildren(text('等待電腦確認審片結果…'));
          action();
        },risk?'danger':'primary'),
        btn('取消',()=>{panel.remove();content.hidden=false;sheet.scrollTop=scroll;}));
      sheet.append(panel);sheet.scrollTop=0;
    }
    const pass=btn('通過審片',()=>{
      ask('通過這支影片？',x.title+'\n\n通過後可在電腦安排上架。',()=>decide('pass',''),'確認通過');
    },'primary','check');
    if(run){
      const skip=btn('略過此支',()=>{
        if(!current()||active)return;
        run.seen.add(x.id);run.skipped++;run.message='';
        advanceReviews(run);
      },'','next');
      nodes.splice(actionsAt,0,div('reviewActions',pass,skip));
    }else nodes.push(pass);
    if(reasons.length){
      const reason=optionSelect([{label:'選擇回報原因',value:''},...reasons],'回報原因');
      const report=btn('回報問題',()=>{
        if(!reason.value){reason.focus();return;}
        const code=reason.value;
        ask('回報這支影片？',x.title+'\n\n'+reason.selectedOptions[0].text,()=>decide('report',code),'確認回報');
      },'danger');
      if(run)nodes.splice(actionsAt+1,0,div('field',reason,report));
      else nodes.push(reason,report);
    }
  }else if(key==='reviews')nodes.push(text('請在電腦工作台查看這支影片。','warn'));
  modal(x.title,...nodes);
  reviewRun=run;
  if(preview){
    reviewVideo=preview;
    sheet.classList.toggle('reviewSheet',true);
    const heading=$('sheet-title');
    // A long title must not cover the controls in the sticky header.
    if(heading.scrollHeight>heading.clientHeight){
      const name=text(x.title,'pre');
      const image=sheet.querySelector('.productImage');
      if(image)image.before(name);
      else sheet.lastElementChild.append(name);
    }
    // Safari may need a fresh tap after waiting for the desktop to confirm.
    preview.play().catch(error=>{
      if(preview===reviewVideo&&error.name==='NotAllowedError'){
        const hint=text('點一下影片開始播放','muted');
        preview.after(hint);preview.addEventListener('play',()=>hint.remove(),{once:true});
      }
    });
  }
}

function installGuide(){
  modal('加入 iPhone 主畫面',text('用 Safari 開啟這一頁，點「分享」，再選「加入主畫面」。'),
    text('從主畫面開啟 MUSE VIDEO，登入後在「更多」開啟異常通知。'),btn('知道了',dismiss,'primary'));
}
function more(){
  const info=pc?.name?pc.name+(pc.version?' · v'+pc.version:''):'尚未選擇電腦';
  view.replaceChildren(stack(el('h1','title','更多'),div('panel',title(email||'電腦配對登入'),text(info)),
    item('pc','選擇電腦','查看可連接的工作台',chooseDevice),
    item('history','執行紀錄','查看電腦最近的操作',()=>go('history')),
    item('earnings','業績','查看電腦已讀取的分潤資料',()=>go('earnings')),
    item('bell','開啟異常通知','需要處理時接收提醒',subscribe),
    item('phone','加入主畫面','在 iPhone 上使用',installGuide),btn('登出',requestLogout,'ghost')));
}
async function subscribe(){
  if(!config.vapid){notify('通知服務尚未啟用。','warn');return;}
  if(!registration || !('PushManager' in window) || !('Notification' in window)){installGuide();return;}
  const token=epoch;
  try {
    const allowed=await Notification.requestPermission();
    if(token!==epoch)return;
    if(allowed!=='granted'){notify('未開啟通知。可在系統設定允許通知後再試。','warn');return;}
    const key=config.vapid.replace(/-/g,'+').replace(/_/g,'/');
    const bytes=Uint8Array.from(atob(key+'='.repeat((4-key.length%4)%4)),c=>c.charCodeAt(0));
    const sub=await registration.pushManager.getSubscription()||await registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:bytes});
    if(token!==epoch)return;
    await api('subscribe',{subscription:sub.toJSON()});
    if(token===epoch)notify('已開啟異常通知。','good',4500);
  }catch(e){if(token===epoch&&!expired(e))notify('未能開啟通知，請確認手機通知權限。','warn');}
}
$('home').onclick=e=>{e.preventDefault();if(auth)go('home');};
if('serviceWorker' in navigator)navigator.serviceWorker.register('/mobile/sw.js',{scope:'/mobile/'})
  .then(()=>navigator.serviceWorker.ready).then(reg=>{registration=reg;}).catch(()=>{});
document.addEventListener('visibilitychange',()=>{
  if(document.hidden&&projection)endProjection('已離開畫面，投影已停止。');
  updateCadence();if(!document.hidden)poll();
});
window.addEventListener('pagehide',()=>{if(projection)endProjection();});
window.addEventListener('offline',networkLost);
window.addEventListener('online',poll);
window.addEventListener('pageshow',e=>{if(e.persisted){clearSession();boot();}});
updateCadence();
boot();
