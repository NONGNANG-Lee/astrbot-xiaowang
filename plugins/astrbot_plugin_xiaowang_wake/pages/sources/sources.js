"use strict";
const el = id => document.getElementById(id);
const form = el("search"), group = el("group"), query = el("query");
const items = el("items"), state = el("state"), pager = el("pager");
const bridge = window.AstrBotPluginPage;
const formatTime = x => new Date(x).toLocaleString("zh-CN", {hour12:false});
let page = 1, currentQuery = "", sequence = 0;

function add(parent, tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  parent.append(node);
  return node;
}

function render(item) {
  const article = add(items, "article");
  const heading = add(article, "div", "", "row");
  add(heading, "h2", item.title);
  add(heading, "time", "收录于 " + formatTime(item.created_at));
  add(article, "p", item.text);
  if (item.status !== "ok") {
    const labels = {missing:"未记录来源", changed:"正文已修改，原始来源需重新核对", invalid:"来源记录不完整"};
    add(article, "small", labels[item.status] || "来源未知");
    return;
  }
  const people = new Map();
  for (const row of item.sources) {
    if (!people.has(row.sender_id)) people.set(row.sender_id, []);
    people.get(row.sender_id).push(row);
  }
  const panel = add(article, "details");
  add(panel, "summary", "查看来源 · " + people.size + " 人 · " + item.sources.length + " 条消息");
  for (const [id, messages] of people) {
    const person = add(panel, "div", "", "person");
    add(person, "span", "提供者 OpenID", "dim");
    add(person, "code", id);
    for (const row of messages) {
      add(person, "span", "群消息记录 #" + row.history_id +
        (row.recorded_at ? "　" + formatTime(row.recorded_at) : ""), "dim");
    }
  }
}

async function load(n) {
  const token = ++sequence;
  items.replaceChildren();
  pager.hidden = true;
  state.textContent = "正在读取知识库…";
  try {
    if (!bridge) throw Error("bridge");
    await bridge.ready();
    const res = await bridge.apiPost("page/sources", {group:group.value, query:currentQuery, page:n});
    if (token !== sequence) return;
    const data = res.data || res;
    if (!Array.isArray(data.items)) throw Error("result");
    group.replaceChildren();
    for (const kb of data.groups) group.add(new Option(kb.name + "（" + kb.count + "）", kb.name));
    group.value = data.group;
    page = n;
    state.textContent = !data.groups.length ? "暂无小汪的群知识库" :
      !data.items.length ? (currentQuery ? "未找到匹配的知识，试试其他关键词" : "本群还没有收录知识") :
      (currentQuery ? "查询结果" : "最近收录") + " · 本页 " + data.items.length + " 条";
    data.items.forEach(render);
    el("prev").disabled = page <= 1;
    el("next").disabled = !data.more;
    el("page").textContent = "第 " + page + " 页";
    pager.hidden = !data.more && page === 1;
  } catch {
    if (token === sequence) state.textContent = "加载失败，请在已登录的 AstrBot 管理后台刷新重试";
  }
}
form.onsubmit = e => { e.preventDefault(); currentQuery = query.value.trim(); load(1); };
group.onchange = () => { currentQuery = query.value = ""; load(1); };
el("refresh").onclick = () => { currentQuery = query.value.trim(); load(1); };
el("next").onclick = () => load(page + 1);
el("prev").onclick = () => load(page - 1);
load(1);
