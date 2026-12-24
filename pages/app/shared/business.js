/* Local page navigation only. No bridge calls, value indexing or draft storage. */
import { msg } from "./series-ui.js";

const page = document.body.dataset.qxWorkspace;
const root = document.querySelector(".plugin-main");
const layout = root?.querySelector(".qx-layout");
const selector = (id) => document.getElementById(id);
const norm = (s) => String(s || "").normalize("NFKC").toLocaleLowerCase().trim();
const mobile = matchMedia("(max-width: 900px)");
const groupNames = {
  learning: [["审核与资料", 3], ["批量与预览", 3], ["治理与分析", 4], ["词库与历史", 3], ["数据维护", 1]],
  world: [["角色与设定", 3], ["生活与创作", 5], ["环境", 2], ["运行与配置", 3]],
  horizons: [["订阅与账号", 2], ["阅读与兴趣", 4], ["内容审查", 3], ["运行与外联", 2]],
};
const aliases = {
  learnQueueTitle:"提案 待审 会话 群聊", learnLibraryTitle:"黑话 好感 表达 已批准",
  learnWorkbenchTitle:"词典 词条 词库", learnPurgeTitle:"清空 危险区",
  hzBiliTitle:"B站 bilibili cookie 共享凭据 抖动", hzSourcesTitle:"订阅 RSS 源 电子书 B站",
  hzOutreachTitle:"外联 分享 免打扰 共议", wdCardsTitle:"角色卡 SillyTavern 导入 导出",
  wdBooksTitle:"世界书 条目 匹配", wdProjectsTitle:"项目 续写 修订 大纲",
  wdMapTitle:"地点 路线 现实坐标 虚拟地图", wdClockTitle:"日程 时间 时钟",
};
const shortcuts = {
  console: [
    ["系统概览", ".overview-section"], ["会话观测", "#view-sessions", "tab-sessions"],
    ["群聊总控矩阵", "#view-matrix", "tab-matrix"], ["运行遥测", "#view-telemetry", "tab-telemetry"],
    ["参与与分寸", "#view-policy", "tab-policy"], ["插件联动", "#view-integrations", "tab-integrations"],
  ],
  persona: [
    ["人格来源", "#piPersonaTitle"], ["逻辑区 · Logic", "#persona_inject_logic"],
    ["语言区 · Language", "#persona_inject_language"], ["规划 · Planner", "#persona_inject_planner"],
    ["参与判断 · Jev", "#persona_inject_jev"],
  ],
  replay: [
    ["筛选会话", ".replay-controls"], ["话题时间线", "#railTitle"],
    ["检视详情", "#replayInspector"], ["问卷模拟", "#dryRunSandbox"],
  ],
  memory: [
    ["记忆范围", ".notebook-scope"], ["会话选择", ".session-toolbar"], ["角色生活", "#narrativePanel"],
    ["浏览记录", ".notebook-browser"], ["手写记录", "#addPanel"],
  ],
  setup: ["范围与昵称","模型接入","互动风格","核对变更"].map((label,i) =>
    [label,"#stepPanel" + (i+1),"stepBtn" + (i+1)]),
  sovereign: [
    ["运行概览", "#sv-strip"], ["最近消息", ".feed"], ["单轮详情", "#detail"],
    ["会话状态", "#sv-sessions"], ["当日彩排", "#sv-said"], ["运行参数", "#overview"],
  ],
};
const accent = {
  console: "M3 4h18v12H3z M8 20h8m-4 0v-4M6 11h3l2-4 3 6 2-3h2",
  replay: "M4 6v5h5M4 11a8 8 0 1 1 2 7M12 8v5l3 2",
  persona: "M8 8a4 4 0 1 0 8 0 4 4 0 1 0-8 0M4 21a8 7 0 0 1 16 0",
  learning: "M3 4h6l3 2 3-2h6v15h-6l-3 2-3-2H3zM12 6v15M6 9h3M6 13h2",
  horizons: "M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M16 8l-2.5 5.5L8 16l2.5-5.5z",
  world: "M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M3 12h18M12 3q-8 9 0 18 8-9 0-18",
  memory: "M5 3h14v18H5zM8 3v18m3-13h5m-5 4h4M3 7h3m-3 5h3m-3 5h3",
  setup: "M4 5h9m4 0h3M4 12h3m4 0h9M4 19h9m4 0h3M13 3h4v4h-4zM7 10h4v4H7zM13 17h4v4h-4z",
  sovereign: "M12 2l9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10",
};

function node(tag, cls, text) {
  const out = document.createElement(tag);
  if (cls) out.className = cls;
  if (text) out.textContent = text;
  return out;
}

function getEntries() {
  if (!layout) return (shortcuts[page] || []).map(([label, path, control]) => {
    const target = root.querySelector(path);
    return { label, target, control, search: norm(label) };
  }).filter(item => item.target);
  const groups = groupNames[page].flatMap(([group, size]) => Array(size).fill(group));
  return [...layout.querySelectorAll(".qx-stack > section.wire-card")].map((target, i) => {
    const title = target.querySelector("h2");
    const label = title.textContent.trim();
    const group = groups[i] || "";
    const search = [group, label, title.dataset.seriesText, aliases[title.id],
      ...[...target.querySelectorAll("h3")].map(h => h.textContent)].join(" ");
    return { label, target, group, search: norm(search) };
  });
}

function mount() {
  const header = root.querySelector(".series-heading");
  const entries = getEntries();
  if (!header || !entries.length) return;
  const mark = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  mark.setAttribute("viewBox","0 0 24 24");
  mark.setAttribute("aria-hidden","true");
  mark.classList.add("qx-emblem");
  const path = document.createElementNS(mark.namespaceURI,"path");
  path.setAttribute("d",accent[page]);
  mark.append(path);
  header.querySelector("h1")?.before(mark);
  const directory = node("details","qx-directory");
  directory.id = "qxDirectory";
  directory.open = !!layout && !mobile.matches;
  const summary = node("summary","qx-summary");
  summary.append(node("span", "", msg("本页目录")), node("span","qx-total",String(entries.length)));
  const body = node("div","qx-index");
  const find = node("input","qx-find");
  find.type = "search";
  find.id = "qxFind";
  find.placeholder = msg("查找栏目");
  find.autocomplete = "off";
  find.setAttribute("aria-label", find.placeholder);
  const list = node("nav","qx-links");
  list.setAttribute("aria-label",msg("页内导航"));
  const empty = node("p","qx-empty",msg("没有匹配的栏目，请换个关键词。"));
  empty.role = "status";
  empty.hidden = true;
  body.append(find, list, empty);
  directory.append(summary, body);
  const tools = node("div","qx-tools");
  tools.append(directory);
  if (layout) layout.prepend(tools);
  else {
    header.after(tools);
  }
  const returnButton = node("button","qx-return",msg("↑ 返回页首"));
  returnButton.type = "button";
  returnButton.id = "qxReturn";
  returnButton.hidden = true;
  root.append(returnButton);
  const top = root.querySelector("h1");
  returnButton.addEventListener("click", () => {
    top.tabIndex = -1;
    top.focus({preventScroll:true});
    window.scrollTo({top:0,behavior:"instant"});
  });

  let active;
  function select(item) {
    if (!item || item === active) return;
    active?.button.removeAttribute("aria-current");
    active = item;
    item.button.setAttribute("aria-current","location");
    if (directory.open && !directory.contains(document.activeElement) && !find.value) {
      const delta = item.button.offsetTop - list.scrollTop;
      if (delta < 0 || delta + item.button.offsetHeight > list.clientHeight) {
        list.scrollTop = item.button.offsetTop - list.clientHeight / 2;
      }
    }
  }
  function jump(item) {
    const control = item.control && selector(item.control);
    if (control) {
      if (control.disabled) return;
      control.click();
    }
    const target = item.target;
    if (target.matches("details")) target.open = true;
    if (!layout || mobile.matches) directory.open = false;
    requestAnimationFrame(() => {
      if (!target.getClientRects().length) return;
      const focus = target.matches("textarea,select,input") ? target : target.querySelector("h2,h3,summary") || target;
      if (!focus.matches("textarea,select,input,summary")) focus.tabIndex = -1;
      focus.focus({preventScroll:true});
      target.scrollIntoView({block:"start",behavior:"instant"});
      select(item);
    });
  }

  let group, groupNode;
  for (const [i,item] of entries.entries()) {
    if (item.group && item.group !== group) {
      group = item.group;
      groupNode = node("div","qx-cluster");
      groupNode.append(node("p","qx-group",msg(group)));
      list.append(groupNode);
    }
    const button = node("button","qx-jump");
    button.type = "button";
    button.dataset.qxJump = item.target.id || item.target.getAttribute("aria-labelledby") || String(i + 1);
    const num = String(i + 1).padStart(2,"0");
    const index = node("span","qx-number",num);
    index.setAttribute("aria-hidden","true");
    button.append(index, node("span","",msg(item.label)));
    if (item.target.classList.contains("danger-zone")) button.classList.add("qx-danger");
    item.button = button;
    item.target.classList.add("qx-destination");
    if (layout) {
      const heading = item.target.querySelector("h2");
      heading.dataset.qxNumber = num;
    }
    button.addEventListener("click",() => jump(item));
    (groupNode || list).append(button);
    const source = item.control && selector(item.control);
    if (source) {
      const sync = () => { button.disabled = source.disabled; };
      new MutationObserver(sync).observe(source,{attributes:true,attributeFilter:["disabled"]});
      sync();
    }
  }
  function filter() {
    const words = norm(find.value).split(/\s+/);
    let matches = 0;
    for (const entry of entries) {
      const visible = words.every(word => entry.search.includes(word));
      entry.button.hidden = !visible;
      if (visible) matches++;
    }
    for (const part of list.querySelectorAll(".qx-cluster")) {
      part.hidden = !part.querySelector("button:not([hidden])");
    }
    empty.hidden = matches !== 0;
    list.scrollTop = 0;
    summary.lastElementChild.textContent = String(matches);
  }
  find.addEventListener("input",filter);
  find.addEventListener("keydown",event => {
    if (event.isComposing) return;
    if (event.key === "Enter") {
      event.preventDefault();
      list.querySelector("button:not([hidden]):enabled")?.click();
    }
    if (event.key === "Escape") {
      event.preventDefault();
      if (find.value) {find.value = "";filter();}
      else {directory.open=false;summary.focus();}
    }
  });
  directory.addEventListener("keydown",event => {
    if (event.key === "Escape" && event.target !== find) {
      directory.open=false;
      summary.focus();
    }
  });
  if (layout) mobile.addEventListener("change", () => {directory.open = !mobile.matches;});

  // A long form stays mounted. The index only scrolls, never saves or refreshes.
  let frame = 0;
  function syncPosition() {
    frame = 0;
    returnButton.hidden = window.scrollY < Math.max(270, innerHeight * .65);
    if (layout) {
      const nearest = entries.filter(e => e.target.getBoundingClientRect().top <= Math.min(innerHeight * .34,240)).pop();
      select(nearest || entries[0]);
    }
  }
  function schedule() {if (!frame) frame = requestAnimationFrame(syncPosition);}
  window.addEventListener("scroll",schedule,{passive:true});
  window.addEventListener("resize",schedule,{passive:true});
  const panel = document.querySelector(".qx-topbar");
  if (panel && window.ResizeObserver) {
    new ResizeObserver(() => {
      const height = Math.ceil(panel.getBoundingClientRect().height);
      root.style.setProperty("--qx-offset",Math.min(height+24,Math.max(64,innerHeight / 3))+"px");
      schedule();
    }).observe(panel);
  }
  syncPosition();
}
if (root && page in accent) mount();
