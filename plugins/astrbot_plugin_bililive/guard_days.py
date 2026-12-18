"""Bilibili's public 大航海榜, matched by the event's scoped UID hash only."""
from __future__ import annotations

import asyncio
from dataclasses import replace

import aiohttp

from .guard_events import LEVELS, _int, digest, valid_days

GUARD_LIST = "https://api.live.bilibili.com/xlive/app-room/v2/guardTab/topList"


def match_days(data, host, room, event):
    if not isinstance(data, dict) or not event.identifiable:
        return 0
    for part in ("top3", "list"):
        rows = data.get(part)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            uid, level = _int(row.get("uid")), _int(row.get("guard_level"))
            if not uid or _int(row.get("ruid")) != _int(host) or LEVELS.get(level) != event.level:
                continue
            if digest(room, "uid", uid, level) == event.actor:
                return valid_days(row.get("accompany"))
    return 0


async def with_days(host, room, event):
    if event.accompany or not event.identifiable or not _int(host) or not _int(room):
        return event
    # A single bounded lookup per merged purchase. Keep the authenticated
    # streamer session out of public lookups, including for other creators.
    try:
        async with asyncio.timeout(3), aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(),
            headers={"Referer": f"https://live.bilibili.com/{room}",
                     "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
        ) as client:
            for page in range(1, 6):
                params = {"roomid": room, "ruid": host, "page": page, "page_size": 30}
                async with client.get(GUARD_LIST, params=params, allow_redirects=False) as resp:
                    if resp.status != 200:
                        break
                    reply = await resp.json(content_type=None)
                if not isinstance(reply, dict) or reply.get("code") != 0:
                    break
                data = reply.get("data")
                if not isinstance(data, dict):
                    break
                days = match_days(data, host, room, event)
                if days:
                    return replace(event, accompany_days=days)
                meta = data.get("info")
                if not isinstance(meta, dict) or _int(meta.get("page")) <= page:
                    break
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError, TypeError, RecursionError):
        pass
    return event
