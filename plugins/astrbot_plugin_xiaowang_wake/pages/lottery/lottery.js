"use strict";
const $ = id => document.getElementById(id);
const bridge = window.AstrBotPluginPage;
const tabs = [...document.querySelectorAll("nav button")];
const clock = new Intl.DateTimeFormat("zh-CN", {timeZone:"Asia/Shanghai", hourCycle:"h23", month:"2-digit", day:"2-digit", year:"numeric", hour:"2-digit",minute:"2-digit",second:"2-digit"});
const time = n => n ? clock.format(new Date(n*1000)) : "—";
const num = n => Number(n).toLocaleString("zh-CN", {maximumFractionDigits:2});
const half = n => num(n/2);
const energy = n => n == null ? "待核对" : num(n/100);
const status = {unbound:"未绑定", historical:"绑定前", none:"未触发", pending:"待发送", sending:"发送中", ack:"QQ 已确认", failed:"未发送", uncertain:"未确认"};
const outcome = {no_uid:"缺少 UID", free:"免费或零金额", unknown:"金额未确认", review:"金额待核对", credited:"已累计"};
status.merged = "已合并提醒";
const titles = {
  accounts:["B 站账号","群名片","汪汪币","累计抽奖","连续未中","下抽概率","剩余电池","连续打卡","上次中奖","操作"],
  draws:["抽奖时间","B 站 UID","抽数","本抽概率","随机数","抽奖结果","抽后未中","入账编号"],
  wins:["中奖时间","B 站 UID","抽数","本抽概率","随机数","中奖奖励","此前未中","入账编号"],
  adjustments:["调整时间","B 站 UID","操作人","调整前","变动","调整后"],
  grants:["编号","赠送时间","群名片","B 站 UID","赠送结果","获得汪汪币","抽后余额","群提醒"],
  gifts:["入账编号","送礼时间","B 站 UID","抽奖计入（电池）","抽奖","获得汪汪币","余量","群提醒"]
};
let filters = {view:"accounts",status:"all",query:"",focus:"",page:1};
let sequence = 0, loading = false;
function node(parent,tag,value,cls) {
  const el = document.createElement(tag);
  if (value != null) el.textContent = value;
  if (cls) el.className = cls;
  parent.append(el);
  return el;
}
function selectUID(uid) {
  if (filters.focus === uid) return;
  $("query").value = "";
  $("binding").value = "all";
  filters = {view:"draws",focus:uid,status:"all",query:"",page:1};
  load();
}
function row(item,view,canGrant,canUnbind) {
  const tr = node($("rows"),"tr");
  let col = 0;
  function cell(value,cls) {
    const td = node(tr,"td",value,cls);
    td.dataset.label = titles[view][col++];
    return td;
  }
  function id(showName=false) {
    const td = cell();
    if (showName && item.username) node(td,"span",item.username,"name");
    if (!item.bili_uid || filters.focus) node(td,"span",item.bili_uid || "—");
    else {
      const btn = node(td,"button",item.bili_uid,"uid");
      btn.title = "查看这个账号的明细";
      btn.onclick = () => selectUID(item.bili_uid);
    }
  }
  function receipt() {
    node(cell(),"span",status[item.notice] || "—",item.notice === "ack" ? "pill ok" :
      ["failed","uncertain"].includes(item.notice) ? "pill warn" : "muted");
  }
  if (view === "accounts") {
    id(true);
    if (item.bound_at) node(cell(),"span",item.display_name || "已绑定","name");
    else node(cell(),"span","未绑定","muted");
    node(cell(),"strong",half(item.points_half),"blue");
    const granted = item.granted_draws ? "含赠送 " + num(item.granted_draws) + " 抽 · " : "";
    node(cell(num(item.total_draws) + " 抽"),"small",granted + "中 " + num(item.wins_total) + " 次");
    const streak = cell();
    node(streak,"strong",item.miss_streak + " 抽");
    const track = node(streak,"span",null,item.miss_streak >= 50 ? "meter high" : "meter");
    node(track,"i").style.width = (item.miss_streak/98*100) + "%";
    node(cell(),"span",item.next_percent + "%",item.next_percent > 2 ? "pill warn" : "pill");
    node(cell(energy(item.remainder_centi) + " / 10"),"small","累计 " + energy(item.total_centi));
    cell(item.checkin_streak > 0 ? "已打卡 " + item.checkin_streak + " 天" : "未打卡");
    const ts = time(item.last_win_at).split(" ");
    const td = cell(item.last_win_at ? ts[0] : "尚未中奖","muted");
    if (ts[1]) node(td,"small",ts[1]);
    if (canGrant || canUnbind) {
      const action = cell(null,"action");
      if (item.bound_at) {
        const controls = node(action,"div",null,"accountActions");
        if (canGrant) {
          const button = node(controls,"button","赠送抽奖","grant");
          button.type = "button";
          button.title = "给 " + (item.display_name || item.bili_uid) + " 赠送 1 抽或 10 抽";
          button.onclick = () => openGift(item);
        }
        if (canUnbind) {
          const unlink = node(controls,"button","取消绑定","unbind");
          unlink.type = "button";
          unlink.title = "解除与 B 站 UID " + item.bili_uid + " 的绑定";
          unlink.setAttribute("aria-haspopup","dialog");
          unlink.onclick = () => openUnbind(item);
        }
      } else node(action,"span","需先绑定","muted");
    }
  } else if (view === "grants") {
    cell("#" + item.id);
    cell(time(item.created_at));
    node(cell(),"span",item.display_name || "这位群友","name");
    id();
    cell(item.draws + " 抽 · 中 " + item.wins);
    cell("+" + half(item.added_half),item.added_half ? "blue" : "");
    cell(half(item.balance_half));
    receipt();
  } else if (view === "gifts") {
    const entry = cell("#" + item.id);
    if (item.source === "checkin") node(entry,"small","打卡奖励");
    else if (item.gift_name) {
      const gift = item.gift_name + " × " + num(item.quantity);
      node(entry,"small",item.blind_name ? item.blind_name + " → " + gift : gift);
    }
    cell(time(item.event_time));
    id();
    const posted = item.outcome === "credited" || item.outcome === "free";
    const amount = cell(posted ? energy(item.centi) : "—");
    const why = item.source === "blind_pending" && item.outcome !== "no_uid" ? "盲盒待核对" :
      item.legacy_box ? "旧规则 · 按盒价" : outcome[item.outcome] || "待核对";
    node(amount,"small",why);
    if (item.blind_name) {
      const opened = item.opened_unit_centi == null ? "待核对" : energy(item.opened_unit_centi * item.quantity);
      node(amount,"small","实付 " + energy(item.paid_centi) + " · 开出 " + opened);
    } else if (!posted && item.centi != null) {
      node(amount,"small","待核对 " + energy(item.centi));
    }
    cell(item.draws + " 抽 · 中 " + item.wins);
    cell("+" + half(item.added_half),item.added_half ? "blue" : "");
    cell(item.remainder_centi == null ? "—" : energy(item.remainder_centi));
    receipt();
  } else if (view === "adjustments") {
    cell(time(item.created_at)); id(); cell("Metro");
    cell(half(item.before_half)); cell((item.delta_half > 0 ? "+" : "") + half(item.delta_half),"blue");
    node(cell(),"strong",half(item.after_half));
  } else {
    cell(time(item.created_at)); id();
    const draw = cell("第 " + num(item.draw_no) + " 抽");
    if (item.granted) node(draw,"small","赠送");
    cell(item.probability_bp/100 + "%");
    cell(item.roll_bp);
    node(cell(),"span",item.added_half ? "+0.5 汪汪币" : "未中",item.added_half ? "pill ok" : "muted");
    cell((view === "draws" ? item.misses_after : item.misses_before) + " 抽");
    cell("#" + item.event_id);
  }
}
function render(data) {
  const h = data.health, s = data.summary;
  $("live").textContent = !h.ready ? "账本等待同步" : h.connected ? "礼物监听在线" : "礼物监听待连接";
  $("live").className = h.ready && h.connected ? "badge ok" : "badge warn";
  $("heartbeat").textContent = "北京时间　·　账本同步 " + time(h.last_sync) + "　·　直播心跳 " + time(h.heartbeat);
  if (h.connected && h.gift_identity) {
    if (h.gift_identity === "owner") {
      $("live").textContent = "礼物监听在线 · 主播已验证";
    } else {
      $("live").textContent = "礼物监听在线 · 身份待核实";
      $("live").className = "badge warn";
      $("heartbeat").textContent += "　·　请到桌面顶栏「礼物登录」核实主播身份";
    }
    if (h.gift_report_checked) $("heartbeat").textContent += "　·　主播对账 " + time(h.gift_report_checked);
  }
  if (s.missing_uid) $("heartbeat").textContent += "　·　缺少送礼 UID " + num(s.missing_uid) + " 笔（" + energy(s.missing_centi) + " 电池），确认前不抽奖";
  $("balance").textContent = half(s.half) + " 枚";
  $("won").textContent = "共中奖 " + num(s.wins) + " 次";
  $("drawCount").textContent = num(s.draws) + " 抽";
  $("batteries").textContent = "累计 " + energy(s.centi) + " 电池";
  if (s.granted_draws) $("batteries").textContent += " · 另赠 " + num(s.granted_draws) + " 抽";
  $("people").textContent = num(s.accounts) + " 个";
  $("bindings").textContent = "已绑定 " + num(s.bound) + " · 未绑定 " + num(s.accounts-s.bound);
  $("notifications").textContent = s.failed ? num(s.failed) + " 条待核对" : s.pending ? num(s.pending) + " 条待发" : "无待发";
  $("notifications").className = s.failed ? "issues" : "";
  $("review").textContent = (s.failed ? "待发 " + num(s.pending) + " · " : "") + "待核对礼物 " + num(s.skipped) + " 笔";
  $("head").replaceChildren();
  const tr = node($("head"),"tr");
  const headers = data.view==="accounts" && !data.can_grant && !data.can_unbind ? titles.accounts.slice(0,-1) : titles[data.view];
  headers.forEach(title => node(tr,"th",title).scope="col");
  $("rows").replaceChildren();
  data.rows.forEach(item => row(item,data.view,data.can_grant,data.can_unbind));
  $("empty").hidden = !!data.rows.length;
  if (!data.rows.length) {
    const empty = {accounts:"还没有账号\n首次绑定或收到可记账的礼物后，账号会显示在这里",
      draws:"还没有抽奖记录\n同一账号每累计 10 电池抽一次",wins:"还没有中奖记录\n每次中奖会记入 0.5 汪汪币",
      grants:"还没有赠送记录\n可在账号余额里向已绑定的群友赠送抽奖",
      gifts:"还没有礼物入账\n连击汇总不会重复计入",adjustments:"还没有人工调账记录\n只有 Metro 本人可以在小汪群里调整余额"};
    $("empty").textContent = filters.query || filters.status !== "all" ? "没有符合条件的记录\n请换个关键词，或重置筛选条件" : empty[data.view];
  }
  const pages = Math.max(1, Math.ceil(data.total/data.page_size));
  $("count").textContent = "共 " + num(data.total) + " 条 · 每页 " + data.page_size + " 条";
  $("page").textContent = data.page + " / " + pages;
  $("prev").disabled = data.page <= 1;
  $("next").disabled = data.page >= pages;
}
async function load(quiet=false) {
  const seq = ++sequence;
  loading = true;
  tabs.forEach(btn => btn.setAttribute("aria-pressed",String(btn.dataset.view===filters.view)));
  $("selection").hidden = !filters.focus;
  $("selected").textContent = filters.focus ? "当前 UID " + filters.focus : "";
  if (!quiet) {
    $("empty").hidden = false;
    $("empty").textContent = "正在读取账本…";
    $("rows").replaceChildren();
    $("head").replaceChildren();
    $("prev").disabled = $("next").disabled = true;
  }
  try {
    await bridge.ready();
    const res = await bridge.apiPost("page/lottery",{...filters});
    if (seq !== sequence) return;
    const data = res.data || res;
    if (data.disabled) throw Error("disabled");
    if (!Array.isArray(data.rows) || !titles[data.view]) throw Error("data");
    if (!data.rows.length && filters.page > 1 && data.page_size > 0) {
      const last = Math.max(1, Math.ceil(data.total/data.page_size));
      if (last < filters.page) { filters.page = last; return load(quiet); }
    }
    $("stats").hidden = false;
    render(data);
  } catch (err) {
    if (seq !== sequence) return;
    $("stats").hidden = true;
    $("head").replaceChildren(); $("rows").replaceChildren();
    $("empty").hidden = false;
    $("live").textContent = err.message === "disabled" ? "抽奖已关闭" : "同步失败";
    $("live").className = "badge warn";
    $("empty").textContent = err.message === "disabled" ? "抽奖已关闭\n可在小汪插件配置中重新开启" : "暂时无法加载账本\n请在已登录的 AstrBot 桌面管理页刷新重试";
    $("count").textContent = $("heartbeat").textContent = $("page").textContent = "";
    $("prev").disabled = $("next").disabled = true;
  } finally { if (seq === sequence) loading = false; }
}
tabs.forEach(btn => btn.onclick = () => {
  filters.view = btn.dataset.view; filters.page = 1; load();
});
function apply() {
  filters.status = $("binding").value;
  filters.query = $("query").value.trim();
  filters.focus = ""; filters.page = 1;
  load();
}
$("filters").onsubmit = e => { e.preventDefault(); apply(); };
$("binding").onchange = apply;
$("clear").onclick = () => { $("filters").reset(); apply(); };
$("return").onclick = () => { filters.view = "accounts"; $("filters").reset(); apply(); };
$("prev").onclick = () => { filters.page--; load(); };
$("next").onclick = () => { filters.page++; load(); };
$("refresh").onclick = () => load();
const dialog = $("giftDialog");
let gift = null;
const unbindDialog = $("unbindDialog");
let unbind = null;
const callGift = body => adminPost("grant",body);
async function adminPost(operation,body) {
  let timer;
  try {
    const response = await Promise.race([
      bridge.apiPost("page/lottery/"+operation,body),
      new Promise((_,reject) => { timer = setTimeout(() => reject(Error("timeout")),8000); })
    ]);
    return response.data || response;
  } finally { clearTimeout(timer); }
}
function giftState(message,cls="muted") {
  $("giftState").textContent = message;
  $("giftState").className = cls;
}
function stopGift(message) {
  $("giftTitle").textContent = "请核对赠送信息";
  $("giftInfo").textContent = "";
  $("giftClose").textContent = "关闭";
  giftState(message,"warn");
}
function amount() {
  return $("ten").checked ? 10 : 1;
}
$("giftChoice").onchange = () => { $("giftConfirm").textContent = "确认赠送 " + amount() + " 抽"; };
async function openGift(item) {
  if (dialog.open || gift || unbind) return;
  // Discard a background refresh that was already in flight.
  sequence++;
  loading = false;
  const current = gift = {uid:item.bili_uid};
  $("giftTitle").textContent = "赠送抽奖";
  $("giftName").textContent = item.display_name || "已绑定群友";
  $("giftAccount").textContent = "B 站 UID " + current.uid;
  $("giftBalance").textContent = "";
  $("giftInfo").textContent = "";
  $("giftChoice").hidden = $("giftConfirm").hidden = true;
  $("giftClose").textContent = "取消";
  $("one").checked = true;
  $("giftChoice").onchange();
  giftState("正在核对绑定信息…");
  dialog.showModal();
  try {
    const preview = await callGift({action:"prepare",uid:current.uid});
    if (gift !== current) return;
    if (preview.refused) return stopGift(preview.refused);
    if (preview.bili_uid !== current.uid || !preview.request_id) throw Error("preview");
    if (preview.binding_revision !== item.binding_revision)
      return stopGift("绑定信息已变化，请关闭窗口，刷新列表后再核对。");
    current.request_id = preview.request_id;
    $("giftName").textContent = preview.display_name;
    $("giftAccount").textContent = "B 站 UID " + current.uid + (preview.username ? " · " + preview.username : "");
    $("giftBalance").textContent = "当前余额 " + half(preview.points_half) + " 汪汪币";
    $("giftInfo").textContent = "确认后立即抽奖，计入保底，不扣电池。小汪会在原绑定群发一条结果，中奖时附上祝福。";
    giftState("");
    $("giftChoice").hidden = $("giftConfirm").hidden = false;
  } catch {
    if (gift === current) stopGift("暂时无法核对绑定信息，本次未赠送。请刷新后重试。");
  }
}
function showReceipt(receipt) {
  $("giftTitle").textContent = "赠送已入账";
  $("giftBalance").textContent = "抽后余额 " + half(receipt.balance_half) + " 汪汪币";
  const reward = receipt.wins ? "中 " + receipt.wins + " 次，+" + half(receipt.added_half) + " 汪汪币" : "这次未中";
  $("giftInfo").textContent = "记录 #" + receipt.id + "　·　赠送 " + receipt.draws + " 抽，" + reward;
  const state = receipt.notice;
  const warning = ["uncertain","failed"].includes(state);
  giftState("群提醒 · " + (status[state] || "待核对") + (warning ? "，抽奖已入账，请勿重复赠送" : ""),
            state === "ack" ? "ok" : warning ? "warn" : "muted");
  $("giftClose").textContent = "完成";
}
async function confirmGift() {
  const current = gift;
  if (!current?.request_id || current.submitted || !dialog.open) return;
  current.submitted = true;
  current.busy = true;
  $("giftConfirm").hidden = $("giftChoice").hidden = true;
  $("giftClose").disabled = true;
  $("giftInfo").textContent = "正在结算 " + amount() + " 抽…";
  giftState("");
  const params = {uid:current.uid, request_id:current.request_id};
  let receipt;
  try {
    receipt = await callGift({...params,action:"confirm",count:amount()});
  } catch { /* Look up the same receipt. Never automatically send a second confirmation. */ }
  current.busy = false;
  $("giftClose").disabled = false;
  $("giftClose").textContent = "关闭";
  $("giftClose").focus();
  if (receipt?.refused) return stopGift(receipt.refused);
  if (!receipt?.id) {
    $("giftInfo").textContent = "正在核对赠送记录，请勿重复赠送…";
  }
  // A confirmed award is final even if QQ is busy or the browser loses connection.
  for (let attempt = 0; gift === current; attempt++) {
    if (receipt?.id && receipt.bili_uid === current.uid) {
      showReceipt(receipt);
      if (!["pending","sending"].includes(receipt.notice)) return;
    }
    if (attempt >= 8) {
      if (!receipt?.id) stopGift("暂时无法确认是否入账，请先查「赠送记录」，避免重复赠送。");
      else giftState("群提醒仍在处理，可稍后在「赠送记录」核对。抽奖已入账。");
      return;
    }
    await new Promise(resolve => setTimeout(resolve,attempt < 2 ? 500 : 1500));
    if (gift !== current) return;
    try {
      const result = await callGift({...params,action:"status"});
      if (result?.id) receipt = result;
    } catch {
      if (gift !== current) return;
      if (!receipt?.id) stopGift("暂时无法确认是否入账，请先查「赠送记录」，避免重复赠送。");
      else giftState("已入账，群提醒状态请稍后在「赠送记录」核对。");
      return;
    }
  }
}
$("giftConfirm").onclick = confirmGift;
$("giftClose").onclick = () => { if (!gift?.busy) dialog.close(); };
dialog.oncancel = e => { if (gift?.busy) e.preventDefault(); };
dialog.onclose = () => {
  const refresh = gift?.submitted;
  gift = null;
  if (refresh) load(true);
};
function unbindState(message,cls="muted") {
  $("unbindState").textContent = message;
  $("unbindState").className = cls;
}
function finishUnbind(title,message,cls="warn") {
  $("unbindTitle").textContent = title;
  $("unbindConfirm").hidden = true;
  $("unbindInfo").textContent = "";
  $("unbindClose").disabled = false;
  $("unbindClose").textContent = cls==="ok" ? "完成" : "关闭";
  unbindState(message,cls);
  $("unbindClose").focus();
}
function showBinding(info) {
  $("unbindName").textContent = info.display_name || "暂无群名片";
  $("unbindNick").textContent = info.username || "暂无昵称";
  $("unbindUid").textContent = info.bili_uid;
  $("unbindTime").textContent = time(info.bound_at);
}
async function openUnbind(item) {
  if (unbindDialog.open || unbind || gift || !item.bound_at) return;
  sequence++;
  loading = false;
  const current = unbind = {uid:item.bili_uid};
  $("unbindTitle").textContent = "确认取消绑定？";
  $("unbindClose").textContent = "保留绑定";
  $("unbindClose").disabled = false;
  $("unbindConfirm").hidden = true;
  $("unbindInfo").textContent = "";
  showBinding(item);
  unbindState("正在核对绑定信息…");
  unbindDialog.showModal();
  try {
    const preview = await adminPost("unbind",{action:"prepare",uid:current.uid});
    if (current !== unbind || !unbindDialog.open) return;
    if (preview.refused) return finishUnbind("请核对绑定信息",preview.refused);
    if (preview.bili_uid !== current.uid || !preview.request_id || preview.bound_at !== item.bound_at ||
        preview.binding_revision !== item.binding_revision)
      return finishUnbind("绑定信息已变化","请关闭窗口，刷新列表后再核对。");
    current.request_id = preview.request_id;
    showBinding(preview);
    $("unbindInfo").textContent = "解除后，双方都可以重新绑定。汪汪币、电池、抽奖保底、礼物和打卡记录都保留在这个 B 站 UID 下。";
    unbindState("尚未发出的旧群提醒会取消。");
    $("unbindConfirm").hidden = false;
  } catch {
    if (current === unbind) finishUnbind("未能核对绑定","本次未解绑，请刷新后重试。");
  }
}
async function confirmUnbind() {
  const current = unbind;
  if (!current?.request_id || current.submitted || !unbindDialog.open) return;
  current.submitted = current.busy = true;
  $("unbindConfirm").hidden = true;
  $("unbindClose").disabled = true;
  unbindState("正在解除绑定…");
  const body = {uid:current.uid,request_id:current.request_id};
  let receipt;
  try {
    receipt = await adminPost("unbind",{...body,action:"confirm"});
  } catch {
    // An interrupted response must never cause a second write.
    unbindState("正在核对本次操作结果…");
    try { receipt = await adminPost("unbind",{...body,action:"status"}); } catch {}
  }
  if (current !== unbind) return;
  current.busy = false;
  if (receipt?.refused) {
    finishUnbind("未解除绑定",receipt.refused);
  } else if (receipt?.released === true && receipt.bili_uid === current.uid) {
    finishUnbind("原绑定已解除","账本记录已保留。请让群友在群里向小汪绑定正确的 B 站 UID。","ok");
  } else {
    finishUnbind("请核对绑定状态","暂时无法确认结果，请刷新账号列表核对，避免重复操作。");
  }
  await load(true);
}
$("unbindConfirm").onclick = confirmUnbind;
$("unbindClose").onclick = () => { if (!unbind?.busy) unbindDialog.close(); };
unbindDialog.oncancel = e => { if (unbind?.busy) e.preventDefault(); };
unbindDialog.onclose = () => { unbind = null; };
setInterval(() => {
  if ($("auto").checked && !document.hidden && !dialog.open && !unbindDialog.open && !loading && !document.activeElement.closest("tbody")) load(true);
},15000);
load();
