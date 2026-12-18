"""Authenticated view of saved stickers only. No API for sending or adding files."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from dataclasses import asdict

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX

from .local_embedding import PLUGIN_NAME
from .meme_store import MAX_STICKERS, MAX_STORAGE_BYTES
from .trace import HEADERS

ROUTE = f"/{PLUGIN_NAME}/page/memes"


class MemePage:
    def __init__(self, memes):
        self.memes = memes

    def register(self):
        self.memes.context.register_web_api(ROUTE, self.view, ["POST"], "小汪群表情包管理")

    def close(self):
        routes = self.memes.context.registered_web_apis
        routes[:] = [r for r in routes if r[0] != ROUTE or r[1] != self.view]

    async def view(self):
        if (
            not request.username
            or request.username.startswith(API_KEY_USERNAME_PREFIX)
            or request.plugin_name != PLUGIN_NAME
            or self.memes.closed
        ):
            return error_response("请登录 AstrBot 管理后台", status_code=403, headers=HEADERS)
        if not self.memes.ready:
            return error_response("表情库未启动", status_code=503, headers=HEADERS)
        body = await request.json()
        if not isinstance(body, dict):
            return error_response("参数无效", status_code=400, headers=HEADERS)
        group, action = body.get("group", ""), body.get("action", "list")
        if (
            not isinstance(group, str)
            or (group and not re.fullmatch(r"[a-f0-9]{16}", group))
            or action not in ("list", "block")
        ):
            return error_response("查询条件无效", status_code=400, headers=HEADERS)
        try:
            store = self.memes.store
            if action == "block":
                item = body.get("item")
                if (
                    not group
                    or type(item) is not int
                    or not 1 <= item < 2**63
                    or body.get("confirm") != "block_in_group"
                    or not (request.content_type or "").lower().startswith("application/json")
                ):
                    return error_response("移除参数无效", status_code=400, headers=HEADERS)
                if not await asyncio.to_thread(store.block, group, item):
                    return error_response("未找到本群表情", status_code=404, headers=HEADERS)
            groups = await asyncio.to_thread(store.groups)
            # The group selector also works before the first successful capture.
            for kb in await self.memes.context.kb_manager.list_kbs():
                if re.fullmatch(r"小汪群知识-[a-f0-9]{16}", kb.kb_name):
                    groups.setdefault(kb.kb_name.rsplit("-", 1)[1], 0)
            if not group:
                group = next(iter(groups), "")
            if group and group not in groups:
                if action == "block":
                    group = next(iter(groups), "")
                else:
                    return error_response("群不存在", status_code=404, headers=HEADERS)
            items = await asyncio.to_thread(store.gallery, group) if group else []
            used_bytes = 0
            for row in items:
                used_bytes += row.pop("stored_bytes")
                row["thumb"] = base64.b64encode(row["thumb"]).decode("ascii")
                row["scenes"] = json.loads(row["scenes"])
            return json_response(
                {
                    "status": "ok",
                    "data": {
                        "groups": groups,
                        "group": group,
                        "items": items,
                        "policy": asdict(self.memes.policy),
                        "storage": {
                            "used_bytes": used_bytes,
                            "max_bytes": MAX_STORAGE_BYTES,
                            "max_items": MAX_STICKERS,
                        },
                    },
                },
                headers=HEADERS,
            )
        except Exception as exc:
            logger.warning("[xiaowang_memes] Gallery unavailable: %s", type(exc).__name__)
            return error_response("表情库读取失败，请刷新重试", status_code=503, headers=HEADERS)
