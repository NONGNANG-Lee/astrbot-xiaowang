(function () {
  "use strict";


  function byId(id) { return document.getElementById(id); }

  var toastTimer = null;
  function toast(msg, isErr) {
    var el = byId("toast");
    el.textContent = String(msg || "");
    el.className = "toast show" + (isErr ? " err" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.className = "toast"; }, 3200);
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  // 面板跑在 AstrBot 仪表盘的 iframe 里，浏览器会屏蔽 window.prompt/confirm，
  // 所以用页内弹窗替代（否则确认框点了没反应）。
  function _modal(opts) {
    return new Promise(function (resolve) {
      var mask = byId("modalMask");
      var input = byId("modalInput");
      byId("modalTitle").textContent = opts.title || "";
      byId("modalMsg").textContent = opts.message || "";
      input.hidden = !opts.prompt;
      if (opts.prompt) { input.value = opts.value || ""; }
      mask.hidden = false;
      var previousFocus = document.activeElement;
      byId("modalOk").focus();
      function cancelOnEscape(e) {
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); done(opts.prompt ? null : false); }
      }
      mask.addEventListener("keydown", cancelOnEscape);
      if (opts.prompt) { input.focus(); input.select(); }
      function done(val) {
        mask.hidden = true;
        mask.removeEventListener("keydown", cancelOnEscape);
        if (previousFocus && previousFocus.focus) previousFocus.focus();
        byId("modalOk").onclick = null;
        byId("modalCancel").onclick = null;
        input.onkeydown = null;
        resolve(val);
      }
      byId("modalOk").onclick = function () { done(opts.prompt ? input.value : true); };
      byId("modalCancel").onclick = function () { done(opts.prompt ? null : false); };
      input.onkeydown = function (e) {
        if (e.key === "Enter") { e.preventDefault(); done(input.value); }
        else if (e.key === "Escape") { e.preventDefault(); done(null); }
      };
    });
  }
  function promptModal(title, message, value) {
    return _modal({ prompt: true, title: title, message: message, value: value || "" });
  }
  function confirmModal(message, title) {
    return _modal({ prompt: false, title: title || "确认", message: message });
  }

  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
    if (n >= 1024) return (n / 1024).toFixed(0) + " KB";
    return n + " B";
  }

  // 后端统一返回 {status, message, data}；status 不是 ok 就抛出 message。
  function unwrap(resp) {
    if (resp && typeof resp === "object" && "status" in resp) {
      if (String(resp.status).toLowerCase() !== "ok") {
        throw new Error(resp.message || "请求失败");
      }
      return resp.data || {};
    }
    return resp || {};
  }

  var _bridgeReady = null;
  function waitForBridge(timeoutMs) {
    if (_bridgeReady) return _bridgeReady;
    _bridgeReady = new Promise(function (resolve, reject) {
      var pollTimer;
      var expired = false;
      var timeout = setTimeout(function () {
        expired = true;
        clearTimeout(pollTimer);
        reject(new Error("面板桥接不可用，请在 AstrBot WebUI 里打开本页面"));
      }, timeoutMs || 8000);
      function finish(error, bridge) {
        if (expired) return;
        clearTimeout(timeout);
        if (error) reject(error);
        else resolve(bridge);
      }
      (function poll() {
        var bridge = window.AstrBotPluginPage;
        if (!bridge) { pollTimer = setTimeout(poll, 32); return; }
        Promise.resolve().then(function () {
          if (typeof bridge.ready === "function") return bridge.ready();
        }).then(function () { finish(null, bridge); }, function (err) { finish(err); });
      })();
    }).catch(function (err) {
      _bridgeReady = null;
      throw err;
    });
    return _bridgeReady;
  }

  function apiGet(path, params) {
    return window.PanelUI.request(waitForBridge().then(function (bridge) {
      return bridge.apiGet(path, params || {}).then(unwrap);
    }));
  }

  function apiPost(path, body) {
    return window.PanelUI.request(waitForBridge().then(function (bridge) {
      return bridge.apiPost(path, body || {}).then(unwrap);
    }));
  }

  function fail(err) { toast((err && err.message) || "操作失败", true); }

  function initTheme() { /* Theme is owned by shell.js. */ }


  var state = {
    meta: {},
    status: {},
    kind: "live",            // 当前 tab：live / dynamic
    subs: { live: { rows: [] }, dynamic: { rows: [] } },
    groups: [],              // 候选群：{value,label,group_id,group_name,source}
    rules: {creators:[], groups:[], labels:{}, disabled_dynamic:[], global:{}},
    creator: "", target: "", draft: null, dirty: false, saving: false, bulkDirty: false,
    editing: null,           // {uid, targets:{umo: at_all_bool}}，null = 新增
    modalPicked: {}          // 弹窗里勾选的群：umo -> true
  };

  function kindLabel(kind) {
    return kind === "dynamic" ? "动态订阅" : "开播订阅";
  }

  // ---------- 渲染：状态 ----------

  function renderStatus() {
    var st = state.status || {};
    var pill = byId("runPill");
    if (!st.session_ok) {
      pill.textContent = "HTTP 会话异常";
      pill.className = "pill off";
    } else if (st.monitor_running) {
      pill.textContent = "监控运行中";
      pill.className = "pill";
    } else {
      pill.textContent = "监控未启动";
      pill.className = "pill warn";
    }
    var live = st.check_interval + " 秒" + (st.backoff_live ? " → 退避 " + st.current_interval + " 秒" : "");
    var dyn = st.dynamic_check_interval + " 秒" + (st.backoff_dynamic ? " → 退避 " + st.dyn_current_interval + " 秒" : "");
    var guard = st.guard || {};
    var guardCount = !guard.enabled ? "已关闭" : !guard.running ? "未启动" :
      guard.total ? guard.connected + " / " + guard.total : "无订阅";
    byId("stats").innerHTML = [
      ['<div class="stat"><div class="n">', st.monitors || 0, ' / ', st.max_monitors || 0, '</div><div class="l">监控 UP 主</div></div>'],
      ['<div class="stat"><div class="n">', st.monitor_links || 0, '</div><div class="l">开播群订阅</div></div>'],
      ['<div class="stat"><div class="n">', esc(guardCount), '</div><div class="l">上舰监听 · 已连接</div></div>'],
      ['<div class="stat"><div class="n">', st.dyn_monitors || 0, '</div><div class="l">动态 UP 主</div></div>'],
      ['<div class="stat"><div class="n">', st.dyn_baseline || 0, '</div><div class="l">动态基线</div></div>'],
      ['<div class="stat"><div class="n">', esc(live), '</div><div class="l">开播检查间隔</div></div>'],
      ['<div class="stat"><div class="n">', esc(dyn), '</div><div class="l">动态检查间隔</div></div>'],
      ['<div class="stat"><div class="n">', st.cookie_set ? "已配置" : "匿名", '</div><div class="l">B站 Cookie</div></div>']
    ].map(function (p) { return p.join(""); }).join("");
  }

  // ---------- 渲染：订阅矩阵 ----------

  function currentRows() {
    var box = state.subs[state.kind] || {};
    return box.rows || [];
  }

  function renderSubs() {
    var tb = byId("subBody");
    byId("tabLive").className = "tab" + (state.kind === "live" ? " on" : "");
    byId("tabDynamic").className = "tab" + (state.kind === "dynamic" ? " on" : "");
    var box = state.subs[state.kind] || {};
    var invalid = box.invalid_lines || [];
    byId("subHint").innerHTML = "当前：" + esc(kindLabel(state.kind)) +
      "，共 <b>" + currentRows().length + "</b> 个 UP 主、<b>" + (box.group_links || 0) + "</b> 条群订阅。" +
      (invalid.length ? ' <span class="tag warn">' + invalid.length + " 行配置无法解析</span>" : "") +
      " 这里批量维护监测名单，具体接收类型和 @全体请到「UP 主提醒」设置。";

    var isDyn = (state.kind === "dynamic");
    byId("commentWatchSettings").hidden = !isDyn;
    var thWatch = byId("subThWatch");
    if (thWatch) thWatch.hidden = !isDyn;  // 盯置顶评论列只在「动态订阅」矩阵出现
    var cols = isDyn ? 5 : 4;

    if (!currentRows().length) {
      tb.innerHTML = '<tr><td colspan="' + cols + '" class="empty">还没有订阅，点右上角「新增 UP 主」</td></tr>';
      return;
    }
    tb.innerHTML = currentRows().map(function (row, idx) {
      var tags = (row.targets || []).map(function (t) {
        var plat = t.platform || String(t.umo).split(":")[0];
        var bad = t.reachable === false;
        var legacy = t.at_all && !t.official;
        return '<span class="tag' + (legacy ? " at" : "") + (bad ? " bad" : "") +
          '" title="' + esc(t.umo) + (bad ? "（该平台前缀不在已加载实例里，这条发不出去）" : "") + '">' +
          esc(t.label || t.umo) + (legacy ? " 按订阅 @全体" : "") +
          ' <span class="plat">' + esc(plat) + "</span>" + (bad ? " ⚠" : "") + "</span>";
      }).join("") || '<span class="hint">没有目标群（不会推送）</span>';
      var watchTd = isDyn
        ? '<td style="text-align:center"><input type="checkbox" data-act="watch-comment" data-idx="' +
            idx + '" title="发视频后盯它评论区，等 UP 自己的置顶评论出现再补推一条"' +
            (row.watch_comment ? " checked" : "") + "></td>"
        : "";
      return "<tr>" +
        '<td>' + (row.uname ? '<b>' + esc(row.uname) + '</b><br><span class="hint">' + esc(row.uid) + "</span>" : '<b>' + esc(row.uid) + "</b>") + "</td>" +
        '<td><div class="tag-list">' + tags + "</div></td>" +
        '<td>' + (row.group_count || 0) + "</td>" +
        watchTd +
        '<td class="acts">' +
          '<button class="link" data-act="creator" data-idx="' + idx + '">提醒</button>' +
          '<button class="link" data-act="edit-sub" data-idx="' + idx + '">编辑</button>' +
          '<button class="link danger" data-act="del-sub" data-idx="' + idx + '">删除</button>' +
        "</td></tr>";
    }).join("");
  }

  // ---------- 按 UP 主和发送账号编辑一条提醒 ----------
  var mainKinds = ["live", "end", "guard", "renew", "dyn", "comment"];
  function subKinds() { return Object.keys(state.rules.labels).filter(function (k) { return k.indexOf("dyn_") === 0; }); }
  function activeCreator() { return state.rules.creators.find(function (c) { return c.uid === state.creator; }); }
  function activeGroup() { return state.rules.groups.find(function (g) { return g.umo === state.target; }); }
  function activeTarget() {
    var c = activeCreator();
    return c && c.targets.find(function (t) { return t.umo === state.target; });
  }
  function getFlag(values, kind) {
    return Object.prototype.hasOwnProperty.call(values, kind) ? values[kind] : kind.indexOf("dyn_") === 0 && values.dyn;
  }
  function emptyFlags() {
    return Object.fromEntries(mainKinds.map(function (k) { return [k, false]; }));
  }
  function creatorTitle(c) {
    if (c.uname) return c.uname;
    var row = (state.subs.live.rows || []).concat(state.subs.dynamic.rows || []).find(function (r) { return r.uid === c.uid; });
    return (row && row.uname) || "UID " + c.uid;
  }
  function groupTitle(g) {
    var duplicate = state.rules.groups.some(function (o) { return o.umo !== g.umo && o.label === g.label; });
    return g.label + (duplicate ? " · " + g.platform : "");
  }
  function summaryText(values) {
    var types = mainKinds.filter(function (k) { return values[k]; });
    var children = subKinds().filter(function (k) { return k in values; });
    if (children.length && !values.dyn) types.push("dyn");
    if (!types.length) return "已暂停";
    if (types.length === 1 && !children.length) return "只收" + state.rules.labels[types[0]];
    return types.map(function (k) { return state.rules.labels[k]; }).join(" · ");
  }
  function renderCreatorList() {
    var q = byId("creatorSearch").value.trim().toLowerCase();
    var visible = state.rules.creators.filter(function (c) {
      return (c.uid + " " + creatorTitle(c)).toLowerCase().indexOf(q) >= 0;
    });
    byId("creatorList").innerHTML = visible.map(function (c) {
      var note = c.targets.length === 1 ? summaryText(c.targets[0].receive) :
        c.targets.length ? c.targets.length + " 个接收群" : "尚未保存";
      return '<button type="button" class="creator-pick" data-uid="' + esc(c.uid) + '" aria-pressed="' +
        (state.creator === c.uid) + '"><strong>' + esc(creatorTitle(c)) + '</strong><span>' + esc(note) + '</span></button>';
    }).join("") || '<p class="hint">' + (q ? '未找到匹配的 UP 主' : '暂无订阅') + '</p>';
  }
  function chooseCreator(uid, umo) {
    state.creator = uid;
    var c = activeCreator();
    state.target = umo || (c && c.targets.length ? c.targets[0].umo : "");
    var t = activeTarget();
    state.draft = {
      receive: t ? Object.assign({}, t.receive) : emptyFlags(),
      mention: t ? Object.assign({}, t.mention) : emptyFlags(),
      revision: t ? t.revision : ""
    };
    state.dirty = false;
    renderCreatorList();
    renderEditor();
  }
  function acceptRules(d) {
    if (!Array.isArray(d.creators) || !d.labels) throw new Error("请刷新页面以加载新版 UP 主提醒");
    state.rules = Object.assign({}, state.rules, d);
    var c = activeCreator() || d.creators[0];
    var keep = c && c.uid === state.creator && c.targets.some(function (t) { return t.umo === state.target; });
    chooseCreator(c ? c.uid : "", keep ? state.target : "");
    renderGates();
  }
  function renderGates() {
    var subscribed = new Set();
    state.rules.creators.forEach(function (c) { c.targets.forEach(function (t) { subscribed.add(t.umo); }); });
    byId("gateRows").innerHTML = state.rules.groups.filter(function (g) { return subscribed.has(g.umo); }).map(function (g) {
      var fields = {notify:"接收总开关", notify_end:"关播", notify_guard:"上舰及续舰", notify_dyn:"动态及置顶评论"};
      return '<div class="gate-entry"><strong>' + esc(groupTitle(g)) + '</strong><div class="delivery-options">' +
        Object.keys(fields).filter(function (k) { return k !== "notify_guard" || g.guard; }).map(function (k) {
          return '<label><input type="checkbox" data-gate="' + k + '" data-umo="' + esc(g.umo) +
            '"' + (g.gates[k] ? " checked" : "") + '>' + fields[k] + '</label>';
        }).join("") + '</div></div>';
    }).join("") || '<p class="hint">还没有订阅群</p>';
  }
  function choiceRow(g, kind, isChild) {
    var label = state.rules.labels[kind];
    var unsupported = !g.guard && (kind === "guard" || kind === "renew");
    var hint = unsupported ? "仅小汪支持" :
      state.rules.disabled_dynamic.indexOf(kind) >= 0 ? "全局已关闭" : "";
    function control(field) {
      var values = state.draft[field], isPing = field === "mention";
      var disabled = unsupported || (isPing && !getFlag(state.draft.receive, kind));
      var title = (isPing ? "@全体成员" : "接收") + " " + label;
      var text = '<label><input type="checkbox"' + (isPing ? ' role="switch"' : '') +
        ' data-field="' + field + '" data-kind="' + kind + '" aria-label="' + esc(title) +
        '" aria-describedby="atAllHelp"' + (disabled ? ' disabled' : '') +
        (getFlag(values, kind) ? ' checked' : '') + '></label>';
      if (isChild) {
        text += kind in values ? '<button class="link restore-flag" data-reset="' + field +
          '" data-kind="' + kind + '" aria-label="' + esc(title + "恢复跟随动态") + '">恢复跟随</button>' :
          '<small>跟随动态</small>';
      }
      return '<div class="rule-choice' + (disabled ? " inactive" : "") + '">' + text + '</div>';
    }
    return '<div class="rule-line"><div class="rule-label">' + esc(label) +
      (hint ? '<small>' + hint + '</small>' : '') + '</div>' + control("receive") + control("mention") + '</div>';
  }
  function renderEditor() {
    var el = byId("creatorEditor"), c = activeCreator(), g = activeGroup();
    if (!c) {
      el.innerHTML = '<div class="empty">点「新增 UP 主」，输入 UID 后选择接收群和提醒类型。</div>';
      return;
    }
    var current = new Set(c.targets.map(function (t) { return t.umo; }));
    function choices(existing) {
      var items = state.rules.groups.filter(function (item) {
        return current.has(item.umo) === existing && (existing || item.reachable);
      });
      if (!items.length) return "";
      return '<optgroup label="' + (existing ? "已订阅的群" : "添加到其他群") + '">' +
        items.map(function (item) {
          return '<option value="' + esc(item.umo) + '"' + (item.umo === state.target ? ' selected' : '') + '>' +
            esc(groupTitle(item)) + '</option>';
        }).join("") + '</optgroup>';
    }
    el.innerHTML = '<div class="creator-title"><strong>' + esc(creatorTitle(c)) + '</strong>' +
      (creatorTitle(c) === "UID " + c.uid ? "" : '<span>UID ' + esc(c.uid) + '</span>') + '</div>' +
      '<div class="creator-group"><label for="creatorTarget">接收群</label>' +
      '<select id="creatorTarget"><option value="" disabled' + (!g ? ' selected' : '') + '>选择一个接收群</option>' +
      choices(true) + choices(false) + '</select></div><div id="ruleForm" class="all-mentions"></div>';
    if (!g) {
      byId("ruleForm").innerHTML = '<p class="hint">' + (state.rules.groups.length ?
        "选择接收群后就可以设置提醒。" : "还没有识别到群聊，请先在群里给机器人发消息，再刷新面板。") + '</p>';
      return;
    }
    renderRuleForm();
  }
  function warnings(g) {
    var values = state.draft.receive;
    var flags = state.rules.global || {}, reasons = [];
    var guard = values.guard || values.renew;
    var dynamic = values.dyn || values.comment || subKinds().some(function (k) { return values[k]; });
    if (!g.reachable) reasons.push("当前发送账号未连接");
    if (flags.enable_notifications === false) reasons.push("全局通知已关闭");
    if (values.end && flags.enable_end_notifications === false) reasons.push("全局关播提醒已关闭");
    if (guard && flags.enable_guard_notifications === false) reasons.push("全局上舰监听已关闭");
    if (!g.gates.notify || (values.end && !g.gates.notify_end) || (guard && !g.gates.notify_guard) ||
        (dynamic && !g.gates.notify_dyn)) reasons.push("部分提醒受全群暂停限制，可在下方恢复");
    if (values.comment && state.rules.disabled_dynamic.includes("dyn_video")) reasons.push("置顶评论需要开启全局投稿视频监测");
    return reasons.length ? '<p class="rule-notice">' + esc(reasons.join("。")) + '</p>' : "";
  }
  function renderRuleForm(focus) {
    var c = activeCreator(), g = activeGroup(), el = byId("ruleForm");
    if (!c || !g || !el) return;
    var expanded = el.querySelector("details[open]") !== null;
    var overrides = subKinds().filter(function (k) { return k in state.draft.receive || k in state.draft.mention; }).length;
    var titles = '<div class="rule-line rule-head"><span>提醒类型</span><span>接收</span><span>@全体成员</span></div>';
    var summary = summaryText(state.draft.receive);
    var per = function (key, label) {
      return '<button type="button" data-preset="' + key + '" aria-pressed="' + (summary === label) + '">' + label + '</button>';
    };
    el.innerHTML = '<div class="rule-presets">' + per("dyn", "只收动态") + per("live", "只收开播") +
      (activeTarget() ? per("none", "暂停全部") : '') + '</div>' + warnings(g) +
      '<div class="rule-table">' + titles + mainKinds.map(function (k) { return choiceRow(g, k, false); }).join("") + '</div>' +
      '<details class="rule-more"' + (expanded ? " open" : "") + '><summary>细分动态类型<span>' +
        (overrides ? overrides + " 项单独设置" : "全部跟随动态") + '</span></summary>' +
      '<p class="hint">单独设置优先于「动态」开关。直播卡片和开播是两种提醒。全局关闭的类型不会推送。</p>' +
      '<div class="rule-table">' + titles + subKinds().map(function (k) { return choiceRow(g, k, true); }).join("") + '</div></details>' +
      '<div class="rule-footer"><span role="status" id="creatorStatus">' +
      (state.dirty ? '未保存' : activeTarget() ? '当前设置已保存' : '此群尚未订阅') +
      '</span><button type="button" id="creatorRevert"' + (state.dirty ? "" : " disabled") + '>撤销</button>' +
      '<button type="button" class="primary" id="creatorSave"' + (state.dirty ? "" : " disabled") + '>保存提醒</button></div>';
    if (focus) {
      var box = el.querySelector(focus);
      if (box) box.focus({preventScroll:true});
    }
  }

  // ---------- 渲染：诊断 ----------

  function renderDiag() {
    var st = state.status || {};
    var items = [];
    var invalid = st.invalid_lines || {};
    ["live", "dynamic"].forEach(function (kind) {
      (invalid[kind] || []).forEach(function (line) {
        items.push('<div class="list-item"><span class="nm">' + esc(kindLabel(kind)) +
          "：配置行无法解析 → " + esc(line) + "</span></div>");
      });
    });
    var quiet = st.quiet || {};
    if (quiet.raw) {
      items.push('<div class="list-item"><span class="nm">静音时段：' + esc(quiet.raw) +
        (quiet.valid ? (quiet.active ? "（💤 正在静音）" : "（当前非静音时段）")
                     : "（⚠️ 格式无效，应为 HH:MM-HH:MM）") + "</span></div>");
    }
    var sub = state.meta || {};  // loadSubscriptions 存进来的整包（含 platforms / duplicates）
    var platforms = sub.platforms || [];
    var dupCount = sub.duplicate_groups || 0;
    if (dupCount) {
      var detail = (sub.duplicates || []).map(function (d) {
        return esc(kindLabel(d.kind)) + " 群 " + esc(d.group_id) + "：" +
          esc((d.umos || []).join(" / "));
      }).join("<br>");
      items.push('<div class="list-item"><span class="nm">' +
        '<span class="tag warn">重复群 ' + dupCount + " 组</span> " +
        "同一个群号被写成了多种平台写法（右边只有一个能真正发出去）：<br>" + detail +
        "</span></div>");
    }
    if (sub.default_platform && platforms.length && platforms.indexOf(sub.default_platform) < 0) {
      items.push('<div class="list-item"><span class="nm">⚠️ 配置里的「默认平台」是 ' +
        esc(sub.default_platform) + "，但它不是已加载的平台实例（应是 " +
        esc(platforms.join(" / ")) + "）。裸群号会被补成这个前缀 → 发不出去；" +
        "建议在插件配置页清空「默认平台」让它自动探测。</span></div>");
    }
    var guard = st.guard || {};
    var guardRooms = guard.rooms || {};
    var liveRows = (state.subs.live || {}).rows || [];
    var roomTexts = Object.keys(guardRooms).map(function (uid) {
      var row = liveRows.find(function (r) {return String(r.uid) === uid;});
      return esc((row && row.uname) || ("UID " + uid)) + " · " + esc(guardRooms[uid]);
    });
    function recent(ts) { return ts ? new Date(ts * 1000).toLocaleString("zh-CN") : "暂无"; }
    var outcomes = {
      ack: "QQ 已返回消息编号", unconfirmed: "未获取到消息编号，未重发",
      waiting: "发送前小星尚未就绪", uncertain: "连接中断或超时，未重发",
      failed: "发送失败", filtered: "关键词已拦截", disabled: "提醒已关闭或已退订"
    };
    var reminders = (st.xing_reminders || []).slice().reverse().map(function (entry) {
      var row = liveRows.find(function (r) { return String(r.uid) === entry.uid; });
      return esc(recent(entry.time)) + " · " + esc((row && row.uname) || ("UID " + entry.uid)) +
        " · " + (entry.kind === "live" ? "开播" : "关播") + " · " + esc(outcomes[entry.result] || "未知");
    });
    items.push('<div class="list-item"><span class="nm reminder-log"><b>小星直播提醒</b><br>' +
      (reminders.length ? reminders.join("<br>") : "暂无开播或关播记录") +
      '<br><span class="hint">显示最近 6 条。消息编号表示 QQ 接口已受理。</span></span></div>');
    items.push('<div class="list-item"><span class="nm"><b>小汪上舰监听</b>　' +
      (!guard.enabled ? "已关闭" : !guard.running ? "未启动" : "已连接 " + guard.connected + " / " + guard.total + " 个直播间") +
      (roomTexts.length ? "<br>" + roomTexts.join("<br>") : "") +
      '<br><span class="hint">本次启动后最近收到上舰　' + recent(guard.last_event) +
      "　最近提交提醒　" + recent(guard.last_sent) + "　发送异常 " + (guard.failures || 0) +
      " 次</span></span></div>");
    var giftRooms = guard.gift_rooms || {};
    var giftInfo = Object.keys(giftRooms).map(function (uid) {
      var room = giftRooms[uid];
      return esc(room.uname || ("UID " + uid)) + " · " + esc(room.room_id || "等待房间号") + " · " + esc(room.status);
    });
    items.push('<div class="list-item"><span class="nm gift-monitor"><b>小汪礼物监听</b>　' +
      (!guard.gift_recording ? "已关闭" : !guard.gift_storage ? "存储异常" :
       "已连接 " + guard.gift_connected + " / " + guard.gift_monitored + " 个直播间") +
      (giftInfo.length ? "<br>" + giftInfo.join("<br>") : "") +
      '<br><span class="hint">本次启动后入账 ' + (guard.gift_saved || 0) + " 笔　去重 " + (guard.gift_duplicates || 0) +
      " 笔　连击汇总 " + (guard.gift_combos || 0) + " 条　待写入 " + (guard.gift_pending || 0) +
      " 条　未识别 " + (guard.gift_invalid || 0) + " 条　写入异常 " + (guard.gift_failures || 0) + " 条</span></span></div>");
    items.push('<div class="list-item"><span class="nm">默认平台：' +
      esc(st.default_platform || "—") +
      (st.platforms && st.platforms.length
        ? "（已加载：" + esc(st.platforms.join(", ")) + "）"
        : "（还没探测到平台）") + "</span></div>");
    items.push('<div class="list-item"><span class="nm">全局通知：开播 ' +
      (st.global_notify && st.global_notify.live ? "✅" : "❌") + " / 关播 " +
      (st.global_notify && st.global_notify.end ? "✅" : "❌") +
      "（全局开关在插件配置页改）</span></div>");
    items.push('<div class="list-item"><span class="nm">全群开关记录：' +
      (st.group_settings_count || 0) + " 个群 ｜ 数据目录：" +
      esc(st.data_dir || "—") + "</span></div>");
    byId("diag").innerHTML = items.join("");
  }

  // ---------- 数据加载 ----------

  var giftPage = 1, giftToken = 0, giftReady = false, giftApplied = null;
  var giftClock = new Intl.DateTimeFormat("zh-CN", {
    timeZone:"Asia/Shanghai", hour12:false, year:"numeric", month:"2-digit", day:"2-digit",
    hour:"2-digit", minute:"2-digit", second:"2-digit"
  });
  function giftMoney(coins) {
    return "¥" + (coins / 1000).toLocaleString("zh-CN", { minimumFractionDigits:2, maximumFractionDigits:3 });
  }
  function batteryAmount(centi) {
    return (centi / 100).toLocaleString("zh-CN", {maximumFractionDigits:2}) + " 电池";
  }
  function giftSelection() {
    var st = state.status || {}, guard = st.guard || {};
    var select = byId("giftAnchor"), old = select.value;
    var rooms = guard.gift_rooms || {}, uids = st.gift_uids || [];
    if (select.options.length !== uids.length || uids.some(function (uid,i) { return select.options[i].value !== uid; })) {
      select.replaceChildren();
      uids.forEach(function (uid) { select.add(new Option(uid, uid)); });
      if (uids.includes(old)) select.value = old;
    }
    uids.forEach(function (uid,idx) {
      var name = (rooms[uid] || {}).uname;
      select.options[idx].text = name ? name + " · " + uid : "UID " + uid;
    });
    var room = rooms[select.value] || {};
    var status = !select.value ? "未设主播" : !guard.gift_storage ? "存储异常" :
      !guard.gift_recording ? "已关闭" : !guard.running ? "未启动" : room.status || "等待连接";
    var pill = byId("giftPill");
    pill.textContent = status;
    pill.className = "pill" + (status === "已连接" ? "" : " warn");
    byId("giftConnection").textContent = select.value ?
      [(room.room_id ? "直播间 " + room.room_id : "主播 UID " + select.value),
       (room.heartbeat ? "最近心跳 " + giftClock.format(room.heartbeat * 1000) : "暂无心跳"),
       "本次启动已记录 " + (guard.gift_saved || 0) + " 笔"].join("　·　") :
      "请在桌面版插件配置中填写要记录的主播 UID";
    var ownerMode = room.identity === "owner", signed = room.identity != null;
    var signHint = {guest:"当前为访客模式", expired:"礼物登录已失效", wrong:"登录账号与主播不符", network:"主播验证暂时不可用"};
    var check = guard.gift_report_checked ? "　·　上次对账 " + giftClock.format(guard.gift_report_checked * 1000) : "";
    var syncError = !["checked","idle","guest",undefined].includes(guard.gift_report_status);
    byId("giftIdentity").textContent = !signed || !ownerMode ? "" : ownerMode ?
      ("主播身份已验证" + check + (syncError ? "　·　对账等待重试" : "")) :
      ((signHint[room.identity] || "等待核实主播") + "。若送礼 UID 被隐藏，请点桌面顶栏「礼物登录」");
    if (signed && !ownerMode && status === "已连接") {
      pill.className = "pill warn";
      pill.textContent = "已连接 · 身份待核实";
    }
    byId("giftSearch").disabled = !select.value;
    return select.value;
  }
  function giftEmpty(message) {
    byId("giftTotals").replaceChildren();
    byId("giftRows").innerHTML = '<tr><td colspan="6" class="empty">' + esc(message) + '</td></tr>';
    byId("giftPrev").disabled = byId("giftNext").disabled = true;
    byId("giftPage").textContent = byId("giftScope").textContent = "";
  }
  function renderGifts(data, page) {
    var s = data.summary || {}, rows = data.rows || [];
    var pages = Math.max(1, Math.ceil((s.records || 0) / 20));
    giftPage = page;
    byId("giftTotals").innerHTML = [
      ["送礼记录", (s.records || 0) + " 笔"], ["礼物数量", (s.quantity || 0) + " 件"],
      ["可识别用户", (s.users || 0) + " 人"],
      ["已确认电池 · " + giftMoney(s.total_battery_centi ?? s.total_coin ?? 0), batteryAmount(s.total_battery_centi ?? s.total_coin ?? 0)]
    ].map(function (pair) {
      return '<div><span class="hint">' + esc(pair[0]) + '</span><strong>' + esc(pair[1]) + '</strong></div>';
    }).join("");
    byId("giftScope").textContent = [
      "按筛选条件汇总", "另有估算 " + giftMoney(s.estimated_coin || 0),
      "免费礼物 " + (s.free ?? s.silver ?? 0) + " 笔", "金额未明 " + (s.unknown || 0) + " 笔",
      "缺少 UID " + (s.missing_uid || 0) + " 笔" + (s.missing_centi ? "（" + batteryAmount(s.missing_centi) + " 待确认）" : ""),
      "已核补 " + (s.recovered || 0) + " 笔"
    ].join("　·　");
    byId("giftRows").innerHTML = rows.length ? rows.map(function (r) {
      function cell(label, text, note) {
        return '<td data-label="' + label + '">' + esc(text) +
          (note ? "<small>" + esc(note) + "</small>" : "") + "</td>";
      }
      var price = r.unit_battery_centi != null ? batteryAmount(r.unit_battery_centi) : r.unit_price_coin == null ? "—" :
        r.coin_type === "gold" ? giftMoney(r.unit_price_coin) :
        r.coin_type === "silver" ? r.unit_price_coin + " 银瓜子" : "—";
      var amt = r.total_battery_centi != null ? batteryAmount(r.total_battery_centi) :
        r.battery_source === "invalid" ? "待核对" :
        r.amount_source === "silver" ? (r.total_coin == null ? "银瓜子" : r.total_coin + " 银瓜子") :
        r.amount_source === "unknown" ? "未确认" :
        (r.amount_source === "estimated" ? "估算 " : "") + giftMoney(r.total_coin);
      var source = {battery:"平台电池总额",typed:"平台电池总额",unit:"电池单价 × 数量",converted:"按平台实报总额折算",free:"免费礼物"}[r.battery_source];
      var note = r.total_battery_centi != null && r.total_battery_centi > 0 ?
        giftMoney(r.total_battery_centi) + " · " + (source || "") : source;
      if (r.blind_name) {
        price = r.unit_battery_centi > 0 ? batteryAmount(r.unit_battery_centi) : "待核对";
        note = (r.total_battery_centi == null ? "实付待核对" : "平台实付") + " · " +
          (r.unit_battery_centi > 0 ? "开出 " + batteryAmount(r.unit_battery_centi * r.count) : "开出价值待核对");
      }
      return "<tr>" + cell("送礼时间", giftClock.format(r.event_time * 1000), r.time_source === "received" ? "按接收时间" : "") +
        cell("送礼用户", r.username, r.user_uid ? "UID " + r.user_uid + (r.key_source === "owner_report" ? " · 主播明细补录" : "") : "UID 未提供 · 暂不抽奖") +
        cell("礼物", r.gift_name, r.blind_name ? "来自 " + r.blind_name : "") +
        cell("数量", "× " + r.count) + cell("标示单价", price) + cell("合计", amt, note) + "</tr>";
    }).join("") : '<tr><td class="empty" colspan="6">没有符合条件的礼物记录</td></tr>';
    byId("giftPage").textContent = "第 " + page + " / " + pages + " 页　·　每页 20 笔";
    byId("giftPrev").disabled = page <= 1;
    byId("giftNext").disabled = page >= pages;
  }
  function loadGifts(page, applied) {
    if (location.hash !== "#gifts" || !giftReady) return Promise.resolve();
    var request = ++giftToken, uid = giftSelection();
    if (!uid) { giftEmpty("还没有配置需要监听的主播"); return Promise.resolve(); }
    var filters = applied || {streamer_uid:uid, user_uid:byId("giftUser").value.trim(),
      start:byId("giftStart").value, end:byId("giftEnd").value};
    if (filters.user_uid && !/^[1-9][0-9]{0,18}$/.test(filters.user_uid)) {
      giftEmpty("请输入有效的送礼用户 UID"); return Promise.resolve();
    }
    if (filters.start && filters.end && filters.start > filters.end) {
      giftEmpty("开始日期应早于或等于结束日期"); return Promise.resolve();
    }
    if (!applied) giftEmpty("正在读取本地礼物记录…");
    return apiPost("page/gifts", Object.assign({}, filters, {page:page})).then(function (data) {
      if (request !== giftToken || location.hash !== "#gifts" || filters.streamer_uid !== byId("giftAnchor").value) return;
      giftApplied = filters;
      renderGifts(data, page);
    }).catch(function (err) {
      if (request === giftToken) { giftEmpty("读取失败，请重试"); fail(err); }
    });
  }
  function initGifts() {
    byId("giftFilter").addEventListener("submit", function (e) { e.preventDefault(); loadGifts(1); });
    byId("giftClear").addEventListener("click", function () {
      byId("giftStart").value = byId("giftEnd").value = byId("giftUser").value = "";
      loadGifts(1);
    });
    byId("giftAnchor").addEventListener("change", function () { giftSelection(); loadGifts(1); });
    byId("giftPrev").addEventListener("click", function () { loadGifts(giftPage - 1, giftApplied); });
    byId("giftNext").addEventListener("click", function () { loadGifts(giftPage + 1, giftApplied); });
    window.addEventListener("hashchange", function () {
      if (location.hash === "#gifts") { loadGifts(1); }
      else { giftToken++; giftEmpty(""); giftApplied = null; }
    });
  }

  function loadStatus(refreshGifts) {
    return apiGet("page/status").then(function (d) {
      var previous = state.status.guard || {};
      state.status = d || {};
      renderStatus();
      renderDiag();
      giftReady = true;
      var current = byId("giftAnchor").value;
      var selected = giftSelection();
      if (location.hash !== "#gifts") return;
      if (refreshGifts || current !== selected || !giftApplied) return loadGifts(1);
      if (giftPage === 1 && previous.gift_saved !== (state.status.guard || {}).gift_saved)
        return loadGifts(1, giftApplied);
    });
  }

  function loadSubscriptions() {
    return apiGet("page/subscriptions").then(function (d) {
      state.subs.live = d.live || { rows: [] };
      state.subs.dynamic = d.dynamic || { rows: [] };
      state.groups = d.groups || [];
      state.meta = d;
      renderSubs();
      if (state.rules.creators.length) {
        renderCreatorList();
        if (!state.dirty && !state.saving && activeCreator()) renderEditor();
      }
      renderDiag();
      var dup = d.duplicate_groups || 0;
      var dead = 0;
      ["live", "dynamic"].forEach(function (k) {
        (((d[k] || {}).rows) || []).forEach(function (row) {
          (row.targets || []).forEach(function (t) { if (t.reachable === false) dead++; });
        });
      });
      byId("diagHint").textContent = [
        dup ? "重复群 " + dup + " 组" : "",
        dead ? "发不出去的写法 " + dead + " 条" : ""
      ].filter(Boolean).join(" ｜ ");
      byId("btnDedupe").disabled = !dup && !dead;
    });
  }

  function loadNotify() {
    return apiGet("page/notify").then(function (d) {
      acceptRules(d);
    });
  }

  var outputFilterDirty = false;
  var outputFilterSaving = false;
  var outputFilterRevision = 0;

  function loadCommentWatchConfig() {
    var revision = outputFilterRevision;
    return apiGet("page/config").then(function (d) {
      byId("commentWatchHours").value = d.dyn_comment_watch_hours == null ? 2 : d.dyn_comment_watch_hours;
      byId("commentWatchHours").disabled = false;
      byId("btnSaveCommentWatch").disabled = false;
      if (!outputFilterDirty && revision === outputFilterRevision) {
        byId("outputBlockKeywords").value = (d.output_block_keywords || []).join("\n");
      }
      byId("outputBlockKeywords").disabled = outputFilterSaving;
      byId("btnSaveOutputFilter").disabled = outputFilterSaving;
    });
  }

  function saveOutputFilter() {
    if (outputFilterSaving) return;
    var input = byId("outputBlockKeywords");
    var keywords = Array.from(new Set(input.value.split(/\r?\n/).map(function (word) {
      return word.trim();
    }).filter(Boolean)));
    outputFilterSaving = true;
    outputFilterRevision++;
    input.disabled = true;
    byId("btnSaveOutputFilter").disabled = true;
    byId("outputFilterStatus").textContent = "保存中…";
    return apiPost("page/config/save", { output_block_keywords: keywords }).then(function (d) {
      input.value = d.output_block_keywords.join("\n");
      outputFilterDirty = false;
      byId("outputFilterStatus").textContent = d.output_block_keywords.length
        ? "已保存，" + d.output_block_keywords.length + " 个关键词立即生效"
        : "已保存，输出屏蔽已关闭";
      toast("屏蔽清单已保存");
    }).catch(function (err) {
      byId("outputFilterStatus").textContent = "保存失败，修改已保留，请重试";
      fail(err);
    }).finally(function () {
      outputFilterSaving = false;
      input.disabled = false;
      byId("btnSaveOutputFilter").disabled = false;
    });
  }

  function saveCommentWatchConfig() {
    var input = byId("commentWatchHours");
    var hours = Number(input.value);
    if (!input.value.trim() || !Number.isInteger(hours) || hours < 1 || hours > 72) {
      toast("请输入 1–72 小时的整数", true);
      return;
    }
    var btn = byId("btnSaveCommentWatch");
    btn.disabled = true;
    input.disabled = true;
    apiPost("page/config/save", { dyn_comment_watch_hours: hours }).then(function (d) {
      input.value = d.dyn_comment_watch_hours;
      toast("盯梢时长已保存，下轮检查生效");
    }).catch(fail).finally(function () { btn.disabled = false; input.disabled = false; });
  }

  function loadAll() {
    return Promise.all([loadStatus(true), loadSubscriptions(), loadNotify(), loadCommentWatchConfig()]);
  }

  // ---------- 订阅编辑 ----------

  function resolveLabel(umo) {
    for (var i = 0; i < state.groups.length; i++) {
      if (state.groups[i].value === umo) return state.groups[i].label;
    }
    return umo;
  }

  function openSubModal(idx) {
    var rows = currentRows();
    if (idx == null) {
      state.editing = { uid: "", targets: {}, idx: null };
      byId("subTitle").textContent = "新增 UP 主（" + kindLabel(state.kind) + "）";
    } else {
      var row = rows[idx];
      if (!row) return;
      var targets = {};
      (row.targets || []).forEach(function (t) { targets[t.umo] = !!t.at_all; });
      state.editing = { uid: row.uid, targets: targets, idx: idx };
      byId("subTitle").textContent =
        "编辑 UP 主 " + (row.uname ? row.uname + "（" + row.uid + "）" : row.uid) + "（" + kindLabel(state.kind) + "）";
    }
    byId("subUid").value = state.editing.uid;
    byId("subSearch").value = "";
    byId("subErr").textContent = "";
    byId("subMask").hidden = false;
    renderSubPicker();
    byId("subUid").focus();
  }

  function subCandidateGroups() {
    // 候选群 = 后端给的全部候选 + 正在编辑的那几个群（后端还没见过的也留着）
    var rows = {};
    state.groups.forEach(function (g) { rows[g.value] = g; });
    var targets = (state.editing && state.editing.targets) || {};
    Object.keys(targets).forEach(function (umo) {
      if (!rows[umo]) {
        var original = currentRows()[state.editing.idx];
        var target = original && original.targets.find(function (t) { return t.umo === umo; });
        rows[umo] = { value: umo, label: resolveLabel(umo), group_name: "", group_id: "",
          official: !!(target && target.official) };
      }
    });
    var list = Object.keys(rows).map(function (k) { return rows[k]; });
    list.sort(function (a, b) {
      var an = a.group_name || "";
      var bn = b.group_name || "";
      if (!an && bn) return 1;
      if (an && !bn) return -1;
      return String(a.group_id || a.label).localeCompare(String(b.group_id || b.label));
    });
    return list;
  }

  function renderSubPicker() {
    var box = byId("subGroups");
    if (!state.editing) return;
    var kw = (byId("subSearch").value || "").trim().toLowerCase();
    var rows = subCandidateGroups().filter(function (g) {
      if (!kw) return true;
      return (String(g.label) + " " + (g.group_name || "") + " " + (g.group_id || ""))
        .toLowerCase().indexOf(kw) >= 0;
    });
    if (!rows.length) {
      box.innerHTML = '<div class="empty">没有匹配的群：点「刷新群列表」，或先在群里说句话</div>';
      return;
    }
    box.innerHTML = rows.map(function (g) {
      var picked = Object.prototype.hasOwnProperty.call(state.editing.targets, g.value);
      var at = picked && state.editing.targets[g.value];
      var sub = [];
      if (g.group_id) sub.push("群号 " + g.group_id);
      if (g.variant_count > 1) sub.push(g.variant_count + " 种写法");
      sub.push(g.source === "referenced" ? "已被订阅" : "机器人所见");
      return '<div class="pick-item">' +
        '<input type="checkbox" data-sub-pick="' + esc(g.value) + '"' +
          (picked ? " checked" : "") + ">" +
        '<span class="nm">' + esc(g.group_name || g.label) + "</span>" +
        '<span class="sub">' + esc(sub.join(" · ")) + "</span>" +
        (g.official ? "" : '<span class="at-wrap" title="仅在 UP 主提醒中未单独设置时生效"><input type="checkbox" data-sub-at="' + esc(g.value) + '"' +
          (at ? " checked" : "") + (picked ? "" : " disabled") +
          "><label>订阅默认 @全体</label></span>") +
        "</div>";
    }).join("");
  }

  function toggleSubPick(umo, checked) {
    if (!state.editing) return;
    if (checked) {
      if (!Object.prototype.hasOwnProperty.call(state.editing.targets, umo)) {
        state.editing.targets[umo] = false;
      }
    } else {
      delete state.editing.targets[umo];
    }
    renderSubPicker();
  }

  function toggleSubAt(umo, checked) {
    if (state.editing && Object.prototype.hasOwnProperty.call(state.editing.targets, umo)) {
      state.editing.targets[umo] = checked;
    }
  }

  function applySubModal() {
    if (!state.editing) return;
    var uid = (byId("subUid").value || "").trim();
    if (!/^\d+$/.test(uid)) {
      byId("subErr").textContent = "UID 必须是纯数字";
      return;
    }
    var groups = new Map(subCandidateGroups().map(function (g) { return [g.value, g]; }));
    var targets = Object.keys(state.editing.targets).map(function (umo) {
      var g = groups.get(umo);
      return { umo: umo, at_all: !!state.editing.targets[umo], label: g.label, official: !!g.official };
    });
    var rows = currentRows().slice();
    var dup = -1;
    for (var i = 0; i < rows.length; i++) {
      if (String(rows[i].uid) === uid) { dup = i; }
    }
    if (dup >= 0 && dup !== state.editing.idx) {
      byId("subErr").textContent = "这个 UID 已经在列表里了";
      return;
    }
    var prev = (state.editing.idx != null) ? rows[state.editing.idx] : null;
    var row = { uid: uid, uname: (prev && prev.uname) || "",
                watch_comment: !!(prev && prev.watch_comment),
                targets: targets, group_count: targets.length };
    if (state.editing.idx == null) rows.push(row);
    else rows[state.editing.idx] = row;
    rows.sort(function (a, b) { return String(a.uid).localeCompare(String(b.uid)); });
    state.subs[state.kind] = Object.assign({}, state.subs[state.kind], {
      rows: rows,
      group_links: rows.reduce(function (n, r) { return n + (r.targets || []).length; }, 0)
    });
    state.bulkDirty = true;
    byId("subMask").hidden = true;
    renderSubs();
    toast("已修改，记得点「保存订阅」");
  }

  // ---------- 保存与开关 ----------

  function saveSubs() {
    if (!allowChange()) return;
    var btn = byId("btnSaveSubs");
    btn.disabled = true;
    var rows = currentRows().map(function (row) {
      return {
        uid: row.uid,
        watch_comment: !!row.watch_comment,
        targets: (row.targets || []).map(function (t) {
          return { umo: t.umo, at_all: !!t.at_all };
        })
      };
    });
    apiPost("page/subscriptions/save", { kind: state.kind, rows: rows }).then(function (d) {
      state.bulkDirty = false;
      toast(d && d.lines ? "已保存：" + (d.uids || 0) + " 个 UP 主 → " + state.kind : "已保存");
      return loadAll();
    }).catch(fail).then(function () { btn.disabled = false; });
  }

  function allowChange() {
    if (state.saving) { toast("正在保存提醒，请稍候"); return false; }
    if (state.dirty) { toast("请先保存或撤销当前 UP 主的修改", true); return false; }
    return true;
  }
  function updateDraft(field, kind, value) {
    if (state.saving || !activeGroup()) return;
    if (state.bulkDirty) { renderRuleForm(); toast("请先保存批量订阅的修改", true); return; }
    if (value == null) delete state.draft[field][kind];
    else state.draft[field][kind] = value;
    state.dirty = true;
    renderRuleForm('input[data-field="' + field + '"][data-kind="' + kind + '"]');
  }
  function applyPreset(key) {
    if (state.saving || !activeGroup()) return;
    if (state.bulkDirty) { toast("请先保存批量订阅的修改", true); return; }
    state.draft.receive = emptyFlags();
    if (key !== "none") state.draft.receive[key] = true;
    state.dirty = true;
    renderRuleForm('[data-preset="' + key + '"]');
  }
  function saveCreator() {
    if (state.saving || !state.dirty || !activeGroup() || !activeCreator()) return;
    if (state.bulkDirty) { toast("请先保存批量订阅的修改", true); return; }
    var payload = Object.assign({uid:state.creator, umo:state.target}, state.draft);
    state.saving = true;
    byId("notifyBody").inert = true;
    byId("creatorStatus").textContent = "保存中…";
    apiPost("page/notify/save", payload).then(function (data) {
      acceptRules(data);
      toast("已保存这位 UP 主在当前群的提醒");
      return Promise.all([loadStatus(),loadSubscriptions()]).catch(function () {
        toast("提醒已保存，订阅列表请稍后刷新", true);
      });
    }).catch(function (err) {
      if (byId("creatorStatus")) byId("creatorStatus").textContent = "保存失败，修改已保留";
      fail(err);
    }).finally(function () {
      state.saving = false;
      byId("notifyBody").inert = false;
    });
  }
  function saveGate(box) {
    var target = box.dataset.umo, kind = box.dataset.gate, enabled = box.checked;
    var group = state.rules.groups.find(function (g) { return g.umo === target; });
    if (!group) return;
    box.disabled = true;
    apiPost("page/notify/save", {umo:target,kind:kind,value:enabled}).then(function () {
      group.gates[kind] = enabled;
      if (target === state.target) renderRuleForm();
      toast("已更新全群接收设置");
    }).catch(function (err) {
      box.checked = !enabled;
      fail(err);
    }).finally(function () { box.disabled = false; });
  }
  function addCreator() {
    if (!allowChange()) return;
    promptModal("新增 UP 主", "输入 B 站数字 UID，选择目标群后保存提醒。").then(function (value) {
      if (value == null) return;
      var uid = value.trim();
      if (!/^[1-9][0-9]{0,19}$/.test(uid)) { toast("请输入有效的数字 UID", true); return; }
      if (!state.rules.creators.some(function (c) { return c.uid === uid; })) {
        state.rules.creators.unshift({uid:uid,uname:"",targets:[]});
      }
      byId("creatorSearch").value = "";
      chooseCreator(uid);
      byId("creatorTarget").focus();
    });
  }

  function dedupeSubs() {
    if (!allowChange() || state.bulkDirty) return;
    confirmModal("整理订阅里的重复与失效写法？会把前缀发不出去的写法改写到同类型实例上，" +
      "并合并同一个群的多种写法，立刻写回配置。", "整理写法").then(function (ok) {
      if (!ok) return;
      var btn = byId("btnDedupe");
      btn.disabled = true;
      apiPost("page/subscriptions/dedupe", {}).then(function (d) {
        toast(d.merged || d.rewritten ? d.message || "已整理" : "没有需要整理的写法");
        return loadAll();
      }).catch(fail).then(function () { btn.disabled = false; });
    });
  }

  function deleteRow(idx) {
    var row = currentRows()[idx];
    if (!row) return;
    confirmModal("从" + kindLabel(state.kind) + "里删掉 UP 主 " + row.uid + "？", "删除订阅").then(function (ok) {
      if (!ok) return;
      var rows = currentRows().slice();
      rows.splice(idx, 1);
      state.bulkDirty = true;
      state.subs[state.kind] = Object.assign({}, state.subs[state.kind], {
        rows: rows,
        group_links: rows.reduce(function (n, r) { return n + (r.targets || []).length; }, 0)
      });
      renderSubs();
      toast("已修改，记得点「保存订阅」");
    });
  }

  // ---------- 绑定 & 启动 ----------

  function bind() {
    byId("btnReload").addEventListener("click", function () {
      if (!allowChange()) return;
      if (state.bulkDirty) { toast("请先保存批量订阅的修改", true); return; }
      loadAll().then(function () { toast("已刷新"); }).catch(fail);
    });
    byId("tabLive").addEventListener("click", function () {
      if (state.bulkDirty) { toast("请先保存当前订阅表", true); return; }
      state.kind = "live";
      renderSubs();
    });
    byId("tabDynamic").addEventListener("click", function () {
      if (state.bulkDirty) { toast("请先保存当前订阅表", true); return; }
      state.kind = "dynamic";
      renderSubs();
    });
    byId("btnAddSub").addEventListener("click", function () { if (allowChange()) openSubModal(null); });
    byId("btnSaveCommentWatch").addEventListener("click", saveCommentWatchConfig);
    byId("btnSaveOutputFilter").addEventListener("click", saveOutputFilter);
    byId("outputBlockKeywords").addEventListener("input", function () {
      outputFilterDirty = true;
      outputFilterRevision++;
      byId("outputFilterStatus").textContent = "未保存，点击「保存屏蔽清单」后生效";
    });
    window.addEventListener("beforeunload", function (event) {
      if (!outputFilterDirty && !state.dirty && !state.bulkDirty) return;
      event.preventDefault();
      event.returnValue = "";
    });
    byId("btnSaveSubs").addEventListener("click", saveSubs);
    byId("btnDedupe").addEventListener("click", dedupeSubs);

    byId("subBody").addEventListener("click", function (e) {
      var el = e.target;
      if (!el || el.tagName !== "BUTTON") return;
      var act = el.getAttribute("data-act");
      var idx = parseInt(el.getAttribute("data-idx"), 10);
      if (!allowChange()) return;
      if (act === "creator") {
        if (state.bulkDirty) { toast("请先保存当前订阅表", true); return; }
        byId("creatorSearch").value = "";
        chooseCreator(currentRows()[idx].uid);
        location.hash = "notifications";
      }
      if (act === "edit-sub") openSubModal(idx);
      else if (act === "del-sub") deleteRow(idx);
    });

    byId("subBody").addEventListener("change", function (e) {
      var box = e.target;
      if (!box || box.type !== "checkbox") return;
      if (box.getAttribute("data-act") !== "watch-comment") return;
      if (!allowChange()) { box.checked = !box.checked; return; }
      var idx = parseInt(box.getAttribute("data-idx"), 10);
      var rows = currentRows();
      if (rows[idx]) {
        rows[idx].watch_comment = box.checked;
        state.bulkDirty = true;
        toast("已" + (box.checked ? "开启" : "关闭") + "盯置顶评论，记得点「保存订阅」");
      }
    });

    byId("subGroups").addEventListener("change", function (e) {
      var box = e.target;
      if (!box || box.type !== "checkbox") return;
      var umo = box.getAttribute("data-sub-pick");
      if (umo) { toggleSubPick(umo, box.checked); return; }
      var at = box.getAttribute("data-sub-at");
      if (at) { toggleSubAt(at, box.checked); }
    });
    byId("subSearch").addEventListener("input", renderSubPicker);
    byId("btnSubRefresh").addEventListener("click", function () {
      apiGet("page/groups", { refresh: "1" }).then(function (d) {
        state.groups = d.groups || [];
        renderSubPicker();
        toast("群列表已刷新（" + (d.refreshed || 0) + " 个群有更新）");
      }).catch(fail);
    });
    byId("btnSubOk").addEventListener("click", applySubModal);
    byId("subCancel").addEventListener("click", function () { byId("subMask").hidden = true; });

    byId("creatorAdd").addEventListener("click", addCreator);
    byId("creatorSearch").addEventListener("input", renderCreatorList);
    byId("creatorList").addEventListener("click", function (event) {
      var btn = event.target.closest("[data-uid]");
      if (btn && allowChange()) chooseCreator(btn.dataset.uid);
    });
    byId("gateRows").addEventListener("change", function (e) {
      if (e.target.dataset.gate) saveGate(e.target);
    });
    byId("creatorEditor").addEventListener("change", function (event) {
      var box = event.target;
      if (box.id === "creatorTarget") {
        if (allowChange()) chooseCreator(state.creator, box.value);
        else box.value = state.target;
      } else if (box.dataset.field) {
        updateDraft(box.dataset.field, box.dataset.kind, box.checked);
      }
    });
    byId("creatorEditor").addEventListener("click", function (e) {
      var btn = e.target.closest("button");
      if (!btn || state.saving) return;
      if (btn.dataset.preset) applyPreset(btn.dataset.preset);
      if (btn.dataset.reset) updateDraft(btn.dataset.reset, btn.dataset.kind, null);
      if (btn.id === "creatorSave") saveCreator();
      if (btn.id === "creatorRevert") chooseCreator(state.creator, state.target);
    });

    byId("subMask").addEventListener("click", function (e) {
      if (e.target === this) this.hidden = true;
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") byId("subMask").hidden = true;
    });
  }

  initTheme();
  initGifts();
  bind();
  // Keep heartbeat counts current without replacing form values or unsaved edits.
  window.setInterval(function () {
    if (!document.hidden && state.status && state.status.guard) loadStatus().catch(function () {});
  }, 30000);
  byId("subBody").innerHTML = '<tr><td colspan="4" class="empty">正在连接面板…</td></tr>';
  waitForBridge()
    .then(loadAll)
    .catch(function (err) {
      byId("subBody").innerHTML = '<tr><td colspan="4" class="empty">' +
        esc((err && err.message) || "加载失败") + "</td></tr>";
      fail(err);
    });
})();
