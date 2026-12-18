"""Read-only web live-room event transport with independent heartbeat and shutdown."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
import zlib
from urllib.parse import urlencode

import aiohttp

from . import wbi, gift_identity
from .guard_events import VERSION, decode, packet

ORIGIN = "https://live.bilibili.com"
INFO = "https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo"
AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
NODE = re.compile(r"(?:[a-z0-9-]+\.)+(?:bilibili\.com|biliapi\.net)")
HEARTBEAT = packet(2, b"[object Object]")


class LiveError(Exception):
    """Only fixed diagnostics get displayed. Never log remote data or request URLs."""


def hosts(nodes):
    result = []
    for node in nodes if isinstance(nodes, list) else ():
        if not isinstance(node, dict) or str(node.get("wss_port")) != "443":
            continue
        host = str(node.get("host") or "").lower()
        if NODE.fullmatch(host) and host not in result:
            result.append(host)
    return result


class GuardSocket:
    def __init__(self, plugin):
        self.plugin = plugin
        self.session = None
        self.lock = asyncio.Lock()
        self.next_connect = 0.0
        self.identities = {}
        self.retry_as_visitor = set()

    def uses_owner(self, room):
        return (room == gift_identity.ROOM
                and gift_identity.OWNER in getattr(self.plugin,"gift_monitor_uids",lambda:set())())

    async def _info(self, room):
        # The gift owner authorizes just their own room. Other subscriptions
        # always keep their visitor transports. No user credential goes to WSS.
        async with self.lock:
            delay = self.next_connect - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            if not await self.plugin._ensure_wbi_keys():
                raise LiveError("直播接口暂不可用")
            b3 = self.plugin._buvid.get("b3", "")
            if not b3:
                await self.plugin._ensure_buvid()
                b3 = self.plugin._buvid.get("b3", "")
            if not b3:
                raise LiveError("访客会话暂不可用")
            if not self.session or self.session.closed:
                # Long-lived sockets must not consume the live-status poller's pool.
                self.session = aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=14, sock_connect=8),
                    cookie_jar=aiohttp.DummyCookieJar(),
                    connector=aiohttp.TCPConnector(limit=0, ttl_dns_cache=300),
                )
            keys = self.plugin._wbi_keys
            params = wbi.encode_wbi(
                {"id": room, "type": 0, "web_location": "444.8"}, keys["img_key"], keys["sub_key"]
            )
            headers = {
                "Referer": f"{ORIGIN}/{room}",
                "Origin": ORIGIN,
                "User-Agent": AGENT,
                "Cookie": f"buvid3={b3}",
            }
            user = 0
            if self.uses_owner(room):
                if room in self.retry_as_visitor:
                    self.retry_as_visitor.discard(room)
                    mode, value = "network", ""
                else:
                    mode, value = await gift_identity.owner_session(self.plugin.data_dir, self.session)
                self.identities[room] = mode
                if mode == "owner":
                    headers["Cookie"] += "; " + gift_identity.cookie(value)
                    user = int(gift_identity.OWNER)
            self.next_connect = time.monotonic() + 1.2
            async with self.session.get(
                INFO + "?" + urlencode(params), headers=headers, allow_redirects=False
            ) as response:
                if response.status != 200:
                    raise LiveError(f"直播接口 HTTP {response.status}")
                doc = await response.json()
            if doc.get("code") != 0:
                code = doc.get("code")
                if code == -403:
                    self.plugin._wbi_keys.clear()
                raise LiveError("直播接口异常" + (f" ({code})" if type(code) is int else ""))
            data = doc.get("data") or {}
            nodes = hosts(data.get("host_list"))
            key = data.get("token")
            if not nodes or not isinstance(key, str) or not key:
                raise LiveError("缺少直播节点或访客许可")
            auth = dict(uid=user, roomid=room, protover=VERSION, platform="web", type=2, buvid=b3, key=key)
            return nodes, packet(7, json.dumps(auth, separators=(",", ":")).encode())

    async def connect(self, room, attempt, on_ready, on_event, on_beat=None):
        nodes, auth = await self._info(room)
        node = nodes[attempt % len(nodes)]
        async with self.session.ws_connect(
            f"wss://{node}/sub",
            origin=ORIGIN,
            headers={"User-Agent": AGENT},
            max_msg_size=2 * 1024 * 1024,
            autoping=True,
        ) as ws:
            await ws.send_bytes(auth)
            await self._read(ws, on_ready, on_event, on_beat)

    @staticmethod
    async def _read(ws, on_ready, on_event, on_beat=None):
        authed = False
        ready = False
        now = time.monotonic()
        deadline = now + 14
        next_ping = deadline
        while True:
            now = time.monotonic()
            if now >= deadline:
                raise LiveError("心跳超时" if authed else "连接验证超时")
            if authed and now >= next_ping:
                await asyncio.wait_for(ws.send_bytes(HEARTBEAT), timeout=6)
                next_ping = time.monotonic() + 25
            try:
                msg = await ws.receive(timeout=max(0.05, min(deadline, next_ping) - time.monotonic()))
            except asyncio.TimeoutError:
                continue
            if msg.type != aiohttp.WSMsgType.BINARY:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    continue
                raise LiveError("直播连接断开")
            try:
                events = (
                    await asyncio.to_thread(decode, msg.data)
                    if len(msg.data) > 32768
                    else decode(msg.data)
                )
            except (ValueError, zlib.error):
                # Skip a malformed packet. A continued loss of heartbeats will reconnect.
                continue
            for op, payload in events:
                if op == 8:
                    if type(payload) is not int or payload != 0:
                        raise LiveError("直播间验证未通过")
                    authed = True
                    next_ping = time.monotonic()
                    deadline = next_ping + 20
                elif op == 3 and authed:
                    deadline = time.monotonic() + 70
                    if on_beat:
                        on_beat()
                    if not ready:
                        ready = True
                        on_ready()
                elif op == 5 and authed:
                    result = on_event(payload)
                    if inspect.isawaitable(result):
                        await result  # Backpressure only when the disk queue is full.

    async def close(self):
        if self.session and not self.session.closed:
            await self.session.close()
