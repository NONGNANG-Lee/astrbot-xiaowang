"""Local ledger consumer and QQ group delivery, isolated from the LLM and Xiao Xing."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.platform import MessageType
from astrbot.core.message.components import At, Plain, Reply

from .lottery_chat import announcement, checkin_announcement, parse_action, reply
from .lottery_store import (
    Actor, BATCH, LotteryStore, OPENID, PLATFORM, PREFIX, ROOM, STREAMER, valid_origin,
)
from .speakers import live_name

POLL_SECONDS = 2


class Lottery:
    def __init__(self, context, config, speakers):
        self.context = context
        self.speakers = speakers
        self.enabled = (config or {}).get("lottery_enabled", True) is True
        self.checkin_enabled = (config or {}).get("checkin_enabled", True) is True
        self.store = None
        self.tasks = []
        self.stop = asyncio.Event()
        self.wake = asyncio.Event()
        self.last_ok = 0
        self.last_snapshot = 0.0
        self.problem = False
        self._warned = {}
        self.live_state_file = None

    def _warning(self, kind, exc):
        stamp = time.monotonic()
        if stamp - self._warned.get(kind, -600) >= 120:
            logger.warning("[xiaowang_lottery] %s: %s", kind, type(exc).__name__)
            self._warned[kind] = stamp

    async def start(self, directory):
        if not self.enabled or self.tasks:
            return
        try:
            self.store = await asyncio.to_thread(LotteryStore, directory)
            self.live_state_file = Path(directory).parent / "astrbot_plugin_bililive" / "state.json"
        except Exception as exc:
            self._warning("storage unavailable", exc)
            return
        self.tasks = [asyncio.create_task(self._consume(), name="wang-draw-receipts"),
                      asyncio.create_task(self._send(), name="wang-draw-notices")]
        logger.info("[xiaowang_lottery] Local ledger ready, 10 batteries per draw, 0.5 WangWang coin per win.")

    async def close(self):
        self.stop.set()
        self.wake.set()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
            self.tasks.clear()
        if self.store:
            await self._snapshot(False)

    async def _snapshot(self, running):
        # No subject identifiers, message content or balances in the health file.
        self.last_snapshot = time.monotonic()
        data = {"version": "2.2.1", "running": running, "updated_at": int(time.time()),
                "last_sync": self.last_ok, "source_ok": self.last_ok > 0 and not self.problem,
                "workers": sum(not t.done() for t in self.tasks)}
        def save():
            target = self.store.path.with_name("lottery_status.json")
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            temp.replace(target)
        try:
            await asyncio.to_thread(save)
        except OSError as exc:
            self._warning("health snapshot", exc)

    async def _pause(self, event):
        try:
            await asyncio.wait_for(event.wait(), timeout=POLL_SECONDS)
        except TimeoutError:
            pass

    async def _consume(self):
        while not self.stop.is_set():
            before = self.problem
            n = 0
            try:
                n = await asyncio.to_thread(self.store.ingest)
                if self.checkin_enabled:
                    rows, cursor = await asyncio.to_thread(self.store.checkin_batch)
                    if rows:
                        sessions = self._live_sessions()
                        for row in rows:
                            item = await asyncio.to_thread(self.store.process_checkin, row, sessions)
                            if item and item.get("id"):
                                self.wake.set()
                        await asyncio.to_thread(self.store.advance_checkin_cursor, cursor)
                self.problem = False
                if not self.last_ok:
                    logger.info("[xiaowang_lottery] Gift source ready, read-only.")
                self.last_ok = int(time.time())
                if n:
                    self.wake.set()
            except Exception as exc:
                self.problem = True
                self._warning("gift source temporarily unavailable", exc)
            if (not self.last_snapshot or self.problem != before or
                    time.monotonic() - self.last_snapshot > 45):
                await self._snapshot(True)
            if n != BATCH:
                await self._pause(self.stop)

    def _live_sessions(self):
        """Read only the sanitized broadcast-duration summary from BiliLive."""
        path = self.live_state_file
        if not path or not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            sessions = data.get("live_sessions", {})
            result = {}
            if isinstance(sessions, dict):
                for row in sessions.get("history", []) if isinstance(sessions.get("history"), list) else ():
                    if isinstance(row, dict) and row.get("day"):
                        result[str(row["day"])] = max(0, int(row.get("duration", 0)))
                active = sessions.get("active", {})
                if isinstance(active, dict):
                    for day, start in active.items():
                        try:
                            result[str(day)] = max(0, int(time.time()) - int(start))
                        except (TypeError, ValueError):
                            continue
            return result
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return {}

    async def _send(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                checkin = await asyncio.to_thread(self.store.pending_checkin)
                if checkin and not self.stop.is_set() and await self.deliver_checkin(checkin):
                    continue
                item = await asyncio.to_thread(self.store.pending)
                if item and not self.stop.is_set() and await self.deliver(item):
                    continue
            except Exception as exc:
                self._warning("notice queue", exc)
            await self._pause(self.wake)

    async def deliver_checkin(self, item):
        origin = item["group_umo"]
        uid = item["openid"]
        if not valid_origin(origin) or not OPENID.fullmatch(uid):
            await asyncio.to_thread(self.store.checkin_transition, item["id"], "pending", "failed")
            return True
        try:
            platform = self._platform(origin)
        except ValueError:
            await asyncio.to_thread(self.store.checkin_transition, item["id"], "pending", "failed")
            return True
        if not platform or self.stop.is_set():
            return False
        card = await self._group_card(origin, uid)
        chain = MessageChain().message(checkin_announcement(item, card))
        chain.use_markdown(False)
        group = origin[len(PREFIX):]
        ids = platform._session_last_message_id
        if not await asyncio.to_thread(self.store.checkin_transition, item["id"], "pending", "sending"):
            return True
        previous = ids.get(group)
        try:
            async with asyncio.timeout(10):
                sent = await self.context.send_message(origin, chain)
            state = "pending" if sent is False else ("ack" if ids.get(group) and ids[group] != previous else "uncertain")
        except Exception as exc:
            self._warning("QQ check-in unconfirmed", exc)
            state = "uncertain"
        await asyncio.to_thread(self.store.checkin_transition, item["id"], "sending", state)
        return state != "pending"

    def _platform(self, origin):
        """Restore a verified group scene after a restart before the first incoming message."""
        platform = self.context.get_platform_inst(PLATFORM)
        if platform is None:
            return None
        meta = platform.meta()
        if meta.id != PLATFORM or meta.name != "qq_official":
            raise ValueError("wrong platform")
        client = getattr(platform, "client", None)
        if (client is None or getattr(client, "is_shutting_down", False) is True
                or (hasattr(client, "_active_websockets") and not getattr(client, "_connection", None))):
            return None
        group = origin[len(PREFIX):]
        scene = platform._session_scene.get(group)
        if scene not in ("group", None):
            raise ValueError("wrong scene")
        if not platform._allow_group_proactive_send:
            return None
        if not scene:
            platform.remember_session_scene(group, "group")
        return platform if platform._session_scene.get(group) == "group" else None

    async def _group_card(self, origin, uid):
        """Only the bound QQ bot, group and sender may supply the live label."""
        if not valid_origin(origin) or not OPENID.fullmatch(uid):
            return ""
        try:
            async with asyncio.timeout(0.4):
                rows = await self.context.get_db().get_umo_senders(
                    search=origin, sender_ids=[uid], limit=1)
            for row, _ in rows:
                if row.umo == origin and row.sender_id == uid:
                    return row.sender_name
        except Exception:
            # The original binding's card remains usable while AstrBot is busy.
            pass
        return ""

    async def deliver(self, item):
        origin = item["group_umo"]
        uid = item["openid"]
        move = self.store.transition
        if not valid_origin(origin) or not OPENID.fullmatch(uid):
            await asyncio.to_thread(move, item["id"], "pending", "failed")
            return True
        try:
            platform = self._platform(origin)
        except ValueError:
            await asyncio.to_thread(move, item["id"], "pending", "failed")
            return True
        if not platform or self.stop.is_set():
            return False
        card = await self._group_card(origin, uid)
        if self.stop.is_set():
            return False
        # Native mentions may appear as literal user IDs in proactive messages.
        chain = MessageChain().message(announcement(item, card))
        chain.use_markdown(False)
        group = origin[len(PREFIX):]
        ids = platform._session_last_message_id
        if not await asyncio.to_thread(move, item["id"], "pending", "sending"):
            return True
        previous = ids.get(group)
        try:
            async with asyncio.timeout(10):
                sent = await self.context.send_message(origin, chain)
            if sent is False:  # no adapter, no outbound request
                state = "pending"
            else:
                state = "ack" if ids.get(group) and ids[group] != previous else "uncertain"
        except Exception as exc:
            self._warning("QQ receipt unconfirmed", exc)
            state = "uncertain"
        await asyncio.to_thread(move, item["id"], "sending", state)
        return state != "pending"

    async def respond(self, event, body, explicit):
        if (not self.enabled or self.stop.is_set() or event.get_platform_id() != PLATFORM
                or event.get_message_type() != MessageType.GROUP_MESSAGE
                or not body or len(body) > 240):
            return None
        if not explicit and not any(x in body for x in ("绑定", "关联", "汪汪币", "汪汪幣", "舰长积分", "舰长分", "抽奖查询", "查询抽奖", "查询我的抽奖")):
            return None
        parts = event.get_messages()
        targets = [str(p.qq) for p in parts if isinstance(p, At) and str(p.qq) != str(event.get_self_id())]
        action = parse_action(body, explicit, targets)
        if action is None:
            return None
        if event.get_platform_name() != "qq_official" or getattr(event, "event_kind", "message") != "message":
            return None
        origin = event.unified_msg_origin
        group = str(event.get_group_id() or "")
        uid = str(event.get_sender_id() or "")
        if not valid_origin(origin) or origin != PREFIX + group or not OPENID.fullmatch(uid):
            return "没能核对当前群和发言人，暂时不能操作汪汪币"
        if not self.store:
            return "汪汪币账本暂时不可用，稍后再试"
        if action.kind in ("adjust", "bind"):
            raw = getattr(event.message_obj, "raw_message", None)
            # A chat claim, a quoted author or an LLM tool must never act as the sender.
            if (str(getattr(getattr(raw, "author", None), "member_openid", "")) != uid
                    or str(getattr(raw, "group_openid", "")) != group
                    or str(getattr(raw, "id", "") or "") != str(event.message_obj.message_id or "")
                    or any(not isinstance(p, (Plain, At, Reply)) for p in parts)):
                return "无法确认原始发言人，请单独发一条文字消息"
        try:
            name = live_name(event)
            if not name and action.kind == "bind":
                name = (await self.speakers.names_for(event, self.context)).get(uid, "")
            actor = Actor(uid, origin, name, str(getattr(event.message_obj, "message_id", "") or ""))
            return await asyncio.to_thread(reply, self.store, actor, action)
        except Exception as exc:
            self._warning("group operation", exc)
            return "这次没能确认结果，请先查一下汪汪币余额，避免重复操作"

    def health(self):
        live = False
        stamp = 0
        identity, checked = "guest", 0
        try:
            file = self.store.source.with_name("gift_status.json")
            data = json.loads(file.read_bytes())
            room = data["gift_rooms"][STREAMER]
            identity = room.get("identity","guest")
            checked = data.get("gift_report_checked",0)
            stamp = int(room["heartbeat"])
            live = bool(room["room_id"] == ROOM and data["running"] and data["gift_recording"]
                        and data["gift_storage"] and room["status"] == "已连接"
                        and 0 <= time.time() - stamp <= 135)
        except (KeyError, TypeError, ValueError, OSError, AttributeError):
            pass
        return {"connected": live, "heartbeat": stamp, "last_sync": self.last_ok,
                "gift_identity": identity, "gift_report_checked": checked,
                "ready": bool(self.store and time.time() - self.last_ok < 60 and not self.problem and len(self.tasks) == 2
                              and not any(t.done() for t in self.tasks))}
