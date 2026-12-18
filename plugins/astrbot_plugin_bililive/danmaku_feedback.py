"""Optional, rate-limited live-room feedback for Xiao Wang's ledger."""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path

import aiohttp
from astrbot.api import logger

from .runtime_config import OWNER, ROOM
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


class DanmakuFeedback:
    def __init__(self, plugin):
        self.plugin = plugin
        self.task = None
        self.stop = asyncio.Event()
        self.session = None
        self.state_path = Path(plugin.data_dir) / "danmaku_feedback.json"
        self.state = {"checkin_id": 0, "win_id": 0, "updated_at": 0}
        self.last_warning = 0.0

    def enabled(self):
        return self.plugin._cfg_bool("enable_danmaku_feedback", False)

    def _interval(self):
        return max(3, min(60, self.plugin._cfg_int("danmaku_feedback_interval", 8)))

    def _load_state(self):
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.state.update({k: int(data.get(k, 0) or 0) for k in ("checkin_id", "win_id", "updated_at")})
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            pass

    def _save_state(self):
        self.state["updated_at"] = int(time.time())
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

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
        import sqlite3
        path = self._ledger()
        if not path.is_file():
            return [], []
        with sqlite3.connect(path) as db:
            db.row_factory = sqlite3.Row
            checks = db.execute("""SELECT e.id,e.streak,b.display_name FROM checkin_events e
                JOIN bili_bindings b USING(bili_uid) WHERE e.id>? AND e.result='success'
                ORDER BY e.id LIMIT 20""", (self.state["checkin_id"],)).fetchall()
            wins = db.execute("""SELECT e.id,e.wins,e.added_half,b.display_name FROM draw_events e
                JOIN bili_bindings b USING(bili_uid) WHERE e.id>? AND e.wins>0
                AND e.source IN ('converted','checkin','desktop_grant') ORDER BY e.id LIMIT 20""",
                (self.state["win_id"],)).fetchall()
        return checks, wins

    @staticmethod
    def _name(value):
        text = str(value or "").replace("\n", " ").replace("\r", " ").strip()
        return text[:24] if text else "一位群友"

    async def _send_one(self, text):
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
        return doc.get("code") == 0

    async def _run(self):
        while not self.stop.is_set():
            try:
                if self.enabled():
                    ok, reason = await self.capability()
                    if ok:
                        checks, wins = await asyncio.to_thread(self._pending)
                        messages = [("checkin", row) for row in checks] + [("win", row) for row in wins]
                        for kind, row in messages:
                            if kind == "checkin":
                                text = f"打卡成功！{self._name(row['display_name'])}已连续打卡{row['streak']}天，感谢支持直播间！"
                                cursor = ("checkin_id", int(row["id"]))
                            else:
                                text = f"恭喜{self._name(row['display_name'])}抽中{row['added_half'] / 2:g}汪汪币！"
                                cursor = ("win_id", int(row["id"]))
                            if await self._send_one(text):
                                self.state[cursor[0]] = max(self.state[cursor[0]], cursor[1])
                                self._save_state()
                                await asyncio.sleep(self._interval())
                            else:
                                raise RuntimeError("弹幕发送未确认")
                    elif time.monotonic() - self.last_warning > 300:
                        logger.info("[bili_danmaku] 反馈暂未启用：%s", reason)
                        self.last_warning = time.monotonic()
            except asyncio.CancelledError:
                return
            except Exception as exc:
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
