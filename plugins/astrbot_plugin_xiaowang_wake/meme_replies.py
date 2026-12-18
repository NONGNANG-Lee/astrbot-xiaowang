"""Local matching and per-turn QQ delivery tracking for Xiao Wang's group stickers."""
from __future__ import annotations

import asyncio
import contextvars
import re
import weakref
from dataclasses import dataclass

from astrbot.core.message.components import At, Plain, Reply

# Never replace actual questions, requests, corrections, or an opt-out with a picture.
NEEDS_WORDS = re.compile(
    r"怎么|为什么|咋|为啥|为何|到底|哪[个里天些种边]|什么|啥|几[点个分时天]|多少|谁|是不是|"
    r"能不能|好不好|要不要|会不会|不行|不对|解释|帮[忙我]|告诉|推荐|请问|请你|麻烦|求助|"
    r"查价|史低|打折|售价|促销|折扣|便宜|优惠|多少钱|元钱|steam|游戏价|打几折|折后|原价|"
    r"搜[索一]|查[查下]|链接|资料|总结|教我|教程|翻译|看图|写个|算一下|"
    r"图[片库]|表情|动图|斗图|纯文字|只用字|别发|不要发|别配|不想看|不配图|不用图|文字就好|"
    r"发烧|住院|抑郁|孤独|崩溃|不舒服|失眠|焦急|焦虑|害怕|别笑|不好笑|一点也不|不可爱|别动",
    re.I,
)
# Direct reactions must be complete conversational turns in their own right.
LIGHT = re.compile(
    r"(?:(?>小汪|本汪|汪汪|大家|早上好|早安|早哇|早呀|早啊|早|晚安|好梦|晚上好|"
    r"你好|嗨嗨?|哈喽|在吗|在不在|好久不见|hello|hi|hey|"
    r"哈哈+|笑死我?了?|笑疯了?|笑喷了?|绷不住了?|乐死我?了?|太好笑了?|"
    r"好耶|耶+|恭喜|芜湖|撒花|终于|通关|过关|赢啦|出金|一起庆祝|庆祝一下|加油|冲鸭|冲呀|冲冲|"
    r"辛苦啦|谢谢你?|多谢|感谢|谢啦|比心|太强了?|太棒了?|牛哇|牛啊|真棒|好厉害|666+|"
    r"好可爱|太可爱了?|可爱|好萌|真可爱|萌萌|好乖|贴贴|抱抱|蹭蹭|摸摸头?|亲亲|想你了?|爱你|"
    r"嘿嘿+|嘻嘻+|调皮|害羞|脸红|收到|好嘞|知道了|明白了?|懂了|没问题|好哒|"
    r"天哪|天呐|哇塞|哇哦|震惊|懵了|无语了?|好家伙|离谱|吃瓜|下班了?|摸鱼|"
    r"我?(?:困了|摆烂|委屈|肚子饿了|好饿|饿了|饿死我了|馋了)|"
    r"[嗯啊呀哇啦哦嗷呢呐嘛哈嘿哟诶咯哒了鸭]|[😂🤣🎉🥳👍🥰🫂🙏😲🤔🍉😜🥺❤🐶🐾]))+",
    re.I,
)
# The library may have a broad "cute" tag on a very specific picture.
# Restrict mismatched reactions using the saved meaning, never inferred placeholders.
SPECIFIC = (
    (r"流泪|难过|伤心|委屈|泪流|哭泣|泪汪汪", r"委屈|安慰|可怜|泪汪汪|🥺"),
    (r"起床|懒觉|叫早", r"起床|早安|早上好|早呀|早哇|早啊|叫早|睡醒|^(?:小汪[，, ]*)?早[！!。\s]*$"),
    (r"汉堡|馋嘴|想吃|吃饭|干饭|饿肚子", r"汉堡|吃|饭|饿|馋|干饭|夜宵"),
    (r"累瘫|灵魂出窍|彻底无语", r"无语|累|瘫|扶额|下班|摸鱼|摆烂|离谱|服了"),
    (r"认真做笔记|听课|记笔记", r"收到|记下|笔记|懂了|明白|学会|上课|听懂|记住"),
    (r"求抱抱|想要抱抱", r"抱|贴贴|蹭蹭|亲亲|爱你|想你|🫂"),
    (r"大笑|起哄|震惊", r"大笑|笑|哈哈|绷不住|乐死|惊|震|居然|竟然|天哪|天呐|哇塞|哇哦|好家伙|😂|🤣|😲"),
)
SPECIFIC = [(re.compile(x), re.compile(y)) for x, y in SPECIFIC]
_EXTRA = (
    (r"^(?:小汪|在吗|在不在|哈喽|hi|hello|hey|嗨|你好|早|早安|早啊|早上好|晚上好)$", "打招呼"),
    (r"起床|睡醒|早啊|^早$", "早安"),
    (r"好乖|好萌|萌死|毛茸茸|小可爱|🥰", "可爱"),
    (r"汉堡|干饭|好饿|馋了|肚子饿|吃饭|饿了|夜宵", "馋嘴"),
    (r"笑死|憋不住|乐了|笑麻|笑出声|笑趴|笑不动|🤣|😂", "大笑"),
    (r"嘿嘿|嘻嘻|坏笑|略略|淘气|打趣|开玩笑|皮一下|😋|🤪", "调皮"),
    (r"夸得|夸我|怪不好意思|脸红|害羞|害臊|过奖|谦虚", "害羞"),
    (r"好家伙|天呐|惊了|愣住了|吓一跳|吓我一跳|惊呆", "惊讶"),
)
_EXTRA = [(re.compile(x, re.I), scene) for x, scene in _EXTRA]


def compact_text(text):
    return re.sub(r"[\s，,。！!？?~～…\.、:：\-—·\ufe0f]", "", text).strip()


def standalone(text):
    text = compact_text(text)
    return bool(text and len(text) <= 22 and LIGHT.fullmatch(text))


def extra_scenes(text):
    value = compact_text(text)
    value = value.replace("小汪", "") or value
    return {scene for pattern, scene in _EXTRA if pattern.search(value)}


def best_match(rows, text, incoming, outgoing):
    """Prefer cues in the actual answer. Ties retain the store's least-used order."""
    best = None
    best_score = 0
    for item, meaning, labels in rows:
        if not meaning or any(image.search(meaning) and not cue.search(text) for image, cue in SPECIFIC):
            continue
        labels = set(labels)
        if re.search("汉堡|馋嘴|想吃|吃饭|饿肚子", meaning):
            labels.add("馋嘴")
        score = 5 * len(labels & outgoing) + 3 * len(labels & incoming)
        # Prefer specific cues to a broad greeting or a generic cute tag.
        score += len((labels & (incoming | outgoing)) - {"可爱", "打招呼"})
        if not score:
            continue
        if outgoing and not (outgoing & labels) and outgoing & {"无语", "委屈", "安慰", "疑惑"}:
            continue
        if score > best_score:
            best, best_score = (item, meaning), score
    return best


@dataclass(frozen=True)
class Reaction:
    identity: tuple
    mode: str
    body: str


class AfterText:
    """Observe one event only. The group pacer can finish in a separate task."""

    def __init__(self, owner, reaction):
        self.owner = owner
        self.reaction = reaction
        self.answer = ""
        self.sent = ""
        self.finished = self.closed = False
        self.observer = self.expiry = None
        self.follow_up = None

    def attach(self, event):
        post = getattr(event, "_post_send", None)
        if (not callable(post) or event.get_platform_name() != "qq_official"
                or event.get_extra("xiaowang_after_text") or not hasattr(event, "__dict__")):
            return False
        self.existing = vars(event).get("_post_send")

        async def observe(*args, **kwargs):
            chain = tuple(getattr(getattr(event, "send_buffer", None), "chain", ()) or ())
            try:
                receipt = await post(*args, **kwargs)
            except BaseException:
                self.detach(event)
                raise
            try:
                mid = receipt.get("id") if isinstance(receipt, dict) else getattr(receipt, "id", None)
                if not mid or any(not isinstance(p, (Plain, At, Reply)) for p in chain):
                    self.detach(event)
                else:
                    self.sent += "".join(p.text for p in chain if isinstance(p, Plain))
                    await self.flush(event)
            except Exception:
                # A sticker can never make the pacer retry an accepted text segment.
                self.detach(event)
            return receipt

        self.observer = observe
        try:
            event._post_send = observe
            event.set_extra("xiaowang_after_text", self)
        except (AttributeError, TypeError):
            self.detach(event)
            return False
        return True

    def detach(self, event):
        if self.closed:
            return
        self.closed = True
        if self.expiry:
            self.expiry.cancel()
            self.expiry = None
        if vars(event).get("_post_send") is self.observer:
            if self.existing is None:
                del event._post_send
            else:
                event._post_send = self.existing
        if event.get_extra("xiaowang_after_text") is self:
            event.set_extra("xiaowang_after_text", None)
        self.observer = None

    @staticmethod
    def _expire(ref):
        event = ref()
        if event is not None:
            tail = event.get_extra("xiaowang_after_text")
            if isinstance(tail, AfterText):
                tail.detach(event)

    async def flush(self, event):
        if self.closed or not self.finished:
            return
        if not self.answer or len(self.answer) > 90 or event.is_stopped():
            self.detach(event)
            return
        actual, expected = compact_text(self.sent), compact_text(self.answer)
        if not expected or not expected.startswith(actual):
            self.detach(event)
            return
        if actual != expected:
            # Only the pacer can still be delivering after the handler returns.
            # Avoid retaining an interrupted event or its message context.
            if not self.expiry:
                self.expiry = asyncio.get_running_loop().call_later(
                    90, self._expire, weakref.ref(event), context=contextvars.Context()
                )
            return
        self.detach(event)
        if await self.owner.react(event, self.reaction, self.answer) and self.follow_up is not None:
            self.follow_up["meme"] = True
