"use strict";
const el = id => document.getElementById(id);
const bridge = window.AstrBotPluginPage;
const group = el("group"), list = el("list"), query = el("search");
let rows = [], policy, chosen, seq = 0;

function add(parent, tag, value, cls) {
  const node = document.createElement(tag);
  if (value) node.textContent = value;
  if (cls) node.className = cls;
  parent.append(node);
  return node;
}
function showPolicy(p, storage) {
  const full = rows.length >= storage.max_items || storage.used_bytes >= storage.max_bytes;
  el("modes").hidden = false;
  el("modes").textContent = (!p.learn ? "暂停学习" : full ? "收藏空间已满" : "学习中") + " · " +
    (p.send ? "允许发图" : "暂停发图");
  const mib = 1024 * 1024;
  const used = storage.used_bytes > 0 && storage.used_bytes < mib / 100 ? "不足 0.01" :
    (storage.used_bytes / mib).toFixed(2);
  el("storage").textContent = "本群库存 " + rows.length + " / " + storage.max_items + " 张 · 已用 " +
    used + " / " + (storage.max_bytes / mib) + " MiB" + (full ? " · 移除旧图后可继续收录" : "");
  el("storage").hidden = false;
  el("learn").textContent = "首次出现以 " + p.first_percent + "% 概率抽查，只有可爱程度达到 90 分才收录。近 14 天每出现 3 次有 " +
    p.popular_percent + "% 概率抽查，同一人两分钟内连发算一次。";
  el("send").textContent = "轻松接话时，" + p.only_percent + "% 只发表情包，" + p.after_percent +
    "% 说完再配图，其余用文字。同群同一张图每 " + p.repeat_minutes + " 分钟内最多自动发 " + p.repeat_limit +
    " 次，达到上限就换图。没有合适的图就不发。无人点名时有 " + p.ambient_percent +
    "% 的机会主动发图，两次至少相隔 30 分钟，距上次发图至少 " +
    p.interval_minutes + " 分钟。明确点图不抽签，也不占用上述次数。";
}
function paint() {
  list.replaceChildren();
  const filter = query.value.trim().toLowerCase();
  const matching = rows.filter(item => [item.meaning,...item.scenes].join(" ").toLowerCase().includes(filter));
  el("status").textContent = (filter ? "符合条件" : "本群收藏") + " · " + matching.length + " 张";
  el("empty").hidden = !!matching.length;
  el("emptyTitle").textContent = filter ? "没有找到匹配的表情" : "还没有收录表情包";
  el("emptyText").textContent = filter ? "换个关键词，或者清空搜索条件看看全部表情" :
    policy.learn ? "群友发来常用或特别可爱的表情后，小汪会挑选合适的图，在这里展示它学到的含义和用法" : "当前已暂停学习，可在插件配置中开启";
  el("foot").textContent = rows.length ? "近 14 天的出现次数已排除短时间内重复发送。动图在这里显示首帧。" : "";
  for (const item of matching) {
    const card = add(list,"article");
    const pic = add(card,"div","","picture");
    const img = add(pic,"img");
    img.alt = item.meaning;
    img.loading = "lazy";
    img.src = "data:image/jpeg;base64," + item.thumb;
    add(pic,"span",item.reason === "requested" ? "指定学习" : item.reason === "cute" ? "特别可爱" : "群里常用","badge");
    const copy = add(card,"div","","copy");
    add(copy,"p",item.number + " 号 · " + item.meaning);
    const tags = add(copy,"div","","tags");
    for (const scene of item.scenes) add(tags,"span",scene);
    const footer = add(card,"div","","actions");
    add(footer,"small","近 14 天出现 " + item.seen + " 次 · 已用 " + item.sent_count + " 次");
    const btn = add(footer,"button","移除","danger");
    btn.onclick = () => {chosen = {item:item.id,group:group.value}; el("remove").showModal();};
  }
}
async function load(extra={}) {
  const current = ++seq;
  group.disabled = query.disabled = el("refresh").disabled = true;
  el("status").textContent = "正在读取表情…";
  el("storage").hidden = el("modes").hidden = true;
  el("foot").textContent = "";
  el("empty").hidden = true;
  list.replaceChildren();
  rows = [];
  try {
    await bridge.ready();
    const res = await bridge.apiPost("page/memes",{group:group.value,...extra});
    if (current !== seq) return;
    const data = res.data || res;
    if (!Array.isArray(data.items)) throw Error("result");
    group.replaceChildren();
    for (const [key, count] of Object.entries(data.groups)) group.add(new Option("小汪群知识-" + key + "（" + count + "）",key));
    if (!group.options.length) group.add(new Option("暂无群记录",""));
    group.value = data.group;
    rows = data.items.map((item, index) => ({...item, number: index + 1}));
    policy = data.policy;
    showPolicy(policy, data.storage);
    paint();
  } catch {
    if (current === seq) el("status").textContent = "操作未确认，请刷新检查表情库或重新登录后台";
  } finally {
    if (current === seq) group.disabled = query.disabled = el("refresh").disabled = false;
  }
}
el("refresh").onclick = () => load();
group.onchange = () => {query.value=""; load();};
query.oninput = paint;
el("cancel").onclick = () => el("remove").close();
el("confirm").onclick = () => {
  el("remove").close();
  if (chosen && chosen.group === group.value) load({...chosen, action:"block",confirm:"block_in_group"});
  chosen = null;
};
group.replaceChildren();
load();
