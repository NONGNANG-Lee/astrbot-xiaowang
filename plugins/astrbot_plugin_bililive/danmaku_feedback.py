"""Optional, rate-limited live-room feedback for Xiao Wang's ledger."""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

import aiohttp
from astrbot.api import logger

from .guard_events import COMMANDS, LEVELS, Purchase, clean_name

from .private_config import OWNER, ROOM
SEND = "https://api.live.bilibili.com/msg/send"
NAV = "https://api.bilibili.com/x/web-interface/nav"
AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
SAFE = re.compile(r"^[a-zA-Z0-9%._~+/:,=$@!*-]{10,2048}$")


def _cookie_map(raw):
    if not isinstance(raw, str) or len(raw) > 4096:
        return {}
    result = {}
    for part in raw.split(";"):
        key, sep, value = part.strip().partition("=")
        if not sep or key not in {"SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5"}:
            continue
        valid = SAFE.fullmatch(value) if key in {"SESSDATA", "bili_jct"} else re.fullmatch(r"[0-9a-fA-F]{1,64}", value)
        if valid:
            result[key] = value
    return result


KINDS = ("win", "checkin", "guard")
GUARD_ACTIONS = ("上舰", "首次上舰", "续舰", "自动续舰")


def display_name(raw):
    # No account numbers, anonymous placeholders or message markup on the public screen.
    name = clean_name(raw, "")
    if (not name or name.lower() in {"unknown", "openid", "userid", "uid", "匿名观众", "群友", "未知用户"}
            or re.search(r"(?i)[0-9a-f]{24,}|\d{6,}|^(?:uid|qq|用户)?\s*\d+$|https?[:/]", name)):
        return "一位观众"
    return name[:12]


@dataclass(frozen=True, slots=True)
class Notice:
    kind: str
    name: str
    amount: int = 0
    cursor: int = 0
    event_id: int = 0
    guard: Purchase | None = None

    def render(self):
        # There is deliberately no plain-text or chat-to-room forwarding path.
        name = display_name(self.name)
        if self.kind == "checkin" and type(self.amount) is int and self.amount > 0:
            text = f"打卡成功！{name}已连续打卡{self.amount}天，感谢支持大狗汪！"
            return text if len(text) <= 30 else f"{name}连续打卡{self.amount}天，感谢支持汪！"
        if self.kind == "win" and type(self.amount) is int and self.amount > 0:
            return f"恭喜{name}抽中{self.amount / 2:g}汪汪币！"
        if self.kind == "guard" and self.guard is not None:
            event = self.guard
            if (event.command not in COMMANDS or event.action not in GUARD_ACTIONS
                    or event.level not in LEVELS.values()):
                raise ValueError("invalid membership")
            tail = f"，{event.accompany}" if event.accompany else ""
            suffix = f"{event.action}（{event.level}）{tail}！"
            return f"感谢{name[:max(1, 28 - len(suffix))]}{suffix}"
        raise ValueError("not a feedback event")


class DanmakuFeedback:
    def __init__(self, plugin):
        self.plugin = plugin
        self.task = None
        self.stop = asyncio.Event()
        self.session = None
        self.state_path = Path(plugin.data_dir) / "danmaku_feedback.json"
        self.state = {}
        self.last_warning = 0.0
        self.guards = deque()
        self.sent = dict.fromkeys(KINDS, 0)
        self.checked_at = self.last_poll = 0
        self.verified = False
        self.last_problem = ""
        self.next_allowed = 0.0

    def enabled(self):
        return self.plugin._cfg_bool("enable_danmaku_feedback", False)

    def _interval(self):
        return max(3, min(60, self.plugin._cfg_int("danmaku_feedback_interval", 8)))

    def health(self):
        return {"enabled": self.enabled(), "running": bool(self.task and not self.task.done()),
                "cursor_ready": bool(self.state), "last_poll": self.last_poll, "checked_at": self.checked_at,
                "owner_verified": self.verified, "problem": self.last_problem, "sent": self.sent.copy(),
                "guard_pending": len(self.guards), "interval": self._interval()}

    def _load_state(self):
        self.state = {}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            fields = ("checkin_id", "win_id", "result_id", "activated_at")
            if (isinstance(data, dict) and all(type(data.get(k)) is int and data[k] >= 0 for k in fields)
                    and data["activated_at"] > 0):
                self.state = {k: data[k] for k in fields}
        except (OSError, ValueError, TypeError):
            pass  # Initial activation or invalid cursor. Never replay from zero.

    def _save_state(self):
        self.state["updated_at"] = int(time.time())
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _read(self):
        import sqlite3
        return closing(sqlite3.connect(self._ledger().resolve().as_uri() + "?mode=ro", uri=True, timeout=2))

    def skip_existing(self):
        """Seed both channels from one consistent, read-only snapshot before enabling."""
        with self._read() as db:
            checks, wins, results = db.execute("""SELECT
                (SELECT COALESCE(MAX(id),0) FROM checkin_events),
                (SELECT COALESCE(MAX(id),0) FROM draw_events),
                (SELECT COALESCE(MAX(id),0) FROM draw_results)""").fetchone()
        self.state = dict(checkin_id=checks, win_id=wins, result_id=results, activated_at=int(time.time()))
        try:
            self._save_state()
        except Exception:
            self.state = {}
            raise

    def accepts_guard(self, host, room, event):
        return (self.enabled() and not self.stop.is_set() and str(host) == OWNER and room == ROOM
                and event.command in COMMANDS and event.action in GUARD_ACTIONS
                and event.level in LEVELS.values() and bool(self.state)
                and event.when >= self.state["activated_at"])

    async def enqueue_guard(self, host, room, event, receipts):
        if not self.accepts_guard(host, room, event) or len(self.guards) >= 128:
            return False
        if not await asyncio.to_thread(receipts.claim, f"live:guard:{ROOM}", event, int(time.time())):
            return False
        self.guards.append(Notice("guard", event.user, guard=event))
        return True

    def _credentials(self):
        return _cookie_map(str(self.plugin._cfg("bilibili_cookie", "") or ""))

    async def capability(self):
        cookies = self._credentials()
        if not cookies.get("SESSDATA") or not cookies.get("bili_jct"):
            return False, "缺少 SESSDATA 或 bili_jct"
        if not self.session or self.session.closed:
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10),
                                                  cookie_jar=aiohttp.DummyCookieJar())
        try:
            async with self.session.get(NAV, headers={"User-Agent": AGENT,
                    "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}, allow_redirects=False) as resp:
                doc = await resp.json(content_type=None)
            body = doc.get("data") or {}
            if doc.get("code") != 0 or body.get("isLogin") is not True:
                return False, "B站登录已失效"
            if str(body.get("mid")) != OWNER:
                return False, "登录账号不是指定主播账号"
            return True, "主播账号已核验"
        except Exception as exc:
            return False, type(exc).__name__

    def _ledger(self):
        return Path(self.plugin.data_dir).parent / "astrbot_plugin_xiaowang_wake" / "bili_lottery.sqlite3"

    def _pending(self):
        if not self.state:
            return [], []
        with self._read() as db:
            checks = db.execute("""SELECT e.id,e.streak,b.display_name FROM checkin_events e
                JOIN bili_bindings b USING(bili_uid) WHERE e.id>? AND e.result='success'
                AND e.streak>0 AND e.notice<>'none' AND e.created_at>=?
                ORDER BY e.id LIMIT 1""", (self.state["checkin_id"], self.state["activated_at"])).fetchall()
            # A late UID or blind-box price can settle an older receipt. Use the
            # append-only roll sequence, and combine all wins on the same order.
            wins = db.execute("""SELECT MAX(r.id) AS seq,e.id,e.added_half,
                    COALESCE(NULLIF(b.display_name,''),a.username,'')
                FROM draw_results r JOIN draw_events e ON e.id=r.event_id AND r.bili_uid=e.bili_uid
                LEFT JOIN bili_accounts a ON a.bili_uid=e.bili_uid
                LEFT JOIN bili_bindings b ON b.bili_uid=e.bili_uid
                WHERE r.won=1 AND r.id>? AND e.wins>0 AND e.added_half=e.wins AND e.event_time>=?
                AND ((e.outcome='credited' AND e.source IN
                        ('converted','battery','typed','unit','blind_result','checkin'))
                     OR (e.outcome='granted' AND e.source='desktop_grant'))
                GROUP BY e.id ORDER BY seq LIMIT 1""",
                (self.state["result_id"], self.state["activated_at"])).fetchall()
        return ([Notice("checkin", name, streak, seq) for seq, streak, name in checks],
                [Notice("win", name, amount, seq, event) for seq, event, amount, name in wins])

    async def _send_one(self, notice):
        if not self.enabled() or not self.verified or not isinstance(notice, Notice) or self.stop.is_set():
            return False
        text = notice.render()
        if self.plugin._output_blocked(text):
            text = replace(notice, name="一位观众").render()
            if self.plugin._output_blocked(text):
                return False
        cookies = self._credentials()
        if not cookies.get("SESSDATA") or not cookies.get("bili_jct"):
            return False
        if not self.session or self.session.closed:
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10),
                                                  cookie_jar=aiohttp.DummyCookieJar())
        jar = "; ".join(f"{k}={v}" for k, v in cookies.items())
        data = {"color": "16777215", "fontsize": "25", "mode": "1", "msg": text[:200],
                "rnd": str(int(time.time())), "roomid": str(ROOM), "csrf": cookies["bili_jct"],
                "csrf_token": cookies["bili_jct"]}
        async with self.session.post(SEND, data=data,
                                     headers={"User-Agent": AGENT, "Referer": f"https://live.bilibili.com/{ROOM}",
                                              "Cookie": jar}, allow_redirects=False) as resp:
            doc = await resp.json(content_type=None)
        message = doc.get("message") or doc.get("msg") or ""
        return resp.status == 200 and doc.get("code") == 0 and message in ("", "0", "ok", "success", "发送成功", "成功")

    def _commit(self, item):
        self.sent[item.kind] += 1
        if item.kind == "guard":
            self.guards.popleft()
        else:
            if item.kind == "checkin":
                self.state["checkin_id"] = item.cursor
            else:
                self.state["result_id"] = item.cursor
                self.state["win_id"] = max(self.state["win_id"], item.event_id)
            self._save_state()

    async def _poll(self):
        if not self.state:
            await asyncio.to_thread(self.skip_existing)
        checks, wins = await asyncio.to_thread(self._pending)
        batch = list(self.guards)[:1] + checks + wins
        self.last_poll = int(time.time())
        # Check the account once on startup and again before sending. No
        # continuous authenticated polling of Bilibili while the room is idle.
        if self.checked_at and ((not batch and self.verified)
                                or (not self.verified and self.last_poll - self.checked_at < 300)):
            return
        self.verified, reason = await self.capability()
        self.checked_at = int(time.time())
        if not self.verified:
            self.last_problem = "auth"
            if time.monotonic() - self.last_warning > 300:
                logger.info("[bili_danmaku] 反馈暂停：%s", reason)
                self.last_warning = time.monotonic()
            return
        self.last_problem = ""
        for item in batch:
            delay = self.next_allowed - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            if self.stop.is_set() or not self.enabled():
                return
            self.next_allowed = time.monotonic() + self._interval()
            if await self._send_one(item):
                self._commit(item)
            else:
                self.last_problem = "unconfirmed"

    async def _run(self):
        while not self.stop.is_set():
            try:
                if self.enabled():
                    await self._poll()
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self.last_problem = type(exc).__name__
                if time.monotonic() - self.last_warning > 300:
                    logger.warning("[bili_danmaku] 反馈暂停：%s", type(exc).__name__)
                    self.last_warning = time.monotonic()
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=self._interval())
            except asyncio.TimeoutError:
                pass

    def start(self):
        if self.task and not self.task.done():
            return
        self._load_state()
        self.checked_at = 0
        self.verified = False
        self.stop.clear()
        self.task = asyncio.create_task(self._run(), name="bili-danmaku-feedback")

    async def close(self):
        self.stop.set()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self.session and not self.session.closed:
            await self.session.close()
            self.session = None
