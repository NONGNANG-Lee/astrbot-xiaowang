# -*- coding: utf-8 -*-
"""B 站开播监测插件的 Web 面板后端接口（AstrBot Plugin Pages）。

路由挂在 ``/astrbot_plugin_bililive/page/*`` 下，前端 ``pages/bililive-panel/`` 通过
``window.AstrBotPluginPage`` 的 apiGet / apiPost 调用（bridge 会自动补插件名前缀）。

    GET  /page/meta                 常量与运行参数（间隔、上限、静音时段）
    GET  /page/config               输出屏蔽清单与评论盯梢时长
    POST /page/config/save          保存指定配置项，未提交的项保持不变
    GET  /page/status               运行状态（会话/任务/限流退避/Cookie/无效配置行）
    GET  /page/subscriptions        开播 + 动态订阅（UP 主 × 群 矩阵）+ 候选群
    POST /page/subscriptions/save   保存某一类订阅（写回 config，走插件的保存与剪枝）
    GET  /page/notify               按 UP 主列出各群的接收与提及设置
    POST /page/notify/save          保存一位 UP 主在指定群的设置，或修改全群暂停开关
    GET  /page/groups               会话列表（带群名），refresh=1 现问平台

订阅在配置里是 ``UID=平台id:群号[@all],...`` 这样的文本行，面板里改成「一行一个 UP、
每行勾选要推的群」的矩阵，保存时用 ``subscription.subs_from_rows`` 还原成内部结构，
再交给插件既有的 ``_save_subs`` / ``_save_dyn_subs``（它们负责序列化、落盘和 groups.json
剪枝），保证与聊天命令改的是同一份数据。

AstrBot 4.26+ 提供 astrbot.api.web，更早的版本只有裸 quart，这里统一包一层兼容。
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

try:  # AstrBot >= 4.26
    from astrbot.api.web import error_response, json_response, request

    _HAS_WEB_API = True
except (ImportError, AttributeError):  # 老版本回落到 quart
    _HAS_WEB_API = False
    try:
        from quart import jsonify as _quart_jsonify
        from quart import request  # type: ignore[assignment]
    except ImportError:  # 本地单测环境两个都没有
        request = None  # type: ignore[assignment]
        _quart_jsonify = None  # type: ignore[assignment]

    def json_response(  # type: ignore[misc]
        data: Any = None,
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> Any:
        if _quart_jsonify is None:
            return {"status_code": status_code, "data": data}
        resp = _quart_jsonify(data)
        resp.status_code = status_code
        for key, value in (headers or {}).items():
            resp.headers[key] = value
        return resp

    def error_response(  # type: ignore[misc]
        message: str = "",
        *,
        status_code: int = 400,
        data: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        return json_response(
            {"status": "error", "message": message, "data": data if data is not None else {}},
            status_code=status_code,
            headers=headers,
        )


from . import creators, mentions
from . import subscription as sub
from .groups import GroupNameResolver, session_label
from .output_filter import normalize_keywords

PLUGIN_NAME = "astrbot_plugin_bililive"

# 订阅类别：与 config 的两个列表一一对应
KIND_LIVE = "live"
KIND_DYNAMIC = "dynamic"
KIND_CONFIG_KEY = {KIND_LIVE: "subscriptions", KIND_DYNAMIC: "dynamic_subscriptions"}

# 按群通知开关的种类（groups.json 里的键）
DELIVERY_KINDS = ("notify", "notify_end", "notify_dyn", "notify_guard")
NOTIFY_KINDS = (*DELIVERY_KINDS, *mentions.KEYS)
NOTIFY_LABELS = {"notify": "开播", "notify_end": "关播", "notify_dyn": "动态", "notify_guard": "上舰",
                 **{key: label + " @全体成员" for key, label in mentions.KEYS.items()}}

# 标记：面板没传就沿用旧值
UNSET = object()


def _log_warn(message: str) -> None:
    try:
        from astrbot.api import logger

        logger.warning(f"[bililive] {message}")
    except Exception:
        pass


def _fmt_time(ts: float) -> str:
    if not ts or ts <= 0:
        return "从未"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except (OverflowError, OSError, ValueError):
        return "未知"


class BiliLivePageController:
    """把开播监测插件的能力包成 HTTP 接口。"""

    def __init__(self, context: Any, plugin: Any = None) -> None:
        self.context = context
        self.plugin = plugin

    # ------------------------------------------------------------------
    # 注册
    # ------------------------------------------------------------------

    def register_routes(self) -> None:
        routes: list[tuple[str, Callable[..., Any], list[str], str]] = [
            ("/page/config", self.get_config, ["GET"], "B站订阅助手：盯梢与输出屏蔽配置"),
            ("/page/config/save", self.save_config, ["POST"], "B站订阅助手：保存盯梢与输出屏蔽配置"),
            ("/page/meta", self.get_meta, ["GET"], "B站订阅助手：常量与运行参数"),
            ("/page/status", self.get_status, ["GET"], "B站订阅助手：运行状态"),
            ("/page/gifts", self.get_gifts, ["POST"], "小汪直播礼物记录（本地管理面板）"),
            ("/page/subscriptions", self.get_subscriptions, ["GET"], "B站订阅助手：订阅矩阵"),
            ("/page/subscriptions/save", self.save_subscriptions, ["POST"], "B站订阅助手：保存订阅"),
            ("/page/subscriptions/dedupe", self.dedupe_subscriptions, ["POST"], "B站订阅助手：合并重复群"),
            ("/page/notify", self.get_notify, ["GET"], "B站订阅助手：按 UP 主设置提醒"),
            ("/page/notify/save", self.save_notify, ["POST"], "B站订阅助手：保存通知开关"),
            ("/page/groups", self.get_groups, ["GET"], "B站订阅助手：会话列表（带群名）"),
        ]
        for path, handler, methods, desc in routes:
            try:
                self.context.register_web_api(
                    f"/{PLUGIN_NAME}{path}", handler, methods, desc
                )
            except Exception as exc:  # 老版本 AstrBot / 单测：注册不上也不该炸插件
                _log_warn(f"注册接口 {path} 失败: {exc}")

    # ------------------------------------------------------------------
    # 请求 / 响应小工具
    # ------------------------------------------------------------------

    @staticmethod
    def _ok(data: Any = None, message: str = "") -> Any:
        payload: dict[str, Any] = {
            "status": "ok",
            "data": data if data is not None else {},
        }
        if message:
            payload["message"] = message
        return json_response(payload)

    @staticmethod
    def _err(message: str, status_code: int = 400) -> Any:
        return error_response(message, status_code=status_code)

    @staticmethod
    def _query_get(key: str, default: str = "") -> str:
        if request is None:
            return default
        for holder in ("query", "args"):
            bag = getattr(request, holder, None)
            if bag is None:
                continue
            try:
                value = bag.get(key, default)
            except Exception:
                continue
            if value is not None:
                return str(value)
        return default

    @staticmethod
    async def _read_json() -> dict[str, Any]:
        if request is None:
            return {}
        for method_name in ("json", "get_json"):
            method = getattr(request, method_name, None)
            if not callable(method):
                continue
            try:
                data = method()
                if hasattr(data, "__await__"):
                    data = await data
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
        return {}

    async def _payload(self) -> dict[str, Any]:
        payload = await self._read_json()
        return payload if isinstance(payload, dict) else {}

    # ------------------------------------------------------------------
    # 插件侧读值
    # ------------------------------------------------------------------

    def _cfg(self, key: str, default: Any = None) -> Any:
        config = getattr(self.plugin, "config", None)
        try:
            value = config.get(key, default)  # type: ignore[union-attr]
        except Exception:
            return default
        return default if value is None else value

    def _resolver(self) -> GroupNameResolver | None:
        resolver = getattr(self.plugin, "groups", None)
        return resolver if isinstance(resolver, GroupNameResolver) else None

    def _label(self, umo: str) -> str:
        resolver = self._resolver()
        return session_label(umo) if resolver is None else resolver.label(umo)

    def _resolver_entries(self) -> dict[str, dict[str, Any]]:
        resolver = self._resolver()
        return resolver.entries() if resolver is not None else {}

    def _load(self, kind: str) -> dict[str, Any]:
        """读某一类订阅（插件每次现读配置，保证与 WebUI/命令改动同步）。"""
        loader = "_load_subs" if kind == KIND_LIVE else "_load_dyn_subs"
        func = getattr(self.plugin, loader, None)
        if not callable(func):
            return {}
        try:
            data = func()
        except Exception as exc:
            _log_warn(f"读取 {kind} 订阅失败: {exc}")
            return {}
        return data if isinstance(data, dict) else {}

    def _invalid_lines(self, kind: str) -> list[str]:
        getter = "_invalid_sub_lines" if kind == KIND_LIVE else "_invalid_dyn_sub_lines"
        func = getattr(self.plugin, getter, None)
        if not callable(func):
            return []
        try:
            return [str(x) for x in (func() or [])]
        except Exception:
            return []

    # ------------------------------------------------------------------
    # 接口：订阅矩阵
    # ------------------------------------------------------------------

    def _group_options(self) -> list[dict[str, Any]]:
        """候选群：按**群号**归并（同一群的不同平台写法合成一项，避免勾出重复）。"""
        rows: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        variants: dict[str, list[str]] = {}
        for kind in (KIND_LIVE, KIND_DYNAMIC):
            for row in sub.subs_to_rows(self._load(kind)):
                for target in row["targets"]:
                    umo = target["umo"]
                    gid = sub.group_id_of(umo) or umo
                    if gid not in variants:
                        variants[gid] = []
                        order.append(gid)
                    if umo not in variants[gid]:
                        variants[gid].append(umo)
        entries = self._resolver_entries()

        def add(umo: str, source: str) -> None:
            if not umo:
                return
            gid = sub.group_id_of(umo) or umo
            if gid not in variants:
                variants[gid] = []
                order.append(gid)
            if umo not in variants[gid]:
                variants[gid].append(umo)
            if source == "referenced" or gid not in rows:
                entry = entries.get(umo) or {}
                rows[gid] = {
                    "group_id": gid,
                    "group_name": str(entry.get("group_name") or ""),
                    "source": source,
                }

        for gid in list(order):
            for umo in variants[gid]:
                add(umo, "referenced")
        for umo in entries:
            add(umo, "platform")

        known = self._platform_ids()
        out: list[dict[str, Any]] = []
        for gid in order:
            info = rows.get(gid) or {"group_id": gid, "group_name": "", "source": "platform"}
            umos = variants.get(gid) or []
            chosen = sub.pick_umo(umos, known) if umos else ""
            if not chosen:
                continue
            preferred = self._label(chosen)
            out.append(
                {
                    # value 是「首选写法」：勾选后写进配置的就是它
                    "value": chosen,
                    "official": self._official_target(chosen),
                    "label": preferred,
                    "group_id": gid,
                    "group_name": info["group_name"],
                    "source": info["source"],
                    "variants": umos,
                    "variant_count": len(umos),
                }
            )
        out.sort(
            key=lambda item: (
                item["source"] != "referenced",
                not bool(item["group_name"]),
                item["group_id"] or item["label"],
            )
        )
        return out

    async def _ensure_row_names(self) -> None:
        """把订阅里出现的 UP uid 收齐，交给插件补齐缺失的昵称（带超时，拉不到就先空着）。"""
        filler = getattr(self.plugin, "fill_up_names", None)
        if not callable(filler):
            return
        uids: list[str] = []
        seen: set[str] = set()
        for kind in (KIND_LIVE, KIND_DYNAMIC):
            for row in sub.subs_to_rows(self._load(kind)):
                uid = str(row.get("uid") or "").strip()
                if uid and uid not in seen:
                    seen.add(uid)
                    uids.append(uid)
        if uids:
            try:
                await filler(uids)
            except Exception as exc:  # 补名字失败不该拖垮面板
                _log_warn(f"补齐 UP 名字失败: {exc}")

    async def get_subscriptions(self) -> Any:
        known = self._platform_ids()
        data: dict[str, Any] = {}
        duplicates: list[dict[str, Any]] = []
        # 先把所有涉及的 UP uid 收齐，缺名字的并发补拉一次（面板显示"名字（UID）"）
        await self._ensure_row_names()
        up_names = dict(getattr(self.plugin, "up_names", {}) or {})
        watch_uids = {str(u) for u in (getattr(self.plugin, "comment_watch_uids", set()) or set())}
        for kind in (KIND_LIVE, KIND_DYNAMIC):
            subs = self._load(kind)
            rows = sub.subs_to_rows(subs)
            for row in rows:
                row["uname"] = up_names.get(str(row.get("uid")), "")
                if kind == KIND_DYNAMIC:
                    # 「盯置顶评论」只对动态订阅有意义（开播订阅不涉及视频评论区）
                    row["watch_comment"] = str(row.get("uid")) in watch_uids
                for target in row["targets"]:
                    target.update(self._target(target["umo"], target.get("at_all", False)))
            data[kind] = {
                "rows": rows,
                "uids": len(rows),
                "group_links": sum(row["group_count"] for row in rows),
                "invalid_lines": self._invalid_lines(kind),
                "config_key": KIND_CONFIG_KEY[kind],
            }
            for item in sub.duplicate_targets(rows):
                duplicates.append({"kind": kind, **item})
        data["groups"] = self._group_options()
        data["max_monitors"] = self._int_attr("max_monitors", 50)
        data["default_platform"] = str(getattr(self.plugin, "default_platform", "") or "")
        data["platforms"] = known
        data["kinds"] = [KIND_LIVE, KIND_DYNAMIC]
        data["duplicates"] = duplicates
        data["duplicate_groups"] = len({(d.get("kind"), d.get("group_id")) for d in duplicates})
        return self._ok(data)

    async def save_subscriptions(self) -> Any:
        """保存一类订阅：面板行 → 内部结构 → 插件既有的序列化落盘 + 剪枝。"""
        if self.plugin is None:
            return self._err("插件未就绪", status_code=503)
        payload = await self._payload()
        kind = str(payload.get("kind", KIND_LIVE) or KIND_LIVE).strip().lower()
        if kind not in KIND_CONFIG_KEY:
            return self._err("kind 只能是 live 或 dynamic")
        rows = payload.get("rows")
        if not isinstance(rows, (list, tuple)):
            return self._err("rows 需要是数组")

        max_monitors = self._int_attr("max_monitors", 50)
        subs, dropped = sub.subs_from_rows(list(rows))
        if len(subs) > max_monitors:
            return self._err(f"订阅的 UP 主最多 {max_monitors} 个（当前 {len(subs)} 个）")

        saver_name = "_save_subs" if kind == KIND_LIVE else "_save_dyn_subs"
        saver = getattr(self.plugin, saver_name, None)
        if not callable(saver):
            return self._err("当前版本不支持从面板保存订阅，请更新插件", status_code=501)
        try:
            await saver(subs)
        except Exception as exc:
            _log_warn(f"保存 {kind} 订阅失败: {exc}")
            return self._err(f"保存失败：{exc}", status_code=500)

        # 动态订阅顺带保存「盯置顶评论」白名单：只认还留在订阅里的 UP 的勾选状态，
        # 但保留不在本次矩阵里的 UID（可能是在别处/命令里加的），避免误删。
        if kind == KIND_DYNAMIC:
            watch_saver = getattr(self.plugin, "_save_comment_watch_uids", None)
            if callable(watch_saver):
                try:
                    row_uids = {str((r or {}).get("uid") or "").strip() for r in rows}
                    checked = {
                        str((r or {}).get("uid") or "").strip()
                        for r in rows if (r or {}).get("watch_comment")
                    }
                    old = {str(u) for u in (getattr(self.plugin, "comment_watch_uids", set()) or set())}
                    new_watch = (old - row_uids) | checked  # 矩阵内按勾选，矩阵外原样保留
                    if new_watch != old:  # 没变化就别写配置（避免每次保存都落一次盘）
                        await watch_saver(new_watch)
                except Exception as exc:
                    _log_warn(f"保存盯置顶评论白名单失败: {exc}")

        saved = self._load(kind)
        links = sum(len(v.get("groups", [])) for v in saved.values())
        message = f"已保存 {len(saved)} 个 UP 主、{links} 条群订阅"
        if dropped:
            message += f"；{len(dropped)} 行 UID 非法已跳过（{', '.join(dropped[:3])}）"
        return self._ok(
            {
                "kind": kind,
                "uids": len(saved),
                "group_links": links,
                "dropped": dropped,
                "lines": list(self._cfg(KIND_CONFIG_KEY[kind], []) or []),
            },
            message,
        )

    async def dedupe_subscriptions(self) -> Any:
        """整理订阅里的「重复写法」和「发不出去的写法」。

        两步（都是显式操作，只有面板上点按钮才跑，保存订阅时不会偷偷改数据）：

        1. **改写失效前缀**：前缀不是已加载平台实例的（例如配置里填了适配器类型名
           ``aiocqhttp``，实际实例 id 是 ``napcat``），改写到同类型的实例 id 上；
        2. **合并重复群**：同一个群号有多个写法时只留一个（优先能发出去的那个）。

        ``reachable``/``type_to_instance`` 都依赖已加载平台，探不到平台时这一步直接跳过。
        """
        if self.plugin is None:
            return self._err("插件未就绪", status_code=503)
        payload = await self._payload()
        wanted = str(payload.get("kind", "") or "").strip().lower()
        kinds = [wanted] if wanted in KIND_CONFIG_KEY else [KIND_LIVE, KIND_DYNAMIC]
        known = self._platform_ids()
        type_map = self._platform_type_map()

        details: list[dict[str, Any]] = []
        rewritten: list[dict[str, Any]] = []
        for kind in kinds:
            rows = sub.subs_to_rows(self._load(kind))
            fixed_rows, rewrites = sub.rewrite_prefixes(rows, known, type_map)
            new_rows, merged = sub.dedupe_rows(fixed_rows, known)
            if not merged and not rewrites:
                continue
            saver = getattr(
                self.plugin, "_save_subs" if kind == KIND_LIVE else "_save_dyn_subs", None
            )
            if not callable(saver):
                return self._err("当前版本不支持从面板保存订阅，请更新插件", status_code=501)
            subs2, _dropped = sub.subs_from_rows(new_rows)
            try:
                await saver(subs2)
            except Exception as exc:
                _log_warn(f"整理订阅后保存失败: {exc}")
                return self._err(f"保存失败：{exc}", status_code=500)
            for item in rewrites:
                rewritten.append(
                    {
                        "kind": kind,
                        "uid": item["uid"],
                        "group_id": item["group_id"],
                        "from": item["from"],
                        "to": item["to"],
                        "label": self._label(item["to"]),
                    }
                )
            for item in merged:
                details.append(
                    {
                        "kind": kind,
                        "uid": item["uid"],
                        "group_id": item["group_id"],
                        "kept": item["kept"],
                        "kept_label": self._label(item["kept"]),
                        "dropped": item["dropped"],
                        "dropped_labels": [self._label(u) for u in item["dropped"]],
                    }
                )

        if not details and not rewritten:
            message = "没有需要整理的写法"
        else:
            parts = []
            if rewritten:
                parts.append(f"修正了 {len(rewritten)} 条发不出去的写法")
            if details:
                parts.append(f"合并了 {len(details)} 组重复群")
            message = "，".join(parts)
        return self._ok(
            {
                "merged": len(details),
                "rewritten": len(rewritten),
                "details": details,
                "rewrites": rewritten,
                "platforms": known,
                "platform_types": type_map,
            },
            message,
        )

    def _platform_type_map(self) -> dict[str, str]:
        """适配器类型名 → 实例 id（同名只取第一个），用于把失效前缀改写回实例 id。"""
        instances = getattr(self.plugin, "_platform_instances", None)
        pairs = []
        if callable(instances):
            try:
                pairs = list(instances() or [])
            except Exception:
                pairs = []
        mapping: dict[str, str] = {}
        for pid, ptype in pairs:
            pid, ptype = str(pid).strip(), str(ptype).strip()
            if pid and ptype and ptype not in mapping:
                mapping[ptype] = pid
        return mapping

    # ------------------------------------------------------------------
    # 接口：按群通知开关
    # ------------------------------------------------------------------

    def _int_attr(self, name: str, default: int) -> int:
        try:
            return int(getattr(self.plugin, name, default))
        except (TypeError, ValueError):
            return default

    def _official_target(self, umo: str) -> bool:
        official = getattr(self.plugin, "_target_is_official", None)
        route = getattr(self.plugin, "_route_umo", None)
        return bool(callable(official) and official(route(umo) if callable(route) else umo))

    def _notify_rows(self) -> list[dict[str, Any]]:
        """按群号合并展示，提及全体按具体账号与通知类型独立保存。"""
        settings = getattr(self.plugin, "group_settings", None) or {}
        variants: dict[str, list[str]] = {}
        subscribed: dict[str, set[str]] = {}
        order: list[str] = []

        def add(umo: str) -> None:
            umo = str(umo or "").strip()
            if not umo:
                return
            gid = sub.group_id_of(umo) or umo
            if gid not in variants:
                variants[gid] = []
                order.append(gid)
            if umo not in variants[gid]:
                variants[gid].append(umo)

        for kind in (KIND_LIVE, KIND_DYNAMIC):
            for row in sub.subs_to_rows(self._load(kind)):
                for target in row["targets"]:
                    target_umo = target["umo"]
                    add(target_umo)
                    if re.fullmatch(r"[^:]+:GroupMessage:[^:]+", target_umo):
                        legacy_sources = subscribed.setdefault(target_umo, set())
                        if target.get("at_all"):
                            legacy_sources.add(kind)
        for umo in settings:
            add(str(umo))

        read = getattr(self.plugin, "_group_notify_enabled", None)
        guard = getattr(self.plugin, "guard", None)
        live_targets = {
            g["umo"] for info in self._load(KIND_LIVE).values()
            for g in info.get("groups", []) if guard and guard.supports(g["umo"])
        }
        known = self._platform_ids()
        rows: list[dict[str, Any]] = []
        for gid in order:
            umos = variants.get(gid) or []
            chosen = sub.pick_umo(umos, known) or (umos[0] if umos else gid)
            item: dict[str, Any] = {
                # umo 是「首选写法」，umos 是这个群的全部写法（保存时一起改）
                "umo": chosen,
                "umos": umos,
                "group_id": gid,
                "variant_count": len(umos),
                "label": self._label(chosen),
                "guard_target": next((t for t in umos if t in live_targets), ""),
            }
            mixed = False

            def state_of(umo: str, kind: str) -> bool:
                try:
                    return bool(read(umo, kind)) if callable(read) else True
                except Exception:
                    return True

            # Group IDs alone are not enough to identify a sending account.
            item["at_all_targets"] = []
            for target in umos:
                if target not in subscribed:
                    continue
                legacy = subscribed[target]
                if legacy and self._official_target(target):
                    legacy = set()
                item["at_all_targets"].append(
                    mentions.target_view(target, settings.get(target, {}), legacy)
                )
            for kind in DELIVERY_KINDS:
                states = [state_of(umo, kind) for umo in umos]
                # 显示「实际会发生什么」：以首选（能路由的）写法的设置为准
                item[kind] = state_of(chosen, kind)
                if kind == "notify_guard":
                    item[kind] = bool(item["guard_target"]) and state_of(item["guard_target"], kind)
                    continue
                if len(set(states)) > 1:
                    mixed = True
            item["mixed"] = mixed
            rows.append(item)
        rows.sort(key=lambda r: r["label"])
        return rows

    def _creator_groups(self, subscriptions):
        # The same group on two accounts must remain two selectable destinations.
        choices = dict.fromkeys(umo for targets in subscriptions.values() for umo in targets)
        choices.update(self._resolver_entries())
        guard = getattr(self.plugin, "guard", None)
        settings = getattr(self.plugin, "group_settings", None) or {}
        groups = []
        known = self._platform_ids()
        for umo in choices:
            if not creators.valid_target(umo):
                continue
            platform = umo.partition(":")[0]
            group = settings.get(umo, {})
            groups.append({
                "umo": umo, "label": self._label(umo), "platform": platform,
                "guard": bool(guard and guard.supports(umo)),
                "reachable": not known or platform in known,
                "gates": {k: bool(group.get(k, True)) for k in DELIVERY_KINDS},
            })
        return groups

    def _creator_data(self):
        live, dyn = self._load(KIND_LIVE), self._load(KIND_DYNAMIC)
        subscriptions = creators.index(live, dyn)
        groups = self._creator_groups(subscriptions)
        by_umo = {g["umo"]: g for g in groups}
        store = self._cfg(creators.KEY, {})
        if not store:
            store = creators.upgrade(getattr(self.plugin, "group_settings", {}), live, dyn)
        watch = getattr(self.plugin, "comment_watch_uids", set())
        names = getattr(self.plugin, "up_names", {}) or {}
        rows = []
        for uid, targets in subscriptions.items():
            rows.append({
                "uid": uid, "uname": names.get(uid, ""),
                "targets": [
                    creators.view(store, uid, umo, sources,
                                  supports_guard=by_umo[umo]["guard"],
                                  official=self._official_target(umo), watch=uid in watch)
                    for umo, sources in targets.items()
                ],
            })
        toggles = getattr(self.plugin, "dynamic_notify_toggles", {}) or {}
        return {
            "creators": rows, "groups": groups, "labels": mentions.LABELS,
            "disabled_dynamic": ["dyn_" + k for k, v in toggles.items() if not v],
        }

    async def _save_creator(self, payload):
        plugin = self.plugin
        umo = payload.get("umo")
        guard = getattr(plugin, "guard", None)
        supports = bool(isinstance(umo, str) and guard and guard.supports(umo))
        try:
            uid, umo = creators.validate(payload, supports_guard=supports)
        except ValueError as exc:
            return self._err(str(exc))
        if not hasattr(plugin, "_subscription_lock"):
            return self._err("当前版本无法保存 UP 主提醒，请重载插件", 503)
        async with plugin._subscription_lock:
            live, dynamic = plugin._load_subs(), plugin._load_dyn_subs()
            subscribed = creators.index(live, dynamic)
            sources = subscribed.get(uid, {}).get(umo)
            store = self._cfg(creators.KEY, {})
            if not store:
                store = creators.upgrade(plugin.group_settings, live, dynamic)
            if not creators.ready(store):
                return self._err("当前提醒规则格式不兼容，未修改订阅", 409)
            if sources is None:
                if not any(g["umo"] == umo and g["reachable"] for g in self._creator_groups(subscribed)):
                    return self._err("请选择当前机器人已识别的目标群")
                if not any(creators.family_on(payload["receive"])):
                    return self._err("新增订阅至少要接收一种提醒")
                revision = ""
            else:
                current = creators.view(store, uid, umo, sources,
                                        supports_guard=supports, official=self._official_target(umo),
                                        watch=uid in plugin.comment_watch_uids)
                revision = current["revision"]
            if payload.get("revision") != revision:
                return self._err("该 UP 主在此群的订阅已变更，请刷新后再试", 409)
            try:
                updates = creators.edits(plugin.config, store, live, dynamic, payload,
                                         plugin.default_platform, plugin.max_monitors)
            except ValueError as exc:
                return self._err(str(exc))
            try:
                await plugin._commit_subscriptions(updates)
            except Exception as exc:
                _log_warn(f"UP 主设置保存失败，已撤销本次改动 ({type(exc).__name__})")
                return self._err("保存失败，原订阅已保留，请重试", 500)
            if "dynamic_subscriptions" in updates:
                plugin._reset_dynamic_baselines(dynamic, plugin._load_dyn_subs())
            if "subscriptions" in updates:
                plugin._reset_live_baselines(live, plugin._load_subs())
            elif any(
                (current["receive"][k] if sources else False) != payload["receive"][k]
                for k in ("guard", "renew")
            ):
                plugin.guard.changed.set()
            return self._ok(self._creator_data(), "已保存该 UP 主在此群的提醒")

    async def get_notify(self) -> Any:
        return self._ok(
            {
                **self._creator_data(),
                "rows": [] if creators.ready(self._cfg(creators.KEY)) else self._notify_rows(),
                "kinds": [{"value": k, "label": NOTIFY_LABELS[k]} for k in NOTIFY_KINDS],
                "global": {
                    "enable_notifications": bool(
                        getattr(self.plugin, "enable_notifications", True)
                    ),
                    "enable_end_notifications": bool(
                        getattr(self.plugin, "enable_end_notifications", True)
                    ),
                    "enable_guard_notifications": bool(
                        getattr(self.plugin, "enable_guard_notifications", False)
                    ),
                },
            }
        )

    async def save_notify(self) -> Any:
        if self.plugin is None:
            return self._err("插件未就绪", status_code=503)
        payload = await self._payload()
        if any(k in payload for k in ("uid", "receive", "mention", "revision")):
            return await self._save_creator(payload)
        umo = str(payload.get("umo", "") or "").strip()
        kind = str(payload.get("kind", "") or "").strip()
        if not umo:
            return self._err("缺少 umo")
        if kind == mentions.LEGACY or (kind in mentions.KEYS and creators.ready(self._cfg(creators.KEY))):
            return self._err("已升级为按 UP 主控制提醒，请刷新面板")
        if kind not in NOTIFY_KINDS:
            return self._err(f"kind 只能是 {'/'.join(NOTIFY_KINDS)}")
        value = payload.get("value")
        reset = kind in mentions.KEYS and payload.get("inherit") is True and "value" not in payload
        if "inherit" in payload and not reset:
            return self._err("恢复默认时不应同时提交开关值")
        if not isinstance(value, bool) and not reset:
            return self._err("value 需要是布尔值")
        setter = getattr(self.plugin, "_set_group_notify", None)
        if not callable(setter):
            return self._err("当前版本不支持从面板改通知开关", status_code=501)

        # 新面板的群级暂停只控制明确选中的机器人，不把另一个同群账号一起关掉。
        if creators.ready(self._cfg(creators.KEY)):
            index = creators.index(self._load(KIND_LIVE), self._load(KIND_DYNAMIC))
            if not any(umo in targets for targets in index.values()):
                return self._err("只能设置当前订阅的群聊")
            if kind == "notify_guard" and not self.plugin.guard.supports(umo):
                return self._err("此账号不支持上舰监听")
            try:
                setter(umo, kind, value)
            except Exception:
                return self._err("保存群设置失败，已还原", 500)
            return self._ok({"umo": umo, "umos": [umo], "kind": kind, "value": value}, "群设置已保存")

        # 兼容尚未初始化的旧接口。
        gid = sub.group_id_of(umo) or umo
        targets = [umo]
        rows = self._notify_rows()
        for row in rows:
            if row.get("group_id") == gid:
                targets = list(row.get("umos") or [umo])
                break
        if kind == "notify_guard":
            if not any(row.get("guard_target") == umo for row in rows):
                return self._err("此群没有小汪的开播订阅")
            targets = [umo]
        if kind in mentions.KEYS:
            if not any(t["umo"] == umo for row in rows for t in row["at_all_targets"]):
                return self._err("只能设置当前订阅的群聊")
            targets = [umo]
        errors = []
        for target in targets:
            try:
                setter(target, kind, value)
            except Exception as exc:  # 单个失败不影响其它写法
                errors.append(f"{target}: {exc}")
        if len(errors) == len(targets):
            _log_warn(f"保存通知开关失败: {errors}")
            return self._err(f"保存失败：{errors[0]}", status_code=500)
        # Return the resolved children too, so a default change updates the open
        # panel without reloading the page or guessing which overrides were saved.
        updated = None
        if kind in mentions.KEYS:
            updated = next(
                (t for row in self._notify_rows() for t in row["at_all_targets"] if t["umo"] == umo),
                None,
            )
        return self._ok(
            {
                "umo": umo,
                "umos": targets,
                "kind": kind,
                "value": value,
                "mention_target": updated,
                "label": self._label(umo),
            },
            f"{self._label(umo)} 的{NOTIFY_LABELS[kind]}通知已{'恢复默认设置' if reset else '开启' if value else '关闭'}"
            + (f"（已同步 {len(targets)} 种写法）" if len(targets) > 1 else ""),
        )

    # ------------------------------------------------------------------
    # 接口：状态与常量
    # ------------------------------------------------------------------

    def _task_alive(self, name: str) -> bool:
        task = getattr(self.plugin, name, None)
        if task is None:
            return False
        done = getattr(task, "done", None)
        try:
            return not bool(done()) if callable(done) else True
        except Exception:
            return True

    def _quiet_state(self) -> dict[str, Any]:
        raw = str(self._cfg("quiet_hours", "") or "").strip()
        state: dict[str, Any] = {"raw": raw, "valid": False, "active": False}
        if not raw:
            return state
        parser = getattr(self.plugin, "_parse_quiet_hours", None)
        parsed = None
        if callable(parser):
            try:
                parsed = parser()
            except Exception:
                parsed = None
        state["valid"] = parsed is not None
        if state["valid"]:
            checker = getattr(self.plugin, "_in_quiet_hours", None)
            if callable(checker):
                try:
                    state["active"] = bool(checker())
                except Exception:
                    state["active"] = False
        return state

    def _platform_ids(self) -> list[str]:
        """已加载平台的**实例 id**（send_message 按它匹配，所以只有这些前缀能真正发出去）。"""
        getter = getattr(self.plugin, "_platform_ids", None)
        if callable(getter):
            try:
                return [str(x) for x in (getter() or []) if str(x).strip()]
            except Exception:
                return []
        return []

    def _target(self, umo: str, at_all: bool = False) -> dict[str, Any]:
        """一个推送目标：带上平台前缀和「这个前缀能不能路由」的判断。"""
        platform = str(umo).split(":")[0]
        known = self._platform_ids()
        return {
            "umo": umo,
            "label": self._label(umo),
            "platform": platform,
            "at_all": bool(at_all),
            "official": self._official_target(umo),
            # 已知平台为空（老版本探测不到）时不报错，避免面板满屏 ⚠
            "reachable": (platform in known) if known else True,
        }

    async def get_gifts(self) -> Any:
        """Explicit dashboard queries only. No supporter data in the status poll or URL."""
        if not _HAS_WEB_API or request is None or not getattr(request, "username", None):
            return self._err("请登录桌面管理面板", 403)
        if self.plugin is None or self.plugin.gift_records is None:
            return self._err("礼物记录暂时无法读取", 503)
        payload = await self._payload()
        uid = str(payload.get("streamer_uid", "")).strip()
        user = str(payload.get("user_uid", "")).strip()
        page = payload.get("page", 1)
        if uid not in self.plugin.gift_record_uids:
            return self._err("请先选择已配置的主播")
        if user and not re.fullmatch(r"[1-9][0-9]{0,18}", user):
            return self._err("送礼 UID 必须是正整数")
        if type(page) is not int or not 1 <= page <= 10000000:
            return self._err("页码无效")
        def date_value(field, plus=0):
            value = payload.get(field, "")
            if value == "":
                return None
            if not isinstance(value, str) or not re.fullmatch(r"20\d\d-\d\d-\d\d", value):
                raise ValueError
            start = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone(timedelta(hours=8)))
            return int((start + timedelta(days=plus)).timestamp())
        try:
            since, until = date_value("start"), date_value("end", 1)
            if since and until and since >= until:
                raise ValueError
        except ValueError:
            return self._err("请检查开始和结束日期")
        try:
            report = await asyncio.to_thread(
                self.plugin.gift_records.report, streamer_uid=uid, user_uid=user or None,
                since=since, until=until, limit=20, offset=(page-1)*20,
            )
        except Exception as exc:
            _log_warn("读取礼物记录失败 " + type(exc).__name__)
            return self._err("本地礼物记录读取失败", 503)
        for row in report["rows"]:
            for field in ("combo_key", "event_key", "id", "key_source"):
                row.pop(field, None)
        return json_response({"status": "ok", "data": report},
                             headers={"Cache-Control": "no-store"})

    async def get_status(self) -> Any:
        if self.plugin is None:
            return self._err("插件未就绪", status_code=503)
        plugin = self.plugin
        session = getattr(plugin, "session", None)
        session_ok = bool(session is not None and not getattr(session, "closed", True))
        live_subs = self._load(KIND_LIVE)
        dyn_subs = self._load(KIND_DYNAMIC)
        live_links = sum(len(v.get("groups", [])) for v in live_subs.values())
        dyn_links = sum(len(v.get("groups", [])) for v in dyn_subs.values())
        check_interval = self._int_attr("check_interval", 60)
        current_interval = self._int_attr("current_interval", check_interval)
        dyn_interval = self._int_attr("dynamic_check_interval", 45)
        dyn_current = self._int_attr("dyn_current_interval", dyn_interval)
        return self._ok(
            {
                "session_ok": session_ok,
                "monitor_running": self._task_alive("monitor_task"),
                "dyn_monitor_running": self._task_alive("dyn_monitor_task"),
                "guard": plugin.guard.status() if getattr(plugin, "guard", None) else {},
                "gift_uids": sorted(getattr(plugin, "gift_record_uids", ())),
                "check_interval": check_interval,
                "current_interval": current_interval,
                "dynamic_check_interval": dyn_interval,
                "dyn_current_interval": dyn_current,
                "backoff_live": current_interval != check_interval,
                "backoff_dynamic": dyn_current != dyn_interval,
                "monitors": len(live_subs),
                "monitor_links": live_links,
                "dyn_monitors": len(dyn_subs),
                "dyn_links": dyn_links,
                "dyn_baseline": len(getattr(plugin, "dyn_last_ids", {}) or {}),
                "live_status_cache": len(getattr(plugin, "live_status_cache", {}) or {}),
                "xing_reminders": list(getattr(getattr(plugin, "live_delivery", None), "history", ())[-6:]),
                "max_monitors": self._int_attr("max_monitors", 50),
                "default_platform": str(getattr(plugin, "default_platform", "") or ""),
                "platforms": self._platform_ids(),
                "cookie_set": bool(str(self._cfg("bilibili_cookie", "") or "").strip()),
                "quiet": self._quiet_state(),
                "global_notify": {
                    "live": bool(getattr(plugin, "enable_notifications", True)),
                    "end": bool(getattr(plugin, "enable_end_notifications", True)),
                },
                "invalid_lines": {
                    KIND_LIVE: self._invalid_lines(KIND_LIVE),
                    KIND_DYNAMIC: self._invalid_lines(KIND_DYNAMIC),
                },
                "data_dir": str(getattr(plugin, "data_dir", "") or ""),
                "group_settings_count": len(getattr(plugin, "group_settings", {}) or {}),
            }
        )

    async def get_groups(self) -> Any:
        """会话列表（带群名）。refresh=1 时先去平台要一遍群列表。"""
        refresh = self._query_get("refresh", "0").strip().lower() in {"1", "true", "yes"}
        refreshed = 0
        if refresh and self.plugin is not None:
            refresher = getattr(self.plugin, "refresh_group_names", None)
            if callable(refresher):
                try:
                    refreshed = int(await refresher(force=True) or 0)
                except Exception as exc:
                    _log_warn(f"刷新群列表失败: {exc}")
        groups = self._group_options()
        named = len([g for g in groups if g["group_name"]])
        return self._ok(
            {
                "groups": groups,
                "total": len(groups),
                "named": named,
                "refreshed": refreshed,
            }
        )

    async def get_config(self) -> Any:
        try:
            hours = int(self._cfg("dyn_comment_watch_hours", 2))
        except (TypeError, ValueError):
            hours = 2
        return self._ok({
            "dyn_comment_watch_hours": max(1, min(72, hours)),
            "output_block_keywords": normalize_keywords(self._cfg("output_block_keywords", ["无限"])),
        })

    async def save_config(self) -> Any:
        payload = await self._payload()
        updates = {}
        if "dyn_comment_watch_hours" in payload:
            hours = payload["dyn_comment_watch_hours"]
            if type(hours) is not int or not 1 <= hours <= 72:
                return self._err("盯梢时长必须是 1–72 小时的整数")
            updates["dyn_comment_watch_hours"] = hours
        if "output_block_keywords" in payload:
            keywords = payload["output_block_keywords"]
            if not isinstance(keywords, list) or not all(isinstance(word, str) for word in keywords):
                return self._err("输出屏蔽关键词必须是文本列表，每项一个关键词")
            updates["output_block_keywords"] = normalize_keywords(keywords)
        if not updates:
            return self._err("没有可保存的设置")
        config = getattr(self.plugin, "config", None)
        if config is None:
            return self._err("插件尚未就绪", 503)
        previous = {key: config.get(key, UNSET) for key in updates}
        try:
            for key, value in updates.items():
                config[key] = value
            saver = getattr(config, "save_config_async", None) or getattr(config, "save_config", None)
            if not callable(saver):
                raise RuntimeError("配置对象不支持保存")
            result = saver()
            if hasattr(result, "__await__"):
                await result
        except Exception as exc:
            for key, value in previous.items():
                if value is UNSET:
                    config.pop(key, None)
                else:
                    config[key] = value
            _log_warn(f"保存插件设置失败: {exc}")
            return self._err("保存失败，请重试", 500)
        return self._ok(updates, "设置已保存")

    async def get_meta(self) -> Any:
        return self._ok(
            {
                "plugin": PLUGIN_NAME,
                "kinds": [KIND_LIVE, KIND_DYNAMIC],
                "kinds_config": KIND_CONFIG_KEY,
                "notify_kinds": [{"value": k, "label": NOTIFY_LABELS[k]} for k in NOTIFY_KINDS],
                "limits": {
                    "check_interval": [30, 600],
                    "dynamic_check_interval": [30, 600],
                    "max_monitors": self._int_attr("max_monitors", 50),
                },
            }
        )
