/* Page search and language controls. Companion diagnostics stay in the console. */
import {
 msg,tr,setText,feedback,languagePicker,confirmAction,
 getLanguage,getSharedScope,setSharedScope,getSharedPersona,formatScopeLabel,icon,
} from './series-ui.js';

const root=document.getElementById('dynamics-series-panel');
const HUB_ID='astrbot_plugin_sovereign';

const PLUGIN_META={
 astrbot_plugin_sovereign:{
  mark:'SC',name:'对话主控',icon:'chat',page:'app',
  desc:'回复节奏、冷却观测与群聊总控矩阵',
 },
 astrbot_plugin_fish_heart:{mark:'FH',name:'鱼的心',icon:'sparkle',desc:'公开情绪和作息快照'},
 astrbot_plugin_livingmemory:{mark:'LM',name:'LivingMemory',icon:'memory',desc:'长期记忆召回与反思'},
 astrbot_plugin_visual_media:{
  mark:'VM',name:'视觉工坊',icon:'visual',page:'workshop',
  desc:'角色参考图、表情图库与图片创作',
 },
};
const PLUGIN_ORDER=Object.keys(PLUGIN_META);
const listedPlugins=data=>Array.isArray(data?.plugins)?data.plugins.filter(p=>PLUGIN_ORDER.includes(p?.id)):[];
const hasPanel=p=>PLUGIN_ORDER.includes(p?.id)&&Boolean(PLUGIN_META[p.id].page)&&p.page===PLUGIN_META[p.id].page;

const node=(tag,text='',cls='')=>{
 const n=document.createElement(tag);
 if(cls)n.className=cls;
 if(text!=='')setText(n,text);
 return n;
};

let loading=false,navigating=false,edited=false,cached=null,refreshRequest=null;
const commandProviders=new Set();

const getBridge=()=>(window.DynamicsPanelBridge||window.AstrBotPluginPage||window.AstrBotPluginView);

for(const type of ['input','change']){
 document.addEventListener(type,event=>{
  const target=event.target;
  // Searches, filters, and command palette inputs are navigation state, not unsaved edits.
  if(event.isTrusted&&!root?.contains(target)&&!target?.closest?.('#dynamics-cmdk-modal,dialog,[id*=filter],.toolbar,.console-controls,.review-controls,.creative-toolbar,.persona-bar,.blocklist-bar')&&target?.matches?.('textarea,[contenteditable=true],form input:not([type=search])')){
   edited=true;
  }
 },true);
}

const FEDERATED_SEARCH_TIMEOUT_MS=1500;
const RESERVED_NAV_KEYS=new Set([
 'ui','locale','scope','persona','deep_link','series_entry','series_deeplink','lang','theme','umo','plugin',
]);
const TARGET_QUERY_KEYS=new Set([
 'tab','section','view','page','subpage','anchor','id','memory_id','node_id','entry_id',
 'entry_uid','place_id','interest_id','log_id','review_id','source_id','job_id',
 'character','key','hash','query','identity',
]);
const SAFE_DEEPLINK_KEY=/^[a-zA-Z][a-zA-Z0-9_]{0,31}$/;
const PENDING_DEEPLINK_KEY='dynamics_series_pending_deeplink';

function sanitizeDeepLink(raw){
 if(typeof raw==='string'){
  const clean=raw.trim().slice(0,256);
  return clean||null;
 }
 if(!raw||typeof raw!=='object'||Array.isArray(raw))return null;
 const out={};
 for(const [k,v] of Object.entries(raw)){
  if(!SAFE_DEEPLINK_KEY.test(k)||v==null||v==='')continue;
  if(typeof v!=='string'&&typeof v!=='number'&&typeof v!=='boolean')continue;
  const text=String(v).trim().slice(0,256);
  if(text)out[k]=text;
 }
 return Object.keys(out).length?out:null;
}

async function timed(promise,ms=8000,signal=null){
 if(signal?.aborted)throw Error(tr('请求已取消'));
 let timer,onAbort;
 try{
  const racers=[
   promise,
   new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error(tr('请求超时，请刷新重试'))),ms);}),
  ];
  if(signal&&typeof signal.addEventListener==='function'){
   racers.push(new Promise((_,reject)=>{
    onAbort=()=>reject(Error(tr('请求已取消')));
    signal.addEventListener('abort',onAbort,{once:true});
   }));
  }
  return await Promise.race(racers);
 }finally{
  clearTimeout(timer);
  if(signal&&onAbort&&typeof signal.removeEventListener==='function'){
   signal.removeEventListener('abort',onAbort);
  }
 }
}

async function beforeNavigate(destination){
 if(window.SovereignTheme?.flush)await timed(window.SovereignTheme.flush());
 const handler=window.DynamicsBeforeNavigate||window.SovereignBeforeNavigate;
 if(typeof handler==='function')return (await handler(destination))!==false;
 return !edited||confirmAction(msg('此页有编辑操作。请确认已保存，再打开其他面板。'));
}
window.DynamicsSharedBeforeNavigate=beforeNavigate;

function pluginLabel(plugin){
 const meta=PLUGIN_META[plugin?.id];
 return meta?msg(meta.name):(plugin?.label||plugin?.id||'');
}

function guessCurrentId(data){
 if(data?.current)return data.current;
 const cur=listedPlugins(data).find(p=>p.current);
 if(cur?.id)return cur.id;
 try{
  const ctxId=getBridge()?.getContext?.()?.pluginName;
  if(ctxId&&PLUGIN_META[ctxId])return ctxId;
 }catch{}
 const p=String(location.pathname||'').toLowerCase();
 if(p.includes('/workshop/'))return 'astrbot_plugin_visual_media';
 return HUB_ID;
}

function feedbackNode(){
 return root?.querySelector('.sp-feedback')||null;
}

async function navigatePlugin(plugin,transition,extraOptions={}){
 if(!hasPanel(plugin)||navigating||plugin.current||!plugin.can_open)return false;
 const note=feedbackNode();
 navigating=true;
 try{
  const bridge=getBridge();
  const nativeNavigation=typeof bridge?.navigateToPlugin==='function';
  if(!nativeNavigation&&!window.DynamicsWorkspace)throw Error(tr('请更新入口和目标插件后重试。'));
  const hostGuard=nativeNavigation&&bridge.getContext?.()?.supportsNavigationGuard===true;
  if(!hostGuard&&!await beforeNavigate({pluginName:plugin.id,pageName:plugin.page})){
   feedback(note,msg('已取消跳转，保留当前编辑。'));
   return false;
  }
  feedback(note,msg('正在打开{0}…',pluginLabel(plugin)),'loading');
  const deepLink=sanitizeDeepLink(extraOptions.deepLink??extraOptions.deep_link);
  const options={
   ui:document.documentElement.dataset.uiTheme,
   locale:getLanguage(),
   scope:extraOptions.scope??(getSharedScope()||undefined),
   persona:extraOptions.persona??(getSharedPersona()||undefined),
  };
  if(deepLink){
   options.deep_link=deepLink;
   if(typeof deepLink==='object'){
    for(const [k,v] of Object.entries(deepLink)){
     if(!RESERVED_NAV_KEYS.has(k))options[k]=v;
    }
   }
   try{
    sessionStorage.setItem(PENDING_DEEPLINK_KEY,JSON.stringify({
     plugin_id:plugin.id,
     page:plugin.page,
     title:extraOptions.entry?.title?String(extraOptions.entry.title).slice(0,160):'',
     kind:extraOptions.entry?.kind?String(extraOptions.entry.kind).slice(0,64):'',
     deep_link:deepLink,
     ts:Date.now(),
    }));
   }catch{}
  }
  if(!nativeNavigation){
   await window.DynamicsWorkspace.open(plugin.id,plugin.page,options,transition);
   return true;
  }
  if(transition)await transition();
  const operation=bridge.navigateToPlugin(plugin.id,plugin.page,options);
  const result=hostGuard?await operation:await timed(operation);
  if(result?.navigating===false&&!result?.updated){
   if(deepLink){try{sessionStorage.removeItem(PENDING_DEEPLINK_KEY);}catch{}}
   feedback(note,msg('已取消跳转，保留当前编辑。'));
   return false;
  }
  return true;
 }catch(error){
  if(extraOptions.deepLink||extraOptions.deep_link){try{sessionStorage.removeItem(PENDING_DEEPLINK_KEY);}catch{}}
  feedback(
   note,
   String(error?.message||'').includes('Unsupported plugin bridge action')
    ?msg('宿主导航尚未更新，请整页刷新 AstrBot（Ctrl+F5）后重试。')
    :error?.message||msg('跳转失败，请刷新后重试'),
   'error',
  );
  if(transition)throw error;
  return false;
 }finally{
  navigating=false;

 }
}

function mountTools(){
 if(!root)return;
 const note=node('p','','sp-feedback');
 note.setAttribute('role','status');
 note.setAttribute('aria-live','polite');
 const cmdkBtn=node('button','','sp-cmdk-trigger');
 cmdkBtn.type='button';
 cmdkBtn.dataset.spFocus='cmdk';
 cmdkBtn.dataset.spAction='cmdk-open';
 setText(cmdkBtn,msg('打开快捷命令面板 (Ctrl+K)'),'title');
 setText(cmdkBtn,msg('打开快捷命令面板 (Ctrl+K)'),'aria-label');
 const isMac=/mac/i.test(typeof navigator!=='undefined'?(navigator.platform||''):'');
 cmdkBtn.append(
  icon('search',14),
  node('span',msg('搜索'),'sp-cmdk-label'),
  node('kbd',isMac?'⌘K':'Ctrl+K','sp-kbd'),
 );
 cmdkBtn.addEventListener('click',()=>openCmdK());
 root.replaceChildren(cmdkBtn,languagePicker(),note);
}

let deepLinkDelivered=false;
function consumeIncomingDeepLink(currentId){
 if(deepLinkDelivered)return null;
 let payload=null;
 try{
  const params=new URLSearchParams(location.search||'');
  const rawParam=params.get('series_deeplink');
  if(rawParam){
   let parsed=null;
   try{parsed=JSON.parse(rawParam);}catch{parsed=rawParam;}
   const clean=sanitizeDeepLink(parsed);
   if(clean)payload={plugin_id:currentId||'',deep_link:clean};
   try{
    const nextUrl=new URL(location.href);
    nextUrl.searchParams.delete('series_deeplink');
    history.replaceState(history.state,'',nextUrl);
   }catch{}
  }
 }catch{}
 if(!payload){
  try{
   const ctx=getBridge()?.getContext?.();
   const clean=sanitizeDeepLink(ctx?.deep_link);
   if(clean)payload={plugin_id:currentId||'',deep_link:clean};
  }catch{}
 }
 if(currentId){
  try{
   const raw=sessionStorage.getItem(PENDING_DEEPLINK_KEY);
   if(raw){
    const stored=JSON.parse(raw);
    const fresh=stored&&Date.now()-Number(stored.ts||0)<30000;
    if(fresh&&stored.plugin_id===currentId){
     if(!payload){
      const clean=sanitizeDeepLink(stored.deep_link);
      if(clean){
       payload={
        plugin_id:currentId,
        page:stored.page||'',
        title:stored.title||'',
        kind:stored.kind||'',
        deep_link:clean,
       };
      }
     }
     sessionStorage.removeItem(PENDING_DEEPLINK_KEY);
    }else if(!fresh){
     sessionStorage.removeItem(PENDING_DEEPLINK_KEY);
    }
   }
  }catch{}
 }
 if(!payload){
  try{
   const params=new URLSearchParams(location.search||'');
   const reconstructed={};
   for(const [k,v] of params.entries()){
    if(TARGET_QUERY_KEYS.has(k)&&v.trim())reconstructed[k]=v.trim().slice(0,256);
   }
   if(Object.keys(reconstructed).length){
    const umo=(params.get('umo')||params.get('scope')||'').trim();
    if(umo){reconstructed.umo=umo;reconstructed.scope=umo;}
    payload={plugin_id:currentId||'',deep_link:reconstructed};
   }
  }catch{}
 }
 if(payload){
  deepLinkDelivered=true;
  window.dispatchEvent(new CustomEvent('dynamics-cmdk-deeplink',{detail:payload}));
 }
 return payload;
}

function refresh(automatic=false){
 if(!root||navigating)return Promise.resolve(false);
 if(loading)return refreshRequest;
 loading=true;
 root.setAttribute('aria-busy','true');
 if(!automatic)feedback(feedbackNode(),msg('正在读取互通状态…'),'loading');
 refreshRequest=(async()=>{
  try{
   const bridge=getBridge();
   if(!bridge)throw Error(tr('请从 AstrBot 控制台打开'));
   if(bridge.ready)await timed(bridge.ready());
   const raw=await timed(bridge.apiGet('series_presence',{}));
   if(raw?.status==='error'||raw?.ok===false)throw Error(raw.message||tr('读取失败'));
   const data=raw?.data??raw;
   if(!Array.isArray(data?.plugins))throw Error(tr('读取失败'));
   cached=data;
   feedback(feedbackNode(),'');
   window.dispatchEvent(new CustomEvent('dynamics-presence-updated',{detail:data}));
   consumeIncomingDeepLink(guessCurrentId(data));
   return true;
  }catch(error){
   feedback(feedbackNode(),error?.message||msg('互通状态读取失败'),'error');
   consumeIncomingDeepLink(guessCurrentId(cached));
   return false;
  }finally{
   loading=false;
   root.setAttribute('aria-busy','false');

  }
 })();
 return refreshRequest;
}

/* =========================================================================
 * GLOBAL CTRL+K COMMAND PALETTE
 * ========================================================================= */
let cmdkModal=null,cmdkInput=null,cmdkList=null,cmdkReturnFocus=null;
let cmdkItems=[],cmdkSelected=0,cmdkTimer=null,cmdkSeq=0,cmdkAbort=null;

function ensureCmdK(){
 if(cmdkModal)return cmdkModal;
 const backdrop=node('div','','sp-cmdk-backdrop');
 backdrop.id='dynamics-cmdk-modal';
 backdrop.hidden=true;
 backdrop.addEventListener('click',event=>{if(event.target===backdrop)closeCmdK();});

 const dialog=node('div','','sp-cmdk-dialog');
 dialog.setAttribute('role','dialog');
 dialog.setAttribute('aria-modal','true');
 setText(dialog,msg('全局快捷跳转与搜索'),'aria-label');

 const head=node('div','','sp-cmdk-head');
 head.append(icon('search',16));
 const input=document.createElement('input');
 input.type='search';
 input.className='sp-cmdk-input';
 input.autocomplete='off';
 input.spellcheck=false;
 setText(input,msg('搜索面板、群聊、记忆或指令…'),'placeholder');
 setText(input,msg('全局快捷跳转与搜索'),'aria-label');
 input.addEventListener('input',()=>handleCmdKQuery(input.value));
 input.addEventListener('keydown',handleCmdKKeydown);
 head.append(input,node('kbd','ESC','sp-cmdk-kbd'));

 const list=node('div','','sp-cmdk-list');
 list.setAttribute('role','listbox');

 const foot=node('div','','sp-cmdk-foot');
 foot.append(
  node('span',msg('↑↓ 选择 · Enter 打开 · Esc 关闭')),
  node('span',msg('输入关键词可跨插件检索群聊、记忆与提案')),
 );

 dialog.append(head,list,foot);
 backdrop.append(dialog);
 document.body.append(backdrop);

 cmdkModal=backdrop;
 cmdkInput=input;
 cmdkList=list;
 return backdrop;
}

function collectLocalCommands(){
 const items=[];
 const currentId=guessCurrentId(cached);

 // The palette indexes this plugin's pages, not the installed plugin list.
 const seenTabs=new Set();
 const tabSelector='.series-tabs > button, .series-tabs > a, .plugin-nav-more-menu > button, .ds-more-menu-panel > button, .ds-more-menu-panel > a, [role="tab"]';
 for(const el of document.querySelectorAll(tabSelector)){
  if(root?.contains(el)||el.disabled||el.hidden)continue;
  const label=(el.textContent||'').replace(/\s+/g,' ').trim();
  if(!label||seenTabs.has(label))continue;
  seenTabs.add(label);
  items.push({
   group:tr('当前页签'),
   kind:tr('当前页签'),
   icon:'tab',
   title:label,
   subtitle:PLUGIN_META[currentId]?tr(PLUGIN_META[currentId].name):document.title,
   action:()=>{
    const parentDetails=el.closest('details');
    if(parentDetails)parentDetails.open=false;
    el.click();
    el.focus?.({preventScroll:true});
   },
  });
 }

 // 3. Page-registered custom commands
 for(const provider of commandProviders){
  try{
   const provided=provider();
   if(Array.isArray(provided)){
    for(const entry of provided){
     if(!entry||!entry.title||typeof entry.action!=='function')continue;
     items.push({
      group:entry.group||tr('快捷动作'),
      kind:entry.kind||tr('快捷动作'),
      icon:entry.icon||'sparkle',
      title:String(entry.title),
      subtitle:String(entry.subtitle||''),
      action:entry.action,
     });
    }
   }
  }catch{}
 }

 // 4. Built-in quick actions
 items.push({
  group:tr('快捷动作'),
  kind:tr('快捷动作'),
  icon:document.documentElement.dataset.uiTheme==='night'?'sun':'moon',
  title:tr('切换日间 / 夜间主题'),
  subtitle:tr(document.documentElement.dataset.uiTheme==='night'?'切换到日间模式':'切换到夜间模式'),
  action:()=>{
   const btn=document.querySelector('#theme-toggle, .series-theme, .plugin-theme-toggle, .dw-theme');
   if(btn){btn.click();return;}
   const next=document.documentElement.dataset.uiTheme==='night'?'day':'night';
   document.documentElement.dataset.uiTheme=next;
   try{localStorage.setItem('chat_dynamics_ui',next);}catch{}
  },
 });

 if(getSharedScope()){
  items.push({
   group:tr('快捷动作'),
   kind:tr('快捷动作'),
   icon:'close',
   title:tr('清除当前跨面板会话筛选'),
   subtitle:formatScopeLabel(getSharedScope()),
   action:()=>setSharedScope('',{syncUrl:true,emit:true}),
  });
 }

 items.push({
  group:tr('快捷动作'),
  kind:tr('快捷动作'),
  icon:'refresh',
  title:tr('刷新全系列插件状态'),
  subtitle:tr('插件联动状态'),
  action:()=>{refresh(false);},
 });

 return items;
}

function appendTimedOutNotice(timedOutPlugins){
 if(!cmdkList||!Array.isArray(timedOutPlugins)||!timedOutPlugins.length)return;
 const names=timedOutPlugins.map(id=>{
  const meta=PLUGIN_META[id];
  return meta?tr(meta.name):String(id);
 }).filter(Boolean);
 if(!names.length)return;
 cmdkList.append(node('div',msg('部分插件检索超时，已显示已返回结果：{0}',names.join('、')),'sp-cmdk-status sp-cmdk-partial'));
}

function renderCmdKList(items,{queryText='',searching=false,timedOutPlugins=[]}={}){
 if(!cmdkList)return;
 cmdkItems=items;
 if(cmdkSelected>=items.length)cmdkSelected=Math.max(0,items.length-1);
 cmdkList.replaceChildren();

 if(!items.length&&!searching){
  cmdkList.append(node('div',msg('没有找到与「{0}」匹配的结果',queryText),'sp-cmdk-empty'));
  appendTimedOutNotice(timedOutPlugins);
  return;
 }

 let lastGroup='';
 items.forEach((item,index)=>{
  if(item.group&&item.group!==lastGroup){
   lastGroup=item.group;
   cmdkList.append(node('div',item.group,'sp-cmdk-group'));
  }
  const btn=node('button','',`sp-cmdk-item${index===cmdkSelected?' is-selected':''}`);
  btn.type='button';
  btn.setAttribute('role','option');
  btn.setAttribute('aria-selected',String(index===cmdkSelected));
  btn.dataset.cmdkIdx=String(index);
  if(item.disabled)btn.disabled=true;

  const main=node('div','','sp-cmdk-item-main');
  const ico=node('span','','sp-cmdk-item-icon');
  ico.append(icon(item.icon||'sparkle',15));
  const text=node('div','','sp-cmdk-item-text');
  text.append(node('div',item.title,'sp-cmdk-item-title'));
  if(item.subtitle)text.append(node('div',item.subtitle,'sp-cmdk-item-sub'));
  main.append(ico,text);
  btn.append(main);
  if(item.kind)btn.append(node('span',item.kind,'sp-cmdk-kind'));

  btn.addEventListener('mouseenter',()=>{
   cmdkSelected=index;
   paintCmdKSelection();
  });
  btn.addEventListener('click',()=>activateCmdKItem(index));
  cmdkList.append(btn);
 });

 if(searching){
  cmdkList.append(node('div',msg('正在联合检索兄弟插件…'),'sp-cmdk-status'));
 }else{
  appendTimedOutNotice(timedOutPlugins);
 }
}

function paintCmdKSelection(){
 if(!cmdkList)return;
 for(const el of cmdkList.querySelectorAll('.sp-cmdk-item')){
  const active=Number(el.dataset.cmdkIdx)===cmdkSelected;
  el.classList.toggle('is-selected',active);
  el.setAttribute('aria-selected',String(active));
  if(active)el.scrollIntoView?.({block:'nearest'});
 }
}

function activateCmdKItem(index){
 const item=cmdkItems[index];
 if(!item||item.disabled)return;
 closeCmdK();
 Promise.resolve().then(()=>item.action()).catch(()=>{});
}

function handleCmdKKeydown(event){
 if(event.key==='Escape'){event.preventDefault();closeCmdK();return;}
 if(event.key==='ArrowDown'){
  event.preventDefault();
  if(cmdkItems.length){cmdkSelected=(cmdkSelected+1)%cmdkItems.length;paintCmdKSelection();}
  return;
 }
 if(event.key==='ArrowUp'){
  event.preventDefault();
  if(cmdkItems.length){cmdkSelected=(cmdkSelected-1+cmdkItems.length)%cmdkItems.length;paintCmdKSelection();}
  return;
 }
 if(event.key==='Enter'){
  event.preventDefault();
  activateCmdKItem(cmdkSelected);
 }
}

async function fetchFederatedSearch(q,signal=null){
 const empty={items:[],timedOutPlugins:[]};
 const bridge=getBridge();
 if(!bridge?.apiGet||signal?.aborted)return empty;
 const currentId=guessCurrentId(cached);
 const hub=cached?.plugins?.find?.(p=>p.id===HUB_ID);
 // Avoid pointless remote calls if Sovereign Core is explicitly known missing/disabled.
 if(currentId!==HUB_ID&&hub&&(hub.state==='missing'||hub.state==='disabled'||hub.state==='unloaded'))return empty;
 const endpoint=currentId===HUB_ID
  ?'series_search'
  :`series_workspace/panel/${HUB_ID}/series_search`;
 try{
  const raw=await timed(
   bridge.apiGet(endpoint,{q,scope:getSharedScope()||'',limit:12}),
   FEDERATED_SEARCH_TIMEOUT_MS,
   signal,
  );
  if(signal?.aborted||raw?.status==='error'||raw?.ok===false)return empty;
  const data=raw?.data??raw;
  const list=Array.isArray(data?.items)?data.items:[];
  const timedOutPlugins=Array.isArray(data?.timed_out_plugins)
   ?data.timed_out_plugins.map(v=>String(v||'').trim()).filter(Boolean)
   :[];
  const items=list.map(entry=>{
   const pluginId=String(entry.plugin_id||'');
   const meta=PLUGIN_META[pluginId]||{icon:'search',page:''};
   return {
    group:tr('跨插件搜索'),
    kind:String(entry.kind||tr('跨插件搜索')),
    icon:meta.icon,
    title:String(entry.title||''),
    subtitle:String(entry.subtitle||''),
    action:()=>{
     if(pluginId&&pluginId===currentId){
      window.dispatchEvent(new CustomEvent('dynamics-cmdk-deeplink',{detail:entry}));
      return;
     }
     const target=cached?.plugins?.find?.(p=>p.id===pluginId)||{
      id:pluginId,
      page:entry.page||meta.page,
      can_open:Boolean(pluginId&&(entry.page||meta.page)),
      current:false,
     };
     const deepLink=sanitizeDeepLink(entry.deep_link);
     const scope=(deepLink&&typeof deepLink==='object'&&(deepLink.scope||deepLink.umo))
      ?String(deepLink.scope||deepLink.umo)
      :undefined;
     return navigatePlugin(target,undefined,{scope,deepLink,entry});
    },
   };
  }).filter(item=>item.title);
  return {items,timedOutPlugins};
 }catch{
  return empty;
 }
}

function handleCmdKQuery(rawQuery){
 clearTimeout(cmdkTimer);
 const seq=++cmdkSeq;
 if(cmdkAbort){cmdkAbort.abort();cmdkAbort=null;}
 const q=String(rawQuery||'').trim();
 const term=q.toLowerCase();
 const allLocal=collectLocalCommands();
 const matched=term
  ?allLocal.filter(item=>`${item.title} ${item.subtitle} ${item.kind}`.toLowerCase().includes(term))
  :allLocal;
 cmdkSelected=0;
 if(!q){
  renderCmdKList(matched,{queryText:q,searching:false});
  return;
 }
 const controller=typeof AbortController==='function'?new AbortController():null;
 cmdkAbort=controller;
 renderCmdKList(matched,{queryText:q,searching:Boolean(getBridge()?.apiGet)});
 cmdkTimer=setTimeout(async()=>{
  if(seq!==cmdkSeq||controller?.signal?.aborted||!cmdkModal||cmdkModal.hidden)return;
  const {items:remote,timedOutPlugins}=await fetchFederatedSearch(q,controller?.signal);
  if(seq!==cmdkSeq||controller?.signal?.aborted||!cmdkModal||cmdkModal.hidden||String(cmdkInput?.value||'').trim()!==q)return;
  renderCmdKList([...matched,...remote],{queryText:q,searching:false,timedOutPlugins});
 },140);
}

export function openCmdK(){
 const modal=ensureCmdK();
 cmdkReturnFocus=document.activeElement;
 modal.hidden=false;
 cmdkInput.value='';
 handleCmdKQuery('');
 setTimeout(()=>cmdkInput?.focus?.({preventScroll:true}),10);
}

export function closeCmdK(){
 clearTimeout(cmdkTimer);
 cmdkSeq++;
 if(cmdkAbort){cmdkAbort.abort();cmdkAbort=null;}
 if(cmdkModal)cmdkModal.hidden=true;
 cmdkReturnFocus?.focus?.({preventScroll:true});
 cmdkReturnFocus=null;
}

/* =========================================================================
 * BOOTSTRAP & BACKWARD-COMPATIBLE GLOBAL CONTRACT
 * ========================================================================= */
if(root){
 mountTools();
 // Explicit companion actions still resolve their host capability on demand.
 Promise.resolve().then(async()=>{
  const bridge=getBridge();
  if(bridge?.ready)await timed(bridge.ready());
 }).catch(()=>{}).finally(()=>consumeIncomingDeepLink(guessCurrentId(null)));
}

document.addEventListener('keydown',event=>{
 if((event.ctrlKey||event.metaKey)&&!event.altKey&&String(event.key||'').toLowerCase()==='k'){
  event.preventDefault();
  if(cmdkModal&&!cmdkModal.hidden)closeCmdK();
  else openCmdK();
  return;
 }
 if(event.key==='Escape'){
  if(cmdkModal&&!cmdkModal.hidden){event.preventDefault();closeCmdK();return;}

 }
});

// Cabin objects and sibling panels reuse the exact same availability, dirty-edit and host-navigation checks.
window.DynamicsSeriesNavigation={
 async open(id,transition){
  if(await refresh(false)!==true)throw Error(tr('互通状态读取失败'));
  const target=cached?.plugins?.find(plugin=>plugin.id===id);
  if(!target?.can_open||target.current)throw Error(tr('此插件当前不可打开'));
  return navigatePlugin(target,transition);
 },
 openCmdK,
 closeCmdK,
 refresh,
 getPresence(){return cached;},
 registerCommands(providerFn){
  if(typeof providerFn!=='function')return ()=>{};
  commandProviders.add(providerFn);
  return ()=>commandProviders.delete(providerFn);
 },
};
