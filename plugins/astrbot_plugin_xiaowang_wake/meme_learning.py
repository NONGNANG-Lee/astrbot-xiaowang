"""Resolve a requested sticker from the current group, without fetching any chat URL."""

from __future__ import annotations

import asyncio
import contextvars
import re
from collections import OrderedDict
from dataclasses import dataclass, field

from astrbot.core.message.components import Image, Plain, Reply

from .meme_images import local_bytes
from .speakers import tag


@dataclass(frozen=True)
class Source:
    message: str
    member: str
    data: bytes = field(repr=False)


class Targets:
    """Small RAM-only window for QQ replies which contain just a message ID."""

    def __init__(self):
        self.recent = OrderedDict()
        self.latest = {}
        self.waiting = OrderedDict()

    def _drop(self, key):
        entry = self.recent.pop(key, None)
        if entry:
            entry[1].cancel()
        if self.latest.get(key[0]) == key[1]:
            self.latest.pop(key[0], None)

    def remember(self, identity, raw):
        group, message, member = identity
        key = (group, message)
        self._drop(key)
        timer = asyncio.get_running_loop().call_later(
            120, self._drop, key, context=contextvars.Context()
        )
        self.recent[key] = Source(message, member, raw), timer
        self.latest[group] = message
        while (
            len(self.recent) > 12 or sum(len(v[0].data) for v in self.recent.values()) > 8 * 1024 * 1024
        ):
            self._drop(next(iter(self.recent)))

    def cancel(self, identity):
        key = identity[0], identity[2]
        timer = self.waiting.pop(key, None)
        if timer:
            timer.cancel()

    def wait_for_next(self, identity):
        key = identity[0], identity[2]
        self.cancel(identity)
        self.waiting[key] = asyncio.get_running_loop().call_later(
            60, self.waiting.pop, key, None, context=contextvars.Context()
        )
        if len(self.waiting) > 50:
            self.waiting.popitem(last=False)[1].cancel()

    def pending(self, identity, body, parts):
        if not identity or (identity[0], identity[2]) not in self.waiting:
            return False
        if not any(isinstance(p, Image) for p in parts):
            return False
        self.cancel(identity)
        return not re.sub(r"\[(?:表情|图片|Image|动画表情)\]|\s", "", body, flags=re.I) and all(
            isinstance(p, (Plain, Image)) for p in parts
        )

    async def resolve(self, identity, action, parts, temp, excluded):
        group, message, member = identity
        own = [p for p in parts if isinstance(p, Image)]
        replies = [p for p in parts if isinstance(p, Reply)]
        if len(replies) > 1 or len(own) > 1 or (own and replies):
            return "一次只指定一张吧，单独发图或引用那张表情就行"
        if replies:
            reply = replies[0]
            chain = reply.chain or []
            original = " ".join(
                [str(reply.message_str or ""), str(reply.text or "")]
                + [p.text for p in chain if isinstance(p, Plain)]
            )
            if excluded(original):
                return "原消息不适合收录，换张表情包吧"
            own = [p for p in chain if isinstance(p, Image)]
            if len(own) > 1:
                return "引用里有好几张，只发想学的那一张吧"
            if reply.id:
                message = tag(group, "message", str(reply.id), 12)
                cached = self.recent.get((group, message))
                if cached:
                    return cached[0]
                member = tag(group, "quote", message, 10)
            if not own:
                return "没读到引用里的原图，把那张表情单独发给我吧"
        if own:
            raw = await asyncio.to_thread(local_bytes, own[0].path or own[0].file or "", temp)
            if not raw:
                return "没读到这张图，换一张 3 MB 以内的原图试试吧"
            return Source(message, member, raw)
        if action == "previous":
            last = self.recent.get((group, self.latest.get(group)))
            return last[0] if last else "没找到刚才那张，引用它再说「小汪学这张」吧"
        self.wait_for_next(identity)
        return "把那一张单独发来吧，接下来一分钟我会学你发的下一张表情包"

    def close(self):
        for _, timer in self.recent.values():
            timer.cancel()
        for timer in self.waiting.values():
            timer.cancel()
        self.recent.clear()
        self.latest.clear()
        self.waiting.clear()
