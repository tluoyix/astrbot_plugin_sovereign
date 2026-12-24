import { mountPluginSideNav, extractContentPath, signedContentHref, setNavNote } from "./plugin_nav.js";

mountPluginSideNav("sovereign");

// endpoint 是相对名，父窗口补上插件名，拼成 /astrbot_plugin_sovereign/sovereign/status
const API = { status: "sovereign/status", rehearsal: "sovereign/rehearsal", trace: "sovereign/trace" };
const MODE_LABEL = { off: "静默", shadow: "影子", takeover: "接管" };
const $ = (id) => document.getElementById(id);

function fmtAgo(sec) {
  if (sec === null || sec === undefined || sec < 0) return "—";
  if (sec < 60) return Math.round(sec) + " 秒";
  if (sec < 3600) return Math.round(sec / 60) + " 分";
  return Math.round(sec / 3600) + " 时";
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// 账本是机器可读证据，保留原始码；面板给人读，所以译成中文并把原码括在后面备查。
const REASON = {
  addressed: "被点名", interject: "插话命中", interject_missed: "插话未命中",
  cooldown: "冷却中", energy_floor: "能量低于下限",
  energy_below_interject: "能量不足以插话", energy_too_low_for_open_topic: "能量不够开新话题",
  mode_off: "静默态", foreign_veto: "其他成员正在交谈", skipped: "规则判沉默",
  jev_low_value_chatter: "低价值闲聊", jev_other_recipient: "对方在和其他成员说话",
  jev_platform_other_recipient: "@ 了别人", jev_low_confidence_acknowledged: "低置信但接住",
  tick_lucky: "主动起话头命中", tick_lucky_missed: "主动起话头未命中",
  empty: "空消息", question: "问句", ambient: "环境插话", talking_to_myself: "自说自话",
  open: "开放话题", duel: "两人对话", i_was_there: "我刚说过", pair: "双人转",
};
const THREAD_KIND = { open: "开放话题", foreign: "其他成员之间", adjacent: "延续上文", mine: "与机器人对话" };
const ACT = { reply: "接话", light: "轻插", deep: "深聊", silent: "沉默" };
const TIMING = { direct: "直答", continue: "续聊", light: "轻插" };
const SRC = { rules: "规则", model: "模型" };
const SURFACE = {
  part: "内容段", system_prompt: "系统提示", prompt: "用户提示",
  contexts: "历史消息", func_tool: "工具面",
};

function zh(code, map) {
  if (!code) return "";
  return map[code] ? `${map[code]}（${code}）` : code;
}
function zhShort(code, map) {
  return (code && map[code]) || code || "—";
}

function threadText(seg) {
  if (!seg) return "";
  const kind = (seg.match(/^(?:thread=)?(\w+)/) || [])[1];
  const reason = (seg.match(/reason=(\w+)/) || [])[1];
  const pair = (seg.match(/pair=([^ |]+)/) || [])[1];
  const recent = (seg.match(/self_recent=(\d+)/) || [])[1];
  return [
    zh(kind, THREAD_KIND),
    reason ? "依据 · " + zh(reason, REASON) : "",
    pair && pair !== "-" ? "双人转 " + pair : "",
    recent !== undefined ? `我最近 ${recent} 句` : "",
  ].filter(Boolean).join(" · ");
}

function jevText(seg) {
  if (!seg) return "";
  const act = (seg.match(/act=(\w+)/) || [])[1];
  const reason = (seg.match(/reason=(\w+)/) || [])[1];
  const target = (seg.match(/target='([^']*)'/) || [])[1];
  const w = (seg.match(/w=([\d.]+)/) || [])[1];
  const src = (seg.match(/src=(\w+)/) || [])[1];
  return [
    zh(act, ACT),
    reason ? zh(reason, REASON) : "",
    target ? "对象 " + target : "",
    w !== undefined ? "权重 " + w : "",
    src ? zh(src, SRC) : "",
  ].filter(Boolean).join(" · ");
}

function injectItemText(item) {
  const m = item.match(/^\[(留|丢)\]\s*(\w+)\s*·\s*([^·]+?)\s*·\s*(.*)$/);
  if (!m) return item;
  return `[${m[1]}] ${zh(m[2], SURFACE)} · ${m[3].trim()} · ${m[4]}`;
}

function bridgeReady(timeout = 4000) {
  return new Promise((resolve, reject) => {
    const started = Date.now();
    (function wait() {
      const b = window.DynamicsPanelBridge || window.AstrBotPluginPage;
      if (b && typeof b.apiGet === "function") return resolve(b);
      if (Date.now() - started > timeout) return reject(new Error("页面桥未就绪"));
      setTimeout(wait, 60);
    })();
  });
}

function unwrap(payload) {
  if (!payload || typeof payload !== "object") throw new Error("空响应");
  if (payload.status === "error" || payload.ok === false) {
    throw new Error(payload.error || payload.message || "请求失败");
  }
  return payload.data !== undefined ? payload.data : payload;
}

const data = {}, problems = new Set();
const params = new URLSearchParams(location.search);
let scope = params.get("umo") || "", selected = "", view = 0, paused = false, busy = false;
let current, visible = [], lastTrend = 0, previousList = "";
const array = x => Array.isArray(x) ? x.filter(Boolean) : [];
const rows = () => array(data.trace?.items);
const sessions = () => array(data.status?.sessions);
const activeScope = () => scope || current?.umo || "";
window.DynamicsGetActiveScope = activeScope;
const empty = txt => '<div class="empty">'+esc(txt)+'</div>';
const known = x => typeof x === "number" && Number.isFinite(x);
const num = x => known(x) ? x.toLocaleString("zh-CN") : "—";
const val = (k,v) => '<div class="kv"><span>'+esc(k)+'</span><b>'+esc(v ?? "—")+'</b></div>';
const title = (k,s="") => '<div class="head"><h3>'+esc(k)+'</h3><span class="minor">'+esc(s)+'</span></div>';
const key = c => JSON.stringify([data.trace?.day,c.umo,c.trace]);
const label = u => String(u || "会话未记录").replace(":GroupMessage:"," · 群 ").replace(":FriendMessage:"," · 私聊 ");
const textOf = c => c.text || "（无正文）";
const pct = x => known(x) ? (x*100).toFixed(1)+"%" : "—";
const compact = x => !known(x) ? "—" : x >= 1e6 ? (x/1e6).toFixed(2)+"M" : x>=10000 ? (x/1e3).toFixed(1)+"k" : num(x);
const measure = (k,v) => '<div class="measure"><b>'+esc(v)+'</b><small>'+esc(k)+'</small></div>';
const failed = s => ["error","timeout","invalid","cancelled","crash"].includes(s?.status);
const statusName = s => ({ok:"完成",error:"调用失败",timeout:"超时",invalid:"摘要无效",cancelled:"已取消",degraded:"已降级",skipped:"已跳过",crash:"执行失败"})[s?.status] || s?.status || "无记录";
function outcome(c) {
  if (c.exit) return "sent";
  if (c.rehearsal) return "demo";
  if ([c.logic_stage,c.language_stage,c.planner].some(failed)) return "error";
  if (c.wall?.speak===false || c.verdict==="skipped" || c.verdict==="peer_bot_weight") return "quiet";
  return "other";
}
const labels = {sent:"已发送",demo:"彩排",error:"异常",quiet:"未参与",other:"未确认"};
const badge = c => '<span class="tag '+(outcome(c)==="quiet"?"quietly":outcome(c))+'">'+labels[outcome(c)]+'</span>';
Object.assign(REASON,{peer_bot_weight:"Bot 互动降权",peer_bot_round_limit:"达到 Bot 轮次上限",sovereign_shadow_silent:"观察模式",sovereign_dry_run:"演练模式"});
function spark() {
  const values = array(data.metrics?.timeline).map(x=>x.calls).filter(known);
  if (values.length<2) return "";
  const max = Math.max(1,...values);
  const line = values.map((n,i)=>(i*130/(values.length-1)).toFixed(1)+","+(39-n*34/max).toFixed(1)).join(" ");
  return '<svg class="spark" viewBox="0 0 130 44" role="img" aria-label="全系列近 24 小时调用量趋势"><polygon fill="currentColor" opacity=".08" points="0,44 '+line+' 130,44"/><polyline points="'+line+'" fill="none" stroke="currentColor" stroke-linejoin="round" stroke-width="1.8"/></svg>';
}
function metrics(){
  const d=data.status||{}, t=d.totals||{}, m=data.metrics?.summary||{};
  $("mode").textContent = data.status ? [d.persona,MODE_LABEL[d.mode]||"未知模式",d.dry_run?"只彩排":""].filter(Boolean).join(" · ") : "暂无状态";
  $("sv-strip").innerHTML = '<div class="statsGroup"><div class="head">统御核心 · 本次运行</div><div class="statsRow">'+
    measure("观测消息",num(t.seen))+measure("判断可回复",num(t.said))+measure("已发送",num(t.sent))+'</div></div>'+
    '<div class="statsGroup"><div class="head">全系列 · 近 24 小时<button data-open="console" data-tab="telemetry">运行遥测 ↗</button></div><div class="statsRow">'+
    measure("模型调用",num(m.calls))+measure("总 Token",compact(m.total_tokens ?? (m.input_tokens+m.output_tokens)))+
    measure("缓存命中",m.input_tokens>0 ? pct(m.cache_hit_rate):"—")+spark()+'</div></div>';
}
function statePanel(){
  const id=activeScope();
  const s=sessions().find(s=>s.umo===id);
  const meter=(name,n,offset=0)=>'<div class="meter"><span>'+name+'</span><i><u style="width:'+(known(n)?Math.max(0,Math.min(100,(n+offset)*100/(1+offset))):0)+'%"></u></i><b>'+num(n)+'</b></div>';
  $("sv-sessions").innerHTML = title("会话状态","当前快照")+(s?
    '<p class="scopeName">'+esc(label(id))+'</p><div class="energy"><div class="ring" style="--fill:'+Math.min(100,Math.max(0,Number(s.energy)||0))+'%"><b>'+num(s.energy)+'</b></div><div><strong>当前能量</strong><p class="minor">'+
    (s.cooldown_left>0?"冷却 "+num(s.cooldown_left)+" 秒":"基础插话率 "+num(s.interject_base)+"%")+'</p></div></div><div class="pad">'+
    meter("亲和",s.affect?.warmth,1)+meter("波动",s.affect?.volatility)+meter("专注",s.affect?.focus)+
    '<hr>'+val("情绪底色",s.baseline||"—")+val("上下文",num(s.lines)+" 条")+val("距最近消息",fmtAgo(s.last_msg_ago))+'<button class="p2button" data-observe="current">会话观测</button></div>':empty("暂无对应的会话快照"));
  const rehearsal = array(data.rehearsal?.items).filter(r=>!scope || (r.umo ? r.umo===scope : data.rehearsal.day===data.trace?.day && rows().some(c=>c.trace===r.trace && c.umo===scope && c.rehearsal)));
  $("sv-said").innerHTML = title("今日彩排","未发送")+(rehearsal.map(r=>'<div class="tile"><div class="minor">'+esc(r.ts)+' · '+esc(r.trigger||"触发消息未记录")+'</div><p>'+esc(r.say)+'</p></div>').join("")||empty("暂无彩排记录"));
}
function sessionList(){
  const d=data.status||{},t=d.totals||{};
  $("sessionList").innerHTML='<div class="tile">'+val("定时检查",d.tick?.enabled?num(d.tick.interval)+" 秒":"关闭")+val("Planner / 降级",num(t.planned)+" / "+num(t.degraded))+val("Jev 模型 / 回退",num(t.jev_model)+" / "+num(t.jev_fallback))+'</div>'+
    sessions().map(s=>'<button class="tile" data-pick="'+esc(s.umo)+'"><b>'+esc(label(s.umo))+'</b>'+val("能量 / 上下文",num(s.energy)+" / "+num(s.lines)+" 条")+val("最近消息距今",fmtAgo(s.last_msg_ago))+'</button>').join("");
}


function mask(value){
  return String(value??"").replace(/(Bearer\s+|(?:api[_-]?key|access[_-]?token|asset_token|password|secret)["']?\s*[:=]\s*["']?)[^\s"',;&]+/gi,"$1***")
    .replace(/\bsk-[\w-]{12,}/g,"***").replace(/\b1[3-9]\d{9}\b/g,"[已隐藏手机号]");
}
const evidence = (k,v)=>v?'<details class="evidence"><summary>'+esc(k)+'</summary><pre>'+esc(mask(v))+'</pre></details>':"";
function stage(name,body,note="",state=""){
  return '<div class="stage"><span class="pin '+state+'"></span><div><div class="head"><h4>'+esc(name)+'</h4><span class="num">'+esc(note)+'</span></div><p>'+esc(body||"无记录")+'</p></div></div>';
}
function timing(c) {
  const l=c.logic_stage?.ms, g=c.language_stage?.ms;
  if (!known(l)||!known(g)||!(l+g)) return "";
  return '<div class="duration" aria-hidden="true"><i style="flex:'+l+'"></i><i style="flex:'+g+'"></i></div><div class="legend"><span>逻辑区 '+num(l)+' ms</span><span>语言区 '+num(g)+' ms</span></div>';
}
function stages(c){
  const w=c.wall,p=c.planner,l=c.logic_stage,g=c.language_stage;
  const ms=s=>known(s?.ms)?num(s.ms)+" ms":"";
  const style=s=>!s||s.status==="skipped"?"absent":failed(s)?"fail":"";
  const jev=jevText(c.jev).replace(/（\w+）/g,"");
  const reason=zhShort(w?.reason||c.verdict,REASON);
  const lines=[
    stage("对话归属",threadText(c.thread).replace(/（\w+）/g,"")||"未记录对话关系",MODE_LABEL[c.mode]||"",c.thread?"":"absent"),
    stage("参与判断 · Jev",jev||reason,w?(w.speak?"允许参与":"未参与"):"",w||c.jev?"":"absent"),
    w?stage("回复判定",reason+" · 能量 "+num(w.energy)+" · 概率 "+pct(w.p)+" · 抽样 "+num(w.roll),zhShort(w.timing,TIMING)):"",
    p?stage("回应规划 · Planner",p.hint||statusName(p),p.target?"对象 "+p.target:statusName(p),style(p)):"",
    l?stage("逻辑区 · Logic",statusName(l)+" · 可用工具 "+num(l.available)+" 个 · 调用 "+num(l.calls)+" 次"+(l.calls&&l.names?" · "+l.names:""),ms(l),style(l)):"",
    g?stage("语言区 · Language",statusName(g)+(known(c.zones?.lang)?" · 提示词 "+num(c.zones.lang)+" 字":""),ms(g),style(g)):"",
    c.exit?stage("宿主发送","已记录发送 "+num(c.exit.chars)+" 字",known(c.exit.secs)&&c.exit.secs>=0?"全程 "+num(c.exit.secs)+" s":""):""
  ];
  return lines.join("")+timing(c)+evidence("查看判断依据",[c.thread,c.jev,c.model!=="-"?c.model:"",c.verdict].filter(Boolean).join("\n"));
}
function injection(c) {
  const i=c.inject,z=c.zones,t=c.tools;
  return (i?val("检查方式",i.mode==="observe"?"只观察":i.mode==="enforce"?"执行过滤":i.mode)+
    val("外来内容",num(i.incoming)+" 字")+val("保留 / 丢弃 / 裁剪",[i.kept,i.dropped,i.cut].map(num).join(" / "))+
    evidence("注入明细",array(i.items).map(v=>injectItemText(String(v))).join("\n")):empty("该轮没有注入检查记录"))+
    (z?"<hr>"+val("逻辑区输入",num(z.logic)+" 字")+val("语言区输入",num(z.lang)+" 字")+val("隔离检查",z.leaks==="-"?"未记录泄漏":z.leaks):"")+
    (t?val("工具清单",num(t.count)+" 个")+evidence("可用工具",t.names):"")+
    (c.logic_stage?val("实际工具调用",num(c.logic_stage.calls)+" 次")+evidence("调用工具",c.logic_stage.calls?c.logic_stage.names:""):"")+
    '<p class="note">以上长度按字符计算。模型用量可在全系列运行遥测中查看。</p>';
}
function snapshots(c) {
  const s=data.trace?.snapshots?.[c.trace];
  if (!s || !c.umo || s.umo!==c.umo || (s.trace && String(s.trace)!==String(c.trace))) return empty("未找到与本轮、当前会话同时匹配的快照。");
  const labels={prepared:"已准备", cancelled:"派发前已取消", dispatched:"已交给宿主", delivered:"收到发送回执"};
  const describe=v=>v ? String(v.chars)+" 字 · SHA-256 "+String(v.sha256) : "无记录";
  return evidence("派发状态",labels[s.status]||"未知")+
    evidence("逻辑区系统提示",describe(s.logic))+evidence("情境",describe(s.scene))+
    evidence("想法摘要",describe(s.idea))+evidence("语言区准备稿",describe(s.prepared?.prompt))+
    evidence("语言区派发稿",describe(s.dispatched?.prompt))+
    evidence("系统提示或正文变化",s.changed===true?"已变更":s.changed===false?"一致":"未派发");
}
let previousDetail="";
function detail(keep=false){
  const c=current, box=$("detail");
  if (!c){previousDetail="";box.innerHTML=title("单轮详情")+empty("没有符合条件的消息。可以切换会话或清空筛选。");return;}
  const saved=keep?[...box.querySelectorAll("details[open]")].map(x=>x.querySelector("summary").textContent):[];
  const r=outcome(c);
  const answer=c.exit?.said||c.rehearsal?.say||(
    r==="error"?["逻辑区","语言区","规划"].map((k,i)=>[k,[c.logic_stage,c.language_stage,c.planner][i]]).filter(([,s])=>failed(s)).map(([k,s])=>k+" · "+statusName(s)).join("，"):
    r==="quiet"?zhShort(c.wall?.reason||c.verdict,REASON):"暂未找到本轮的发送记录");
  const tabs=["处理过程","注入与工具","输入快照"];
  const markup='<div class="head"><h3>单轮详情</h3><button class="p2button" data-observe="turn">模块观测</button>'+badge(c)+'</div><div class="subject">'+esc(textOf(c))+'</div>'+
    '<div class="meta">'+esc(c.ts)+' · '+esc(label(c.umo))+' · #'+esc(c.trace)+'</div>'+
    '<div class="answer '+(r==="quiet"?"quietly":r)+'"><div class="head"><b>'+({sent:"实际回复",demo:"彩排内容 · 未发送",quiet:"未参与原因",error:"异常阶段",other:"发送状态"})[r]+'</b><span>'+
    (known(c.exit?.secs)&&c.exit.secs>=0?"全程 "+num(c.exit.secs)+" s":"")+'</span></div><p>'+esc(answer)+'</p></div>'+
    '<div class="tabs">'+tabs.map((k,i)=>'<button data-view="'+i+'" aria-pressed="'+(view===i)+'">'+k+'</button>').join("")+'</div>'+
    [stages,injection,snapshots][view](c);
  if(keep && previousDetail===markup)return;
  previousDetail=markup;box.innerHTML=markup;
  for(const d of box.querySelectorAll("details")) d.open=saved.includes(d.querySelector("summary").textContent);
}
function filter(){
  const q=$("search").value.trim().toLowerCase(), o=$("filter").value;
  visible=rows().filter(c=>(!scope||scope===c.umo)&&(!o||outcome(c)===o)&&
    [c.text,c.trace,c.exit?.said,c.rehearsal?.say,c.umo].some(x=>String(x??"").toLowerCase().includes(q)));
  const old=selected;
  current=visible.find(c=>key(c)===selected)||visible[0];
  selected=current?key(current):"";
  if(old!==selected) view=0;
  $("qty").textContent=visible.length;
  $("day").textContent=data.trace?.day||"";
  const list=$("sv-chains");
  const html=visible.map((c,i)=>'<button class="msg" data-index="'+i+'" aria-pressed="'+(current===c)+'"><div class="head"><time>'+esc(c.ts)+'</time>'+badge(c)+'</div><span class="text">'+esc(textOf(c))+'</span><span class="minor">'+esc(label(c.umo))+' · '+esc(zhShort(c.wall?.reason||c.verdict,REASON))+'</span></button>').join("")||empty(data.trace?"暂无匹配消息":"未读取到决策记录");
  if(html!==previousList){list.innerHTML=html;previousList=html;}
  detail(old===selected);statePanel();
}
function render(){
  const choices=new Set([...sessions(),...rows()].map(c=>c.umo).filter(Boolean));
  if(scope)choices.add(scope);
  $("scope").innerHTML='<option value="">全部会话</option>'+[...choices].map(u=>'<option value="'+esc(u)+'">'+esc(label(u))+'</option>').join("");
  $("scope").value=scope;
  metrics();sessionList();filter();
}
function selectScope(id){
  scope=id;selected="";$("scope").value=id;
  $("search").value="";$("filter").value="";
  try {const u=new URL(location.href);u.searchParams.set("umo",id);history.replaceState(history.state,"",u);} catch {}
  filter();
}
$("scope").onchange=e=>selectScope(e.target.value);
$("search").oninput=filter;
$("filter").onchange=filter;


function deadline(p){
  let timer;
  return Promise.race([p,new Promise((_,reject)=>{timer=setTimeout(()=>reject(new Error("超时")),7500);})]).finally(()=>clearTimeout(timer));
}
async function openPage(btn){
  btn.disabled=true;
  try {
    const b=await bridgeReady();
    const raw=await deadline(b.apiGet("page_nav",{page:btn.dataset.open,theme:params.get("theme")||""}));
    const path=signedContentHref(extractContentPath(raw),params.get("theme")||"");
    if(!path || !/^\/(?!\/)/.test(path)) throw new Error();
    const to=new URL(path,location.href);
    if(btn.dataset.tab)to.searchParams.set("tab",btn.dataset.tab);
    await window.SovereignTheme?.flush();
    location.assign(to.href);
  }catch{setNavNote("无法取得页面地址，请稍后重试。",true);}
  finally{btn.disabled=false;}
}
$("workspace").addEventListener("click",e=>{
  const b=e.target.closest("button");if(!b)return;
  const {open,pick,index,view:next}=b.dataset;
  if(b.dataset.observe){openEvidence(b.dataset.observe);return;}
  if(open){void openPage(b);return;}
  if(pick){selectScope(pick);$("scope").scrollIntoView({block:"center"});}
  if(index!=null){
    current=visible[Number(index)];selected=key(current);view=0;previousList=null;
    for(const el of $("sv-chains").querySelectorAll("button")) el.setAttribute("aria-pressed",String(el===b));
    detail();statePanel();
    if(matchMedia("(max-width:720px)").matches){$("detail").focus({preventScroll:true});$("detail").scrollIntoView({block:"start"});}
  }
  if(next!=null){view=Number(next);detail();$("detail").querySelector('[data-view="'+view+'"]').focus({preventScroll:true});}
});
const parts={status:"运行状态",trace:"处理记录",rehearsal:"彩排",metrics:"运行遥测"};
async function refresh(manual=false){
  if(busy || panelDialog.open || (!manual && (paused||document.hidden)))return;
  busy=true;$("sv-reload").disabled=true;
  try{
    const b=await bridgeReady();
    const jobs={...API};
    if(manual||Date.now()-lastTrend>=60000){jobs.metrics="series_telemetry";lastTrend=Date.now();}
    await Promise.all(Object.entries(jobs).map(async ([k,endpoint])=>{
      try{
        const next=unwrap(await deadline(b.apiGet(endpoint,k==="metrics"?{window:"24h"}:{})));
        if(!next || typeof next!=="object")throw new Error();
        data[k]=next;problems.delete(k);
      }catch{problems.add(k);delete data[k];}
    }));
    if(panelDialog.open)return;
    render();
    $("warnings").textContent=problems.size?[...problems].map(k=>parts[k]).join("、")+"暂时不可用，可手动刷新。":"";
    $("sv-stamp").textContent=new Date().toLocaleTimeString("zh-CN",{hour12:false})+" 更新";
  }catch{$("warnings").textContent="未能加载监控数据，请刷新重试。";}
  finally{busy=false;$("sv-reload").disabled=false;}
}
$("sv-reload").onclick=()=>refresh(true);
$("pause").onclick=()=>{
  paused=!paused;$("pause").textContent=paused?"恢复刷新":"暂停刷新";
  $("pause").setAttribute("aria-pressed",String(paused));if(!paused)refresh();
};
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh();});
function panelCards(parts, current=false) {
  const labels = {
    jev:"参与判断 Jev", planner:"回应规划 Planner", veto:"否决检查", logic:"逻辑区 Logic", language:"语言区 Language",
    initial:"首次", tool_followup:"工具返回后续调", retry:"重试", additional:"追加", ok:"完成", running:"执行中",
    started:"已开始", skipped:"已跳过", degraded:"降级", error:"失败", timeout:"超时", cancelled:"已取消",
    not_reached:"未到达", deferred:"延后", disabled:"已关闭", empty_output:"空输出", dispatched:"已交接",
    reuse_logic:"复用逻辑区",reserve_tool_followup:"预留工具续调", shadow:"影子观察", local_only:"仅本地", direct:"直接互动",
    reserve_logic_language:"预留逻辑区和语言区", not_needed:"无需规划", poke:"戳一戳", active:"启用",
    mention:"提及", previous:"原判断", estimate:"关系推断", preview:"预判", weight:"互动权重", delivery:"已送达",
    explicit_reply:"明确引用", gate:"参与决策", observe:"仅观察", hint:"提供提示", skip:"跳过", platform:"平台记录",
    baseline:"基线", blocked:"已拦截", retained:"保留", commit:"送达确认",
    thread_reply:"本地接话复核", thread_recipient:"本地受话人复核", explicit_mention:"明确提及", pending_followup:"待接续的提问", reply_followup:"连续追问", quote:"引用",
    memory:"长期记忆", working_memory:"工作记忆", jargon:"黑话", affection:"好感", horizons:"见闻", world:"世界",
    emotion:"情绪", expression:"表达", tools:"工具", history:"历史", language_isolation:"语言区隔离",
    no_tool_result:"无工具返回", not_provided:"未提供", clipped:"已裁剪", outside_zone:"不属于此区",
    no_tools:"无工具", policy:"规则限制", budget:"预算限制", unverified_surface:"无法核实输入",
    rechecked_out:"复核后移除", result_not_observed:"未见工具结果", standalone:"独立调用",
    awake:"清醒", asleep:"睡眠", calm:"平静", natural:"自然心跳", astrbot_plugin_fish_heart:"鱼的心",
    joy:"愉悦", stress:"压力", fatigue:"疲劳", partial_drives:"仅部分维度可用",
    trace_unavailable:"未找到可归属该轮的记录", trace_not_found:"查无此轮", ambiguous_trace:"轮次归属不唯一",
    trace_ambiguous:"轮次归属不唯一", session_changed:"会话已变更", session_missing:"会话不存在",
    session_unavailable:"会话不可用", unsupported_scope:"此会话类型不支持", scope_disabled:"此会话未开启",
    baseline_disabled:"情绪底色未开启", learning_unavailable:"学习模块不可用", no_evidence:"暂无记录",
    not_observed:"暂无观测", no_observation:"暂无观测", no_dispatch:"未发起调用", recalled:"已撤回",
    heartbeat_expired:"心跳已过期", observation_expired:"观测已过期", unavailable:"暂不可用"
  };
  const list=x=>Array.isArray(x)?x.filter(v=>v!=null):[];
  const safe=x=>x==null||x===""?"—":mask(String(x)).slice(0,150);
  const zh=x=>Object.hasOwn(labels,x)?labels[x]:safe(x);
  const yn=x=>x===true?"是":x===false?"否":"—";
  const join=(...xs)=>xs.filter(x=>x!=null&&x!=="").join(" · ");
  const pair=(a,b)=>num(a)+" / "+num(b);
  const kv=(k,v)=>val(safe(k),safe(v));
  const note=x=>'<p class="note">'+esc(safe(x))+'</p>';
  const more=(text,html)=>html?'<details class="evidence"><summary>'+esc(safe(text))+'</summary>'+html+'</details>':"";
  const stamp=x=>known(x)?new Date(x*1000).toLocaleString("zh-CN",{hour12:false}):"—";
  const trace=x=>current&&x!=null?"#"+safe(x):"";
  function card(key,name,render) {
    const part=parts?.[key], d=part?.data;
    let body;
    if(part?.available===true && d) {
      try {body=render(d);} catch {body=note("该项记录格式异常");}
    }
    if(!body) body=note(zh(part?.reason||"no_evidence"));
    return '<section class="p2card">'+title(name,trace(d?.trace??d?.turn?.trace))+body+'</section>';
  }
  function threshold(row) {
    if(!row) return "";
    const mode = {global:"全局", shadow:"仅对照", apply:"分群生效", invalid:"分群配置无效，沿用全局"}[row.mode];
    const wake = {ambient:"普通发言", quote:"引用其他成员", name:"昵称"}[row.wake];
    if(!mode || !wake) return "";
    return kv("问卷门槛",join(wake,mode,"生效值 "+num(row.effective)))+
      (row.candidate==null ? "" :
        kv("全局 / 分群候选",pair(row.baseline,row.candidate))+
        kv("问卷建议参与（全局 / 候选）",yn(row.baseline_join)+" / "+yn(row.candidate_join))+
        note("两次判断共用一份问卷，最终发言还受群门控和否决检查约束。"));
  }
  function budget(d) {
    const state = d.stages || {};
    const terms = {rules:"规则",direct:"直接唤醒",skipped:"跳过",fallback:"回退",valid:"有效",allow:"放行",
      withhold:"拦截",not_used:"未启用",outdated:"已失效",issued:"已取用",discarded:"已丢弃",confirmed_text:"文字已确认",
      confirmed_media:"媒体已确认",confirmed_mixed:"文字及媒体已确认",partial:"部分已确认",
      unconfirmed:"送达待确认",failed:"发送失败"};
    const reasons = {local_gate:"本地准入未通过",stop:"已停止",wait:"等待补充",peer:"对他人说话",
      rule_silent:"本地静默",ambiguous:"问卷参与判断",legacy:"已有准入路径",direct:"明确请求",
      jev_decline:"问卷建议静默",veto:"角色否决",reserve:"预留回复额度",stale:"回合已失效",uncertain:"无法确认对象"};
    const plans = {none:"无需单独规划",integrated:"逻辑区同时处理",separate:"独立规划"};
    const reason = d.permit?.reason;
    const plan = Object.hasOwn(plans,d.strategy) ? kv("策略处理",plans[d.strategy]) : "";
    const permission = Object.hasOwn(reasons,reason) ? kv("许可依据",reasons[reason]) : "";
    const trail = [["question","问卷"],["advice","统御建议"],["gate","合并许可"],["veto","自主否决"],
      ["exit","语言请求"],["delivery","送达证据"]].map(([key,label]) =>
        Object.hasOwn(terms,state[key]) ? kv(label,terms[state[key]]) : "").join("");
    const events=list(d.events).map((e,i)=>{
      const tool=e.kind==="tool", t=e.tokens;
      const label=tool?"工具 "+num(e.number):join(zh(e.stage),e.cause&&zh(e.cause),e.kind==="handoff"?"宿主交接":"");
      return kv((i+1)+"  "+label,join(zh(e.status),known(e.ms)?num(e.ms)+" ms":""))+
        (known(e.queue_ms) && known(e.provider_ms) ? kv("排队 / 模型耗时",pair(e.queue_ms,e.provider_ms)+" ms") : "")+
        (!tool&&t?kv("输入 / 输出 / 缓存 Token",pair(t.input,t.output)+" / "+num(t.cached_input)):"");
    }).join("");
    return kv("模型调用 / 上限",pair(d.used,d.limit))+kv("工具调用",num(d.tools)+(d.tools_truncated?"（仅展示部分）":""))+
      trail+permission+plan+threshold(d.jev_threshold)+
      (d.planner?kv("Planner",join(zh(d.planner.status),d.planner.reason&&zh(d.planner.reason))):"")+
      Object.entries(d.fallbacks||{}).map(([k,v])=>kv(zh(k)+" 回退",zh(v))).join("")+
      (d.denied?kv("预算拒绝",join(zh(d.denied.stage),zh(d.denied.reason))):"")+
      (d.language_block?kv("语言区拦截",zh(d.language_block)):"")+events+
      note("按插件调用顺序排列，宿主重试不可见。未返回的用量记作 —。");
  }
  function injection(d) {
    const g=d.guard;
    return list(d.calls).map((c,i)=>{
      const sources=Object.entries(c.sources||{}), t=c.tools;
      const names=sources.filter(([,v])=>v.injected===true).map(([k])=>zh(k));
      const rows=sources.map(([k,v])=>kv(zh(k),join(v.injected===true?"已注入":v.injected===false?"未注入":"未知",
        known(v.chars)?num(v.chars)+" 字":"",v.reason&&zh(v.reason)))).join("");
      return kv((i+1)+"  "+zh(c.region),c.reason?zh(c.reason):"固定 "+num(c.fixed_chars)+" · 动态 "+num(c.dynamic_chars)+" 字")+
        (t?kv("工具候选 / 可执行",pair(t.candidates,t.executable))+kv("策略 / 预算移除",pair(t.policy_removed,t.budget_removed))+
          kv("工具返回",num(t.result_chars)+" 字"):"")+
        more((i+1)+"  "+zh(c.region)+" · "+(names.join("、")||"查看各来源"),rows);
    }).join("")+(g&&typeof g.enforced==="boolean"?kv(g.enforced?"执行过滤":"观察过滤","候选 "+num(g.candidate_count)+" · 裁剪 "+num(g.cut)):"")+
      note("各来源可重叠。字符数不代表 Token 或缓存命中量。");
  }
  function relation(d) {
    const s=d.stats||{}, r=s.relation, p=s.precheck, b=s.bot;
    const roles=new Map(list(d.nodes).map(n=>[n.id,n.role]));
    const who=id=>roles.get(id)==="self"?"助手":roles.get(id)==="group"?"全群":(roles.get(id)==="peer_bot"?"Bot ":"")+safe(id);
    const targets=x=>list(x).map(who).join("、")||"未确定";
    const turns=list(d.turns).slice(0,current?5:1).map(row=>{
      const a=row.relation, e=a?.estimate, w=row.weight, l=row.round, h=row.precheck;
      const edges=list(d.edges).filter(x=>x.message_id===row.message_id&&x.trace===row.trace);
      const to=e?.kind==="group"?"全群":e?.kind==="self"?who(row.sender_id):targets(e?.ids);
      return (current&&row.trace?note(trace(row.trace)):"")+
        (a?kv(zh(a.mode),who(row.sender_id)+" → "+to)+
          kv("判断依据",join(zh(e?.reason),pct(e?.confidence),e?.ambiguous?"有歧义":""))+
          (a.previous?kv("原判断对象",targets(a.previous.ids)):"")+kv("新判断实际生效",yn(a.applied))+
          more("候选对象",list(e?.candidates).map(c=>kv(who(c.user_id),join(zh(c.reason),num(c.score)))).join("")):"")+
        (h?kv("预检 · "+zh(h.mode),"调用 "+yn(h.called)+" · 跳过 "+yn(h.skipped)):"")+
        (w?kv("Bot 倍率",join(zh(w.scene),"×"+num(w.factor),"连续 "+num(w.depth)))+
          kv("场景 / 连续倍率",pair(w.scene_factor,w.chain_factor))+kv("抽样 / 实际拦截",num(w.sample)+" / "+yn(w.blocked)):"")+
        (l?kv(l.shadow?"影子轮次":"Bot 轮次",pair(l.used,l.limit)+" · 拦截 "+yn(l.blocked)):"")+
        more(join("关系明细",trace(row.trace)),edges.map(x=>kv(who(x.source)+" → "+who(x.target),
          join(zh(x.kind),zh(x.mode),x.reason&&zh(x.reason)))).join(""));
    });
    return (current&&r?kv("新旧判断一致率",pct(r.agreement_rate)+" · 比较 "+num(r.compared)+" 次"):"")+
      (current&&p?kv("可省 / 已调用",pair(p.would_save,p.calls)):"")+
      (current&&b?kv("降权拦截 / 轮限拦截",pair(b.weight_blocked,b.round_blocked)):"")+
      (current?list(d.round_limits).map(l=>kv(who(l.peer_id),pair(l.used,l.limit)+" · "+num(l.reset_in)+" 秒后重置")).join(""):"")+
      (turns[0]||"")+more("其他近期判断",turns.slice(1).join(""));
  }
  function memory(d) {
    const fact=(k,v)=>v?kv(k,join(safe(v.summary),safe(v.source_ref))):"";
    return kv("版本 / 锚点",num(d.version)+" / "+safe(d.anchor_ref))+fact("话题",d.current_topic)+fact("目标",d.goal)+
      [["未决问题",d.open_questions],["待确认",d.pending_confirmations],["待处理",d.pending_items],["已送达的承诺",d.commitments]]
        .map(([k,items])=>list(items).map(v=>fact(k,v)).join("")).join("")+
      more("来源消息",list(d.sources).map(x=>kv(join(x.ref,x.author_ref==="assistant"?"助手":x.author_ref),
        join(x.trigger_ref?"回应 "+safe(x.trigger_ref):"",stamp(x.wall_timestamp)))).join(""));
  }
  function emotion(d) {
    const e=d.emotion||{}, s=d.sleep||{}, trend=list(d.trend);
    const dims=values=>Object.entries(values||{}).map(([k,n])=>zh(k)+" "+num(n)).join(" · ");
    return kv("心情",join(e.mood,e.mode&&zh(e.mode),e.reason&&zh(e.reason)))+kv("观测维度",dims(e.dimensions))+
      kv("睡眠",join(zh(s.state),s.delayed===true?"推迟入睡":"",s.reason&&zh(s.reason)))+
      kv(zh(d.source),stamp(d.observed_at))+(d.fallback_reason?kv("回退原因",zh(d.fallback_reason)):"")+
      (current?more("最近 "+num(Math.min(10,trend.length))+" 次心跳",trend.slice(-10).map(t=>kv(stamp(t.tick_ts),join(dims(t.dimensions),zh(t.sleep_state)))).join("")):"");
  }
  function expression(d) {
    const t=d.turn, u=d.usage, inv=d.inventory;
    return (t?kv("情境",t.situation)+kv("候选 / 入选 / 注入",pair(t.candidate_count,t.selected_count)+" / "+num(t.injected_count))+
      kv("已送达文本命中",join(num(t.delivered_hit_count),t.delivery_incomplete?"回执不完整":""))+
      more("逐条核对",list(t.expressions).filter(x=>x.candidate||x.selected||x.injected||x.delivered_hit).map(x=>
        kv(x.phrase,"入选 "+yn(x.selected)+" · 注入 "+yn(x.injected)+" · 命中 "+yn(x.delivered_hit))).join("")):"")+
      (current&&inv?kv("学习样本",num(inv.sample_count)+" 条 · "+num(inv.window_days)+" 天")+
        more("表达库",list(inv.expressions).map(x=>kv(x.phrase,list(x.situations).join("、"))).join("")):"")+
      (current&&u?more("近 "+num(u.turns)+" 轮 · 命中 / 有回执",list(u.expressions).map(x=>kv(x.phrase,pair(x.delivered_hit,x.delivery_known))).join("")):"")+
      note("命中仅表示已送达的文本出现了该表达。");
  }
  return (current?note("各模块展示本会话的近期记录，最近一次观测可能来自不同话轮。"):"")+
    card("budget","调用顺序与预算",budget)+card("injection","按需注入与分区",injection)+
    card("relation","对话对象与 Bot",relation)+card("memory","工作记忆与来源",memory)+
    card("emotion","情绪与睡眠",emotion)+card("expression","表达学习与使用",expression);
}

// A single on-demand request, scoped to the open dialog. Discard late replies.
const panelDialog = $("p2-dialog");
let evidenceGeneration=0, evidenceMode="turn";
const panelBody=$("p2-body");
async function loadEvidence(mode) {
  const token=++evidenceGeneration;
  const umo=activeScope();
  const trace=mode==="turn" ? String(current?.trace||"") : null;
  evidenceMode=mode;
  for(const btn of panelDialog.querySelectorAll("[data-period]")) {
    btn.setAttribute("aria-pressed",String(mode===btn.dataset.period));
    btn.disabled=btn.dataset.period==="turn"&&(!current?.trace || !current.umo);
  }
  $("p2-caption").textContent=label(umo)+(trace?"　#"+trace:"");
  panelBody.innerHTML=empty("正在读取本会话的记录…");
  panelBody.scrollTop=0;
  if(!umo || (mode==="turn" && (!trace || current?.umo!==umo))) {
    panelBody.innerHTML=empty("请选择带有完整会话和追踪编号的记录。");return;
  }
  try {
    const b=await bridgeReady();
    const v=unwrap(await deadline(b.apiGet("sovereign/evidence",trace?{umo,mode,trace}:{umo,mode})));
    if(token!==evidenceGeneration||!panelDialog.open)return;
    if(v?.umo!==umo||v?.trace!==trace||v?.mode!==mode||!v?.parts)throw new Error();
    panelBody.innerHTML='<div class="p2grid">'+panelCards(v.parts, mode==="current")+'</div>';
  } catch {
    if(token===evidenceGeneration && panelDialog.open)
      panelBody.innerHTML=empty("未读取到对应的观测记录。会话可能已结束，或当前后端尚未接入观测接口。");
  }
}
function openEvidence(mode){
  if(!panelDialog.open)panelDialog.showModal();
  void loadEvidence(mode);
}
panelDialog.addEventListener("close",()=>{evidenceGeneration++;panelBody.replaceChildren();});
panelDialog.addEventListener("click",e=>{
  const btn=e.target.closest("[data-period]");
  if(btn)void loadEvidence(btn.dataset.period);
});
$("p2-refresh").onclick=()=>loadEvidence(evidenceMode);

refresh(true);
setInterval(()=>refresh(),10000);
