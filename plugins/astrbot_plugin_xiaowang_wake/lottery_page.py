"""Ledger reports and local administrator confirmations for grants and unbinding."""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import time

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX

from .local_embedding import PLUGIN_NAME
from .lottery_chat import notice_name
from .lottery_store import Refused, UID

ROUTE = f"/{PLUGIN_NAME}/page/lottery"
GRANT_ROUTE = ROUTE + "/grant"
UNBIND_ROUTE = ROUTE + "/unbind"
HEADERS = {"Cache-Control": "private, no-store"}
PREVIEW_TTL = 180
MAX_PREVIEWS = 128


class LotteryPage:
    def __init__(self, lottery):
        self.lottery = lottery
        self.previews = {}

    def register(self):
        self.lottery.context.register_web_api(ROUTE, self.view, ["POST"], "汪汪币账本与抽奖明细（只读）")
        self.lottery.context.register_web_api(GRANT_ROUTE, self.grant, ["POST"], "小汪赠送抽奖（本机管理员）")
        self.lottery.context.register_web_api(UNBIND_ROUTE, self.unbind, ["POST"], "小汪取消绑定（本机管理员）")

    def close(self):
        self.previews.clear()
        routes = self.lottery.context.registered_web_apis
        mine = ((ROUTE, self.view), (GRANT_ROUTE, self.grant), (UNBIND_ROUTE, self.unbind))
        routes[:] = [r for r in routes if (r[0], r[1]) not in mine]

    def _authenticated(self):
        return bool(request.username and not request.username.startswith(API_KEY_USERNAME_PREFIX)
                    and request.plugin_name == PLUGIN_NAME and not self.lottery.stop.is_set())

    def _local_admin(self):
        if (not self._authenticated() or request.method != "POST"
                or request.client_host not in ("127.0.0.1", "::1", "::ffff:127.0.0.1")):
            return False
        host = request.headers.get("host", "").lower()
        origin = request.headers.get("origin")
        if (not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", host)
                or (origin is not None and origin not in ("http://" + host, "https://" + host))
                or request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")):
            return False
        admin = self.lottery.context.get_config(None).get("dashboard", {}).get("username")
        return bool(admin and request.username == admin)

    async def _prepare(self, uid, operation):
        target, preview = await asyncio.to_thread(self.lottery.store.prepare_grant, uid)
        card = await self.lottery._group_card(target.group_umo, target.openid)
        preview["display_name"] = notice_name(card) or notice_name(preview["display_name"]) or "这位群友"
        now = time.monotonic()
        self.previews = {k: v for k, v in self.previews.items() if v[1] > now}
        if len(self.previews) >= MAX_PREVIEWS:
            del self.previews[next(iter(self.previews))]
        nonce = secrets.token_hex(24)
        self.previews[(operation, request.username, nonce)] = (target, now + PREVIEW_TTL)
        if operation == "unbind":
            preview["bound_at"] = target.created_at
        preview["binding_revision"] = target.revision
        return {**preview, "request_id": nonce}

    async def _handle_action(self, data, operation):
        if not isinstance(data, dict):
            raise ValueError
        action, uid = data.get("action"), data.get("uid")
        if not isinstance(uid, str) or not UID.fullmatch(uid):
            raise ValueError
        if action == "prepare" and data.keys() == {"action", "uid"}:
            return await self._prepare(uid, operation)
        nonce = data.get("request_id")
        if not isinstance(nonce, str) or not re.fullmatch("[a-f0-9]{48}", nonce):
            raise ValueError
        # Use separate permissions and durable receipts for each operation.
        key = operation + ":" + hashlib.sha256(("desktop-v1\0" + request.username + "\0" + nonce).encode()).hexdigest()
        store = self.lottery.store
        if action == "status" and data.keys() == {"action", "uid", "request_id"}:
            lookup = store.release_status if operation == "unbind" else store.grant_status
            return await asyncio.to_thread(lookup, uid, key) or {"not_found": True}
        preview = (operation, request.username, nonce)
        target, expires = self.previews.get(preview, (None, 0))
        if operation == "unbind":
            if action != "confirm" or data.keys() != {"action", "uid", "request_id"}:
                raise ValueError
            receipt = await asyncio.to_thread(store.unbind, uid, key, target, expires)
            self.previews.pop(preview, None)
            return receipt
        count = data.get("count")
        if (action != "confirm" or data.keys() != {"action", "uid", "request_id", "count"}
                or type(count) is not int or count not in (1, 10)):
            raise ValueError
        receipt, created = await asyncio.to_thread(store.grant, uid, count, key, target, expires)
        self.previews.pop(preview, None)
        if created:
            self.lottery.wake.set()
        return receipt

    async def grant(self):
        return await self._admin_post("grant")

    async def unbind(self):
        return await self._admin_post("unbind")

    async def _admin_post(self, operation):
        if not self._local_admin():
            return error_response("仅限本机已登录的主管理员", status_code=403, headers=HEADERS)
        if not self.lottery.enabled or not self.lottery.store:
            return error_response("账本暂时不可用", status_code=503, headers=HEADERS)
        if (request.content_type or "").partition(";")[0].strip().lower() != "application/json":
            return error_response("请使用 JSON 格式", status_code=415, headers=HEADERS)
        try:
            if len(await request.body()) > 1024:
                raise ValueError
            result = await self._handle_action(await request.json(), operation)
        except Refused as exc:
            # A known precondition failed before settlement. Return a safe explanation
            # separately from an interrupted connection, where the result may exist.
            result = {"refused": str(exc)}
        except (TypeError, ValueError):
            return error_response("操作参数无效", status_code=400, headers=HEADERS)
        except Exception as exc:
            logger.warning("[xiaowang_lottery] %s unavailable: %s", operation, type(exc).__name__)
            hint = "请刷新后核对绑定状态" if operation == "unbind" else "请先核对赠送记录，避免重复赠送"
            return error_response(hint, status_code=503, headers=HEADERS)
        return json_response({"status": "ok", "data": result}, headers=HEADERS)

    async def _cards(self):
        # Fetch one batch per group so renamed members can be found by their current card.
        # Always fall back to the binding label when the directory is busy or unavailable.
        cards = {}
        groups = await asyncio.to_thread(self.lottery.store.card_targets)
        try:
            async with asyncio.timeout(0.6):
                for group, members in groups.items():
                    for start in range(0, len(members), 100):
                        ids = members[start:start + 100]
                        rows = await self.lottery.context.get_db().get_umo_senders(
                            search=group, sender_ids=ids, limit=len(ids))
                        for row, _ in rows:
                            if row.umo == group and row.sender_id in ids:
                                name = notice_name(row.sender_name)
                                if name:
                                    cards[group, row.sender_id] = name
        except Exception:
            pass
        return cards

    def _read(self, data, cards):
        result = self.lottery.store.report(**data, cards=cards)
        for item in result["rows"]:
            if "display_name" in item:
                item["display_name"] = notice_name(item["display_name"])
        result["health"] = self.lottery.health()
        return result

    async def view(self):
        if not self._authenticated():
            return error_response("仅限已登录的管理后台", status_code=403, headers=HEADERS)
        if not self.lottery.enabled:
            return json_response({"status": "ok", "data": {"disabled": True}}, headers=HEADERS)
        if not self.lottery.store:
            return error_response("账本暂时不可用", status_code=503, headers=HEADERS)
        try:
            data = await request.json()
            if (not isinstance(data, dict) or data.keys() - {"view", "page", "query", "status", "focus"}
                    or any(not isinstance(v, str) or len(v) > 80 for k, v in data.items() if k != "page")):
                raise ValueError
            needs_cards = data.get("view", "accounts") in ("accounts", "grants") or data.get("query")
            cards = await self._cards() if needs_cards else {}
            result = await asyncio.to_thread(self._read, data, cards)
            result["can_grant"] = result["can_unbind"] = self._local_admin()
        except (TypeError, ValueError):
            return error_response("查询条件无效", status_code=400, headers=HEADERS)
        except Exception as exc:
            logger.warning("[xiaowang_lottery] Report unavailable: %s", type(exc).__name__)
            return error_response("读取账本失败，请刷新重试", status_code=503, headers=HEADERS)
        return json_response({"status": "ok", "data": result}, headers=HEADERS)
