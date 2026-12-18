"""UP 主 × 机器人群会话的通知规则。订阅、接收和提及分开计算。"""
from __future__ import annotations

import copy
import hashlib
import json
import re

from . import mentions
from . import subscription as sub

KEY = "creator_notifications"
VERSION = 1
LIVE = ("live", "end", "guard", "renew")
DYNAMIC = ("dyn", "comment", *("dyn_" + k for k in mentions.DYNAMIC))
FAMILIES = {"subscriptions": LIVE, "dynamic_subscriptions": DYNAMIC}


def valid_target(umo):
    return isinstance(umo, str) and bool(re.fullmatch(
        r"[^:,\s=|@]+:GroupMessage:[^:,\s=|@]+", umo
    ))


def index(live, dynamic):
    """One entry for each real subscription. Do not coalesce equal group IDs."""
    result = {}
    for field, items in (("live", live), ("dyn", dynamic)):
        for uid, info in items.items():
            for group in info.get("groups", ()):
                umo = group.get("umo", "")
                if valid_target(umo):
                    pair = result.setdefault(str(uid), {}).setdefault(umo, {})
                    pair[field] = group.get("at_all") is True
    return result


def ready(store):
    return isinstance(store, dict) and store.get("version") == VERSION and isinstance(store.get("rules"), dict)


def rule_for(store, uid, umo):
    if ready(store):
        targets = store["rules"].get(str(uid), {})
        rule = targets.get(umo) if isinstance(targets, dict) else None
        if isinstance(rule, dict):
            return rule
    return {}


def upgrade(settings, live, dynamic):
    """Freeze old group mentions on the original subscribed creators only."""
    store = {"version": VERSION, "rules": {}}
    for uid, targets in index(live, dynamic).items():
        for umo, sources in targets.items():
            old = settings.get(umo, {})
            values = {}
            for family, names in (("live", LIVE), ("dyn", DYNAMIC)):
                if family not in sources:
                    continue
                for name in names:
                    key = mentions.PREFIX + name
                    if key in old:
                        values[name] = old[key] is True
                    elif mentions.LEGACY in old and not name.startswith("dyn_"):
                        values[name] = old[mentions.LEGACY] is True
            if values:
                store["rules"].setdefault(uid, {})[umo] = {"mention": values}
    return store


def resolve(values, kind, default=False):
    if kind not in mentions.LABELS or not isinstance(values, dict):
        return False
    if kind in values:
        return values[kind] is True
    if kind.startswith("dyn_") and "dyn" in values:
        return values["dyn"] is True
    return default is True


def receives(rule, kind, watch=False):
    """Called for a subscribed family. Explicit per-target settings take priority."""
    return resolve(rule.get("receive", {}), kind, watch if kind == "comment" else True)


def mentions_all(rule, kind, legacy=False):
    return resolve(rule.get("mention", {}), kind, mentions.resolve({}, kind, legacy))


def family_on(receive):
    live = any(receive.get(name) is True for name in LIVE)
    dynamic = any(receive.get(name) is True for name in DYNAMIC)
    return live, dynamic


def view(store, uid, umo, sources, *, supports_guard, official, watch):
    rule = rule_for(store, uid, umo)
    receive, mention = {}, {}
    for name in mentions.LABELS:
        family = "live" if name in LIVE else "dyn"
        child = name.startswith("dyn_")
        if not child or name in rule.get("receive", {}):
            receive[name] = family in sources and receives(rule, name, watch)
        legacy = not official and sources.get(family, False)
        if not child or name in rule.get("mention", {}) or (legacy and name in ("dyn_video", "dyn_live")
                and "dyn" not in rule.get("mention", {})):
            mention[name] = mentions_all(rule, name, legacy)
    if not supports_guard:
        for key in ("guard", "renew"):
            receive[key] = mention[key] = False
    signature = [uid, umo, sources, receive, mention, rule]
    rev = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()[:20]
    return {"umo": umo, "receive": receive, "mention": mention, "revision": rev}


def validate(payload, *, supports_guard):
    uid, umo = payload.get("uid"), payload.get("umo")
    if not isinstance(uid, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", uid):
        raise ValueError("请输入有效的 UP 主 UID")
    if not valid_target(umo):
        raise ValueError("请选择目标群")
    for field in ("receive", "mention"):
        options = payload.get(field)
        if not isinstance(options, dict) or not set(mentions.BASE).issubset(options):
            raise ValueError("需提交全部六类提醒，请刷新面板")
        if any(k not in mentions.LABELS or not isinstance(v, bool) for k, v in options.items()):
            raise ValueError("提醒类型或开关值无效")
        if not supports_guard and (options["guard"] or options["renew"]):
            raise ValueError("此机器人不支持上舰和续舰监听")
    return uid, umo


def rewrite_lines(lines, uid, entry, default_platform):
    """Edit just one UID and preserve all other lines, including comments."""
    remaining = []
    replacement = sub.serialize_subscriptions({uid: entry}) if entry else []
    for line in lines:
        parsed = sub.parse_line(str(line), default_platform)
        if parsed and parsed[0] == uid:
            remaining.extend(replacement)
            replacement = []
        else:
            remaining.append(line)
    return remaining + replacement


def edits(config, store, live, dynamic, payload, default_platform, limit):
    """Return a single config update, preserving other UPs, targets and legacy flags."""
    uid, umo = payload["uid"], payload["umo"]
    receive, mention = payload["receive"], payload["mention"]
    wants = family_on(receive)
    updates = {}
    for (field, _), entries, wanted in zip(FAMILIES.items(), (live, dynamic), wants):
        had = uid in sub.subscriptions_for_group(entries, umo)
        if not any(wants):  # Existing row paused. Keep the subscription discoverable.
            wanted = had
        if wanted == had:
            continue
        if wanted and uid not in entries and len(entries) >= limit:
            raise ValueError(f"该类订阅最多支持 {limit} 位 UP 主")
        edit = {uid: copy.deepcopy(entries[uid])} if uid in entries else {}
        if wanted:
            sub.add_subscription(edit, uid, umo)
        else:
            sub.remove_subscription(edit, uid, umo)
        updates[field] = rewrite_lines(config.get(field) or [], uid, edit.get(uid), default_platform)
    next_store = copy.deepcopy(store)
    next_store["rules"].setdefault(uid, {})[umo] = {
        "receive": dict(receive), "mention": dict(mention)
    }
    updates[KEY] = next_store
    return updates


def reconcile(store, before, after, field):
    """Discard stale family overrides when a command removes or re-adds a target."""
    if not ready(store):
        return store
    names = FAMILIES[field]
    def pairs(data):
        return {(uid, g["umo"]) for uid, row in data.items() for g in row["groups"]}

    old = pairs(before)
    current = pairs(after)
    if old == current:
        return store
    result = copy.deepcopy(store)
    for uid, umo in old ^ current:
        targets = result["rules"].get(uid, {})
        rule = targets.get(umo, {})
        for key in ("receive", "mention"):
            if key in rule:
                rule[key] = {k: v for k, v in rule[key].items() if k not in names}
                if not rule[key]:
                    rule.pop(key)
        if not rule:
            targets.pop(umo, None)
        if not targets:
            result["rules"].pop(uid, None)
    return result
