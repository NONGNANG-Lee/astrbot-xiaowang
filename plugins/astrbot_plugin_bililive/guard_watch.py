"""Keep one scoped Bilibili connection per subscribed Xiao Wang room."""

from __future__ import annotations

import asyncio
import json
import os
import random
import sqlite3
from pathlib import Path
import re
import time
from dataclasses import dataclass

from astrbot.api import logger

from .guard_events import GIFT_COMMANDS, Purchase, Receipts, TEMPLATE, clean_name, purchase
from .guard_days import with_days
from .guard_socket import GuardSocket, LiveError
from .gift_records import parse_all
from . import gift_identity
from .gift_owner import OwnerSync

from .private_config import OWNER

PLATFORM = os.environ.get("BILILIVE_NOTIFY_PLATFORM_ID", "")
PREFIX = f"{PLATFORM}:GroupMessage:"
MERGE_SECONDS = 2.5


@dataclass
class Pending:
    event: Purchase
    targets: set[str]
    to_room: bool = False


class GuardWatch:
    def __init__(self, plugin):
        self.plugin = plugin
        self.transport = GuardSocket(plugin)
        self.owner_sync = OwnerSync(plugin)
        self.login_revision = gift_identity.revision(plugin.data_dir)
        self.next_identity_retry = 0.0
        self.receipts = Receipts(plugin.data_dir)
        self.rooms: dict[str, tuple[int, str]] = {}
        self.connections: dict[str, tuple[int, asyncio.Task]] = {}
        self.connected: set[str] = set()
        self.errors: dict[str, str] = {}
        self.pending: dict[tuple[str, int, str, int], Pending] = {}
        self.outgoing: set[asyncio.Task] = set()
        self.send_slots = asyncio.Semaphore(3)
        self.changed = asyncio.Event()
        self.supervisor = None
        self.closed = False
        self.last_seen = self.last_sent = self.failures = 0
        self.gift_seen = self.gift_saved = self.gift_duplicates = self.gift_failures = 0
        self.gift_combos = self.gift_last = self.gift_invalid = 0
        self.gift_queue = asyncio.Queue(maxsize=2048)
        self.gift_writer = None
        self.last_health = 0
        self.health_lock = asyncio.Lock()
        self.last_beat = {}
        self.health_file = Path(plugin.data_dir) / "gift_status.json"

    def start(self):
        if not self.closed and (not self.supervisor or self.supervisor.done()):
            self.supervisor = asyncio.create_task(self._run(), name="bili-guard-supervisor")
            if self.plugin.gift_monitor_uids() and self.plugin.gift_records:
                self._start_writer()
                self.owner_sync.start()
            logger.info("[bili_guard] Xiao Wang live membership monitoring started")

    def remember(self, status_map):
        """Use the same room lookup as the existing status check, also when offline."""
        for uid, status in status_map.items():
            room = str(status.get("room_id") or "")
            if not re.fullmatch(r"[1-9][0-9]{0,16}", room):
                continue
            name = clean_name(status.get("uname"), "主播")
            if self.rooms.get(str(uid)) != (int(room), name):
                self.rooms[str(uid)] = (int(room), name)
                self.changed.set()

    @staticmethod
    def supports(target):
        return target.startswith(PREFIX) and bool(
            re.fullmatch(r"[A-Za-z0-9-]{1,128}", target[len(PREFIX) :])
        )

    def targets(self):
        if (
            self.closed
            or not self.plugin.enable_notifications
            or not self.plugin.enable_guard_notifications
        ):
            return {}
        out = {}
        for uid, info in self.plugin._load_subs().items():
            for row in info.get("groups", ()):
                target = str(row.get("umo") or "")
                # Never fall back to another QQ instance, a different group or a private chat.
                if not self.supports(target):
                    continue
                if any(self.plugin._creator_receives(uid, target, kind) for kind in ("guard", "renew")) and all(
                    self.plugin._group_notify_enabled(target, key) for key in ("notify", "notify_guard")
                ):
                    out.setdefault(str(uid), set()).add(target)
        return out

    def status(self):
        desired = self.targets()
        gift_uids = self.plugin.gift_monitor_uids()
        watched = set(desired).union(gift_uids)
        active = self.connected.intersection(watched)
        states = {}
        for uid in watched:
            states[uid] = (
                "已连接"
                if uid in active
                else self.errors.get(uid) or ("连接中" if uid in self.rooms else "等待获取房间号")
            )
        return {
            "enabled": bool(
                self.plugin.enable_guard_notifications and self.plugin.enable_notifications
            ),
            "running": bool(self.supervisor and not self.supervisor.done() and not self.closed),
            "total": len(desired),
            "connected": len(active.intersection(desired)),
            "rooms": {uid: states[uid] for uid in desired},
            "last_event": self.last_seen,
            "last_sent": self.last_sent,
            "failures": self.failures,
            "gift_recording": self.plugin.enable_gift_recording,
            "gift_monitored": len(gift_uids),
            "gift_connected": len(active.intersection(gift_uids)),
            "gift_storage": self.plugin.gift_records is not None,
            "gift_rooms": {
                uid: {
                    "room_id": self.rooms.get(uid, (None, ""))[0],
                    "uname": self.rooms.get(uid, (None, ""))[1],
                    "status": states[uid],
                    "heartbeat": self.last_beat.get(uid, 0),
                    "identity": (getattr(self.transport,"identities",{}).get(gift_identity.ROOM,"guest")
                                 if uid==gift_identity.OWNER else "guest"),
                } for uid in sorted(gift_uids)
            },
            "gift_seen": self.gift_seen,
            "gift_last": self.gift_last,
            "gift_combos": self.gift_combos,
            "gift_invalid": self.gift_invalid,
            "gift_report_status": self.owner_sync.status,
            "gift_report_checked": self.owner_sync.stamp,
            "gift_report_repaired": self.owner_sync.corrected,
            "gift_report_review": self.owner_sync.ambiguous,
            "gift_pending": self.gift_queue.qsize(),
            "gift_saved": self.gift_saved,
            "gift_duplicates": self.gift_duplicates,
            "gift_failures": self.gift_failures,
        }

    async def _run(self):
        while not self.closed:
            self.changed.clear()
            try:
                await self._sync()
                if self.plugin.gift_monitor_uids() and (not self.last_health or time.monotonic() - self.last_health >= 45):
                    await self._snapshot()
            except Exception as exc:
                logger.warning("[bili_guard] Subscription sync: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self.changed.wait(), timeout=12)
            except asyncio.TimeoutError:
                pass

    async def _sync(self):
        selected = set(self.targets()).union(self.plugin.gift_monitor_uids())
        desired = {uid: self.rooms[uid][0] for uid in selected if uid in self.rooms}
        revision = gift_identity.revision(self.plugin.data_dir)
        retry_login = self.login_revision != revision
        self.login_revision = revision
        if (getattr(self.transport,"identities",{}).get(gift_identity.ROOM) == "network"
                and revision and time.monotonic() >= self.next_identity_retry):
            retry_login = True
        if retry_login:
            self.next_identity_retry = time.monotonic() + 180
            self.last_health = 0
        for uid, (room, task) in list(self.connections.items()):
            if desired.get(uid) != room or task.done() or (retry_login and uid == gift_identity.OWNER):
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                self.connections.pop(uid, None)
                self.connected.discard(uid)
                self.errors.pop(uid, None)
        for uid, room in desired.items():
            if not self.closed and uid not in self.connections:
                self.connections[uid] = (
                    room,
                    asyncio.create_task(self._watch(uid, room), name="bili-guard-room"),
                )

    async def _watch(self, uid, room):
        attempt = failures = 0

        def connected():
            self.connected.add(uid)
            self.last_beat[uid] = int(time.time())
            self.last_health = 0
            self.changed.set()
            self.errors.pop(uid, None)
            logger.info(
                "[bili_guard] Authenticated with heartbeat (%s/%s)",
                len(self.connected),
                len(self.connections),
            )

        while not self.closed:
            started = time.monotonic()
            try:
                await self.transport.connect(
                    room, attempt, connected, lambda doc: self._accept(uid, room, doc),
                    on_beat=lambda: self.last_beat.__setitem__(uid, int(time.time())),
                )
                error = "连接结束"
            except LiveError as exc:
                error = str(exc)
            except Exception as exc:
                error = type(exc).__name__
            finally:
                self.connected.discard(uid)
            if self.closed:
                return
            if (room==gift_identity.ROOM and getattr(self.transport,"identities",{}).get(room) == "owner"
                    and time.monotonic()-started < 20 and failures >= 1):
                self.transport.retry_as_visitor.add(room)
                self.next_identity_retry = time.monotonic()+180
            if time.monotonic() - started > 90:
                failures = 0
            attempt += 1
            failures += 1
            delay = min(300, 4 * (2 ** min(7, failures - 1))) + random.uniform(0, 3)
            self.errors[uid] = error + "，等待重连"
            self.last_health = 0
            self.changed.set()
            if failures <= 2 or failures % 6 == 0:
                logger.warning("[bili_guard] %s; reconnect in %.0fs", error, delay)
            await asyncio.sleep(delay)

    def _accept(self, uid, room, doc):
        if self.closed:
            return
        current = self.rooms.get(uid)
        if not current or current[0] != room:
            return
        if str(doc.get("cmd", "")).partition(":")[0] in GIFT_COMMANDS:
            if uid not in self.plugin.gift_monitor_uids():
                return
            if self.plugin.gift_records is None:
                self.gift_failures += 1
                return
            self._start_writer()
            # The queue is bounded. Only the relevant room waits under pressure.
            item = (doc, uid, room, current[1], int(time.time()))
            try:
                self.gift_queue.put_nowait(item)
            except asyncio.QueueFull:
                return self.gift_queue.put(item)
            return
        event = purchase(doc, room, current[1], int(time.time()))
        if event is None:
            return
        # The streamer's own live room has an independent destination. Never
        # broadcast another creator's events or use QQ subscribers as a fan-out.
        feedback = getattr(self.plugin, "danmaku", None)
        to_room = bool(feedback and feedback.accepts_guard(uid, room, event))
        targets = set() if self.plugin._in_quiet_hours() else self.targets().get(uid, set())
        if not targets and not to_room:
            return
        self.last_seen = int(time.time())
        for (up, rid, _, _), pending in self.pending.items():
            if up == uid and rid == room and pending.event.same_purchase(event):
                pending.event = pending.event.merge(event)
                return
        if len(self.outgoing) >= 128:
            self.failures += 1
            logger.warning("[bili_guard] Notification queue full")
            return
        key = (uid, room, event.actor, event.when)
        self.pending[key] = Pending(event, targets, to_room)
        task = asyncio.create_task(self._flush(uid, room, key), name="bili-guard-notice")
        self.outgoing.add(task)
        task.add_done_callback(self.outgoing.discard)

    def _start_writer(self):
        if not self.gift_writer or self.gift_writer.done():
            self.gift_writer = asyncio.create_task(self._write_gifts(), name="bili-gift-writer")

    def _persist_gifts(self, batch):
        gifts = []
        invalid = 0
        for item in batch:
            try:
                receipts = parse_all(*item)
                if receipts:
                    gifts.extend(receipts)
                else:
                    invalid += 1
            except Exception:
                invalid += 1
        if not gifts:
            return 0, 0, 0, invalid
        return *self.plugin.gift_records.record_batch(gifts), invalid

    async def _write_gifts(self):
        while True:
            first = await self.gift_queue.get()
            if first is None:
                self.gift_queue.task_done()
                break
            batch = [first]
            while len(batch) < 64 and not self.gift_queue.empty():
                batch.append(self.gift_queue.get_nowait())
            try:
                for attempt in range(3):
                    try:
                        saved, dupes, combos, invalid = await asyncio.to_thread(self._persist_gifts, batch)
                        self.gift_saved += saved
                        self.gift_duplicates += dupes
                        self.gift_combos += combos
                        self.gift_invalid += invalid
                        self.gift_seen += saved + dupes + combos
                        if saved:
                            self.gift_last = int(time.time())
                        break
                    except sqlite3.OperationalError:
                        if attempt == 2:
                            raise
                        await asyncio.sleep(0.2 * (attempt + 1))
            except Exception as exc:
                self.gift_failures += len(batch)
                logger.warning("[bili_gifts] Receipt storage failed: %s", type(exc).__name__)
            finally:
                for _ in batch:
                    self.gift_queue.task_done()

    async def _snapshot(self):
        async with self.health_lock:
            # Let a pending file replacement finish before a shutdown snapshot.
            task = asyncio.create_task(self._write_snapshot())
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise

    async def _write_snapshot(self):
        # Health diagnostics only, no audience names/IDs, gifts or group identifiers.
        self.last_health = time.monotonic()
        status = self.status()
        health = {k: v for k, v in status.items() if k.startswith("gift_")}
        from . import __version__
        health.update(updated_at=int(time.time()), version=__version__, running=status["running"],
                      guard_connected=status["connected"], guard_total=status["total"])
        feedback = getattr(self.plugin, "danmaku", None)
        if feedback and hasattr(feedback, "health"):
            health["danmaku"] = feedback.health()
        def save():
            tmp = self.health_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(health, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.health_file)
        try:
            await asyncio.to_thread(save)
        except OSError as exc:
            logger.warning("[bili_gifts] Health file unavailable: %s", type(exc).__name__)

    async def _flush(self, uid, room, key):
        try:
            await asyncio.sleep(MERGE_SECONDS)
            pending = self.pending.pop(key)
            if self.closed or self.rooms.get(uid, (None, ""))[0] != room:
                return
            event = pending.event
            try:
                event = await with_days(uid, room, event)
            except Exception as exc:
                logger.info("[bili_guard] Accompaniment unavailable: %s", type(exc).__name__)
            if pending.to_room and not self.closed and self.rooms.get(uid, (None, ""))[0] == room:
                try:
                    await self.plugin.danmaku.enqueue_guard(uid, room, event, self.receipts)
                except Exception as exc:
                    logger.warning("[bili_guard] Live feedback unavailable: %s", type(exc).__name__)
            for target in sorted(pending.targets):
                async with self.send_slots:
                    try:
                        await self._deliver(uid, room, target, event)
                    except Exception as exc:
                        self.failures += 1
                        logger.warning("[bili_guard] Notification not retried: %s", type(exc).__name__)
        finally:
            self.pending.pop(key, None)

    def _still_allowed(self, uid, room, target):
        return (
            not self.closed
            and self.rooms.get(uid, (None, None))[0] == room
            and not self.plugin._in_quiet_hours()
            and target in self.targets().get(uid, ())
        )

    def _check_session(self, target):
        # On a cold start the adapter has not yet observed a group message. Its
        # native method needs the scene in order to distinguish QQ groups from
        # guild channels. Restore it only for explicitly subscribed group OpenIDs.
        get_platform = getattr(self.plugin.context, "get_platform_inst", None)
        if not callable(get_platform):
            return
        platform = get_platform(PLATFORM)
        if not platform or platform.meta().id != PLATFORM or platform.meta().name != "qq_official":
            raise RuntimeError("Xiao Wang platform unavailable")
        group = target[len(PREFIX) :]
        scenes = getattr(platform, "_session_scene", None)
        if isinstance(scenes, dict):
            if scenes.get(group) not in ("group", None):
                raise ValueError("unexpected session kind")
            if not scenes.get(group):
                if not re.fullmatch("[a-fA-F0-9]{32}", group):
                    raise ValueError("unknown group")
                platform.remember_session_scene(group, "group")

    async def _deliver(self, uid, room, target, event):
        category = "renew" if event.action in ("续舰", "自动续舰") else "guard"
        if not self._still_allowed(uid, room, target) or not self.plugin._creator_receives(uid, target, category):
            return
        uname = self.rooms[uid][1]
        template = str(self.plugin._cfg("guard_notify_template", TEMPLATE) or TEMPLATE)
        text = self.plugin._render_template(
            template,
            uname=uname,
            username=event.user,
            level=event.level,
            action=event.action,
            num=event.count,
            room_id=room,
            accompany=event.accompany,
        ).strip()[:500]
        if text and event.accompany and "{accompany}" not in template:
            text = text[:475] + "\n⚓ " + event.accompany
        if not text or self.plugin._output_blocked(text, uname, event.user, event.level):
            return
        self._check_session(target)
        if not await asyncio.to_thread(self.receipts.claim, target, event, int(time.time())):
            return
        if not self._still_allowed(uid, room, target) or not self.plugin._creator_receives(uid, target, category):
            return
        chain = self.plugin._notification_chain(text, self.plugin._notification_at_all(target, category, uid=uid))
        chain.use_markdown(False)
        ok = await asyncio.wait_for(self.plugin._deliver_alert(target, chain), timeout=15)
        if ok is False:
            raise RuntimeError("target not found")
        self.last_sent = int(time.time())
        logger.info("[bili_guard] Submitted one membership notification to Xiao Wang")

    async def close(self):
        self.closed = True
        await self.owner_sync.close()
        self.changed.set()
        if self.supervisor:
            self.supervisor.cancel()
            await asyncio.gather(self.supervisor, return_exceptions=True)
        tasks = [task for _, task in self.connections.values()] + list(self.outgoing)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.connections.clear()
        self.connected.clear()
        self.pending.clear()
        self.outgoing.clear()
        await self.transport.close()
        if self.gift_writer and not self.gift_writer.done():
            await self.gift_queue.join()
            await self.gift_queue.put(None)
            await self.gift_writer
        if self.health_file.exists() or self.plugin.gift_monitor_uids():
            await self._snapshot()
