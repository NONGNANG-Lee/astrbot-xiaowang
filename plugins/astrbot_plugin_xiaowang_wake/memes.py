"""Learn selected group stickers in the background. Send only in the same group."""

from __future__ import annotations

import asyncio
import contextvars
import json
import re
from pathlib import Path
from weakref import WeakValueDictionary

from astrbot.api import logger
from astrbot.api.platform import MessageType
from astrbot.core.message.components import At, Image, Plain, Reply
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

from .meme_images import REVIEW, local_bytes, parse_label, prepare, render
from .meme_learning import Targets
from .meme_replies import NEEDS_WORDS, Reaction, best_match, extra_scenes, standalone
from .meme_requests import Request, inventory, is_command, parse_request, select
from .meme_store import MemeStore, Policy, chance
from .speakers import scope_for, tag, valid_sender_id

NO_COLLECT = re.compile(
    r"(?:别|不要|不许|禁止|不准|勿|不能|不让|不想被).{0,8}(?:偷|存|收|学|记|转|发|传|用|保存)|隐私|保密|私密|阅后即焚|二维码|验证码|身份证|聊天记录|截图|照片|自拍"
)
SERIOUS = re.compile(
    r"(?:不要|别|禁止|不许|不准|不想|不能|拒绝).{0,10}(?:表情|图|斗图|动图|偷|转发|复读)|"
    r"认真|严肃|别闹|闭嘴|烦死|讨厌|吵架|骂|滚开|傻[逼比]|举报|欺负|生气|冒犯|攻击|侮辱|"
    r"难受|难过|抑郁|焦虑|失恋|分手|伤心|痛苦|去世|过世|生病|医院|住院|急诊|发烧|受伤|病危|(?<![笑乐])死了|自杀|轻生|伤害|救命|"
    r"事故|急事|报警|诈骗|隐私|地址|电话|密码|账号|转账|借钱|付钱|金额|工资|银行卡|身份证|"
    r"查询|查一下|价格|史低|折扣|多少[钱元]|报错|故障|代码|诊断|教程|配置|文档|分析|为什么|怎么做|怎么办|"
    r"怎么修|怎么解决|https?://|www\.|[¥￥$@＠]|\d{5,}|(?:^|\s)/\w+",
    re.I,
)
SCENE_PATTERNS = {
    "大笑": r"哈{2,}|笑疯|笑喷|笑不活|好好笑|绷不住|[乐笑]死[我了]|[😂🤣]",
    "庆祝": r"好耶|耶{2,}|恭喜|芜湖|通关|过关|终于(?:过[啦了]|赢|上分)|赢啦|胜利|出金|撒花|🎉|🥳",
    "夸赞": r"太强|太棒|真棒|厉害|好棒|好厉害|牛哇|牛啊|牛逼|6{3,}|👍",
    "可爱": r"可爱|好萌|萌萌|萌死|卡哇伊|萌系|🥰",
    "贴贴": r"贴贴|抱抱|摸摸|蹭蹭|亲亲|想你|爱你|🫂",
    "感谢": r"谢谢|多谢|感谢|谢啦|辛苦啦|比心|🙏",
    "晚安": r"晚安|睡了|好梦|睡觉啦|睡觉去",
    "早安": r"早安|早上好|早呀|早哇",
    "打招呼": r"你好|嗨嗨|哈喽|在吗|好久不见|^在不在",
    "加油": r"加油|冲鸭|冲呀|冲冲|打气",
    "收到": r"收到|明白|知道了|懂了|好嘞|没问题|好哒",
    "害羞": r"害羞|脸红|不好意思|羞羞",
    "惊讶": r"震惊|居然|竟然|真的假的|天哪|天呐|哇塞|哇哦|😲",
    "疑惑": r"问号|不理解|啥意思|迷惑|懵了|疑惑|[?？]{2,}|🤔",
    "无语": r"无语|扶额|离谱|好家伙|服了",
    "吃瓜": r"吃瓜|围观|看戏|前排|🍉",
    "摸鱼": r"摸鱼|下班|打工|困了|犯困|摆烂|躺平",
    "调皮": r"调皮|狗头|捣蛋|整活|嘿嘿|嘻嘻|接梗|😜",
    "委屈": r"委屈|可怜巴巴|🥺",
    "安慰": r"安慰|抱一下|摸摸头|哄哄",
}
SCENE_REGEX = {s: re.compile(p) for s, p in SCENE_PATTERNS.items()}
# Standalone reactions are intentionally much narrower than during a conversation.
AMBIENT = re.compile(
    r"(?:哈{4,}|[😂🤣]{2,}|(?:好耶|芜湖|撒花|恭喜|太棒了|太强了|好厉害|🎉|🥳){1,3}|"
    r"终于(?:通关|过关|赢|上分)(?:了|啦|咯)|通关啦|赢啦|好可爱(?:呀|啊|哇)|太可爱了|晚安啦|大家晚安)[啊呀啦！!~～。🎉🥳😂🤣]*"
)
NO_TOOL = (
    "像平常在群里说话那样回复。表情包由本群插件处理，正文不要写发图动作、表情包占位符或操作过程。"
    "不要推测库存、虚构收录或声称已经发图。只有群友问用法时才介绍「小汪表情包库存」「小汪发表情包」和「小汪学这张」。"
)

def scenes_for(text):
    return {scene for scene, pattern in SCENE_REGEX.items() if scene in text or pattern.search(text)}


class Memes:
    def __init__(self, context, config, platform, providers, timeout):
        self.context, self.platform = context, platform
        self.providers, self.timeout = providers, timeout
        self.policy = Policy.read(config or {})
        self.temp = Path(get_astrbot_temp_path()).resolve()
        self.store = None
        self.ready = self.closed = False
        self.queue = asyncio.Queue(maxsize=6)
        self.worker = None
        self.saved_groups = set()
        self.targets = Targets()
        self.review_locks = WeakValueDictionary()
        # Limit simultaneous image decoding and model calls independently of chat.
        self.review_slots = asyncio.Semaphore(2)

    async def start(self, root):
        self.store = MemeStore(root, self.policy)
        try:
            await asyncio.to_thread(self.store.start)
            self.saved_groups = set(await asyncio.to_thread(self.store.groups))
            self.ready = True
            logger.info("[xiaowang_memes] Ready. Group-local stickers, no daily quotas.")
        except Exception as exc:
            logger.warning("[xiaowang_memes] Library unavailable: %s", type(exc).__name__)

    def identity(self, event):
        if (
            not self.ready
            or self.closed
            or event.get_platform_id() != self.platform
            or event.get_message_type() != MessageType.GROUP_MESSAGE
        ):
            return None
        group = scope_for(event)
        sender = event.get_sender_id()
        message = str(getattr(event.message_obj, "message_id", "") or "")
        if not message:
            history = event.get_extra("_current_platform_message_history_id")
            message = "history:" + str(history) if history else ""
        if (
            not group
            or not message
            or not valid_sender_id(sender)
            or sender == str(event.get_self_id())
        ):
            return None
        return group, tag(group, "message", message, 12), tag(group, "meme-member", sender, 10)

    async def observe(self, event, body):
        parts = event.get_messages()
        images = [p for p in parts if isinstance(p, Image)]
        if not images:
            return
        identity = self.identity(event)
        if not identity:
            return
        self.targets.latest.pop(identity[0], None)
        if (
            not self.policy.learn
            or self.queue.full()
            or len(body) > 60
            or body.startswith("/")
            or "小星" in body
            or NO_COLLECT.search(body)
            or SERIOUS.search(body)
        ):
            return
        # Only this sender's own image. No forwarded bundles or Reply.chain.
        if any(
            isinstance(p, Reply) or (isinstance(p, At) and str(p.qq) != str(event.get_self_id()))
            for p in parts
        ):
            return
        if len(images) != 1:
            return
        image = images[0]
        path = image.path or image.file or ""
        if not path or not Path(path).is_absolute():
            return
        # Snapshot before AstrBot disposes of temporary files. No event is kept.
        raw = await asyncio.to_thread(local_bytes, path, self.temp)
        if raw is None or self.queue.full() or self.closed:
            return
        self.targets.remember(identity, raw)
        self.queue.put_nowait((*identity, raw))
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(
                self._drain(), name="xiaowang-meme-review", context=contextvars.Context()
            )

    async def _label(self, preview):
        for provider_id in self.providers:
            if self.closed:
                return None
            try:
                model = self.context.get_provider_by_id(provider_id)
                if not model:
                    continue
                async with asyncio.timeout(self.timeout):
                    result = await model.text_chat(
                        system_prompt=REVIEW,
                        prompt="审核这张候选表情包，仅返回 JSON。",
                        image_urls=[preview],
                        request_max_retries=1,
                    )
                if result.role == "assistant" and result.completion_text:
                    return parse_label(result.completion_text)
            except Exception as exc:
                logger.info("[xiaowang_memes] Review model unavailable: %s", type(exc).__name__)
        raise RuntimeError("No sticker review provider available")

    async def _review(self, group, message, member, raw, *, request=None):
        candidate = await asyncio.to_thread(prepare, raw)
        if not candidate or self.closed:
            return "format"
        # A quote can arrive while the original is under automatic review.
        lock = self.review_locks.setdefault((group, candidate.fingerprint), asyncio.Lock())
        async with lock, self.review_slots:
            if self.closed:
                return
            job = await asyncio.to_thread(
                self.store.observe, group, message, member, candidate, request=request
            )
            if not job or isinstance(job, str) or self.closed:
                return job
            art = await asyncio.to_thread(render, candidate)
            if self.closed:
                return
            label = await self._label(art.preview) if art else None
            if not self.closed and await asyncio.to_thread(self.store.finish, group, job, art, label):
                self.saved_groups.add(group)
                logger.info("[xiaowang_memes] New sticker selected (%s).", job.reason)
                return "saved"
            return "rejected" if not label or not art else "space"

    async def _drain(self):
        while not self.closed and not self.queue.empty():
            try:
                await self._review(*self.queue.get_nowait())
            except Exception as exc:
                logger.warning("[xiaowang_memes] Skipped image: %s", type(exc).__name__)
            finally:
                self.queue.task_done()

    def request_for(self, event, body, addressed, recent):
        """Only act on the live speaker's request, never the quoted message or history."""
        if (
            self.closed
            or event.get_extra("xiaowang_meme_used")
            or getattr(event, "_has_send_oper", False)
            or event.get_extra("handlers_parsed_params", {})
            or "小星" in body
        ):
            return None
        parts = event.get_messages()
        if self.targets.waiting and self.targets.pending(self.identity(event), body, parts):
            return Request("learn", "")
        if any(isinstance(p, At) and str(p.qq) != str(event.get_self_id()) for p in parts):
            return None
        own_command = is_command(body)
        if not (addressed or recent or own_command):
            return None
        attached = any(isinstance(p, (Reply, Image)) for p in parts)
        if (
            recent
            and not attached
            and re.fullmatch(
                r"(?:那就|再)?(?:再发|再来|再给我来|换|发|来)(?:一)?[个张](?:吧|呗|呢|啊)?[！!。~～]?",
                body,
            )
        ):
            return Request("send", "来张表情包")
        req = parse_request(body, attached, recent=recent)
        if not req:
            return None
        if not addressed and not own_command and attached and any(isinstance(p, Reply) for p in parts):
            return None
        if req.action in ("learn", "previous") and NO_COLLECT.search(req.text):
            return None
        if req.action == "send" and SERIOUS.search(req.text):
            return None
        if (
            req.action == "send"
            and attached
            and (
                re.search(r"这[张个]|那[张个]|引用|原图|同款|同一张", req.text)
                or any(isinstance(p, Image) for p in parts)
            )
        ):
            return Request("match", req.text)
        return req

    async def handle_request(self, event, req):
        """A requested action bypasses spontaneous selection, never the group boundary."""
        identity = self.identity(event)
        if not identity:
            return "暂时读不到本群的表情库，等会儿再试吧"
        group, message, _ = identity
        self.targets.cancel(identity)
        try:
            if req.action == "help":
                return "带一张图或者引用它说「小汪学这张」就行，确认是合适的表情包我就收下"
            if req.action in ("learn", "previous"):
                if not self.policy.learn:
                    return "本群暂停了表情包学习"
                source = await self.targets.resolve(
                    identity,
                    req.action,
                    event.get_messages(),
                    self.temp,
                    lambda text: NO_COLLECT.search(text) or "小星" in text,
                )
                if isinstance(source, str):
                    return source
                result = await self._review(
                    group, source.message, source.member, source.data, request=message
                )
                return {
                    "saved": "学会啦，已经收进本群的表情包库了",
                    "known": "这张我已经会啦",
                    "duplicate": "",
                    "blocked": "这张已从本群移除，不能再收录",
                    "format": "这张图没法当表情包读取，换张清晰的小图试试吧",
                    "rejected": "这张没通过表情包检查，换张合适的吧",
                    "space": "本群表情库空间不足，先在面板里腾点位置吧",
                }.get(result, "这次没学成功，稍后再试吧")
            rows = await asyncio.to_thread(self.store.catalog, group)
            if not rows:
                return inventory(rows)
            if req.action == "list":
                if not self.policy.send:
                    return inventory(rows) + "，目前暂停发图"
                return inventory(rows)
            if not self.policy.send:
                return f"本群有 {len(rows)} 张表情包，目前暂停发图"
            if req.action == "match":
                source = await self.targets.resolve(
                    identity,
                    req.action,
                    event.get_messages(),
                    self.temp,
                    lambda text: NO_COLLECT.search(text) or "小星" in text,
                )
                if isinstance(source, str):
                    return "没读到指定的那张表情，可以按本群库存编号点图"
                photo = await asyncio.to_thread(prepare, source.data)
                item = await asyncio.to_thread(self.store.match_saved, group, photo) if photo else None
            else:
                item = select(rows, req.text, scenes_for(req.text))
            if item is None:
                return f"本群有 {len(rows)} 张表情包，没找到你说的那张，试试「小汪表情包库存」"
            result = await self._send(event, identity, item, False, requested=True)
            if result is True or result == "duplicate":
                return ""
            return "找到了，但这次没能确认发出去"
        except Exception as exc:
            logger.warning("[xiaowang_memes] Requested %s failed: %s", req.action, type(exc).__name__)
            if req.action in ("learn", "previous"):
                return "这次没能完成识图，稍后再让我学一次吧"
            return "这次没读到表情库，稍后再试吧"

    def _eligible(self, event, text):
        if (
            not self.policy.send
            or not text
            or len(text) > 80
            or SERIOUS.search(text)
            or text.startswith("/")
            or "小星" in text
            or event.get_extra("xiaowang_meme_used")
            or getattr(event, "_has_send_oper", False)
            or any(
                isinstance(p, Reply) or (isinstance(p, At) and str(p.qq) != str(event.get_self_id()))
                for p in event.get_messages()
            )
            or event.get_extra("handlers_parsed_params", {})
        ):
            return None
        identity = self.identity(event)
        if identity and identity[0] in self.saved_groups:
            return identity
        return None

    @staticmethod
    def _sensitive(history):
        for entry in history[-4:]:
            text = entry.get("content", "")
            if not isinstance(text, str):
                return True
            if entry.get("role") == "user" and text.startswith("{"):
                try:
                    info = json.loads(text)
                except (ValueError, RecursionError):
                    return True
                if isinstance(info, dict) and "正文" in info:
                    # Numeric substrings in speaker tags and names are not message content.
                    text = "\n".join(str(info.get(key, "")) for key in ("正文", "引用内容"))
            if SERIOUS.search(text) or re.search(r"不用图|不配图|纯文字|文字就好", text):
                return True
        return False

    async def _send(self, event, identity, item, ambient, *, requested=False, reaction=False):
        if self.identity(event) != identity or event.get_extra("xiaowang_meme_used"):
            return False
        group, message, _ = identity
        event.set_extra("xiaowang_meme_used", True)
        try:
            data = await asyncio.to_thread(
                self.store.claim, group, message, item, ambient, requested=requested, reaction=reaction
            )
            if isinstance(data, str):
                return data if requested else False
            if not data or self.closed:
                return False
            payload = MessageChain([Image.fromBytes(data)])
            try:
                async with asyncio.timeout(8):
                    await event.send(payload)
            finally:
                # A failed QQ upload can leave the image in the stream buffer.
                # Do not merge it into a subsequent text fallback.
                if getattr(event, "send_buffer", None) is payload:
                    event.send_buffer = None
            event.set_extra("xiaowang_meme_delivered", True)
            logger.info(
                "[xiaowang_memes] Sent a %s sticker.",
                "requested" if requested else "ambient" if ambient else event.get_extra("xiaowang_meme_roll", "chat"),
            )
            return True
        except Exception as exc:
            logger.warning("[xiaowang_memes] Sticker not retried: %s", type(exc).__name__)
            return False

    async def ambient(self, event, body, history_builder):
        """Occasionally react to clear, unaddressed good news or laughter, without text."""
        if (
            not self.policy.ambient_percent
            or not self.saved_groups
            or len(body) > 80
            or event.is_at_or_wake_command
            or "小汪" in body
            or not AMBIENT.fullmatch(body)
            or any(not isinstance(part, Plain) for part in event.get_messages())
        ):
            return
        identity = self._eligible(event, body)
        if not identity or not chance(self.policy.ambient_percent):
            return
        scenes = scenes_for(body)
        if not scenes:
            return
        try:
            choices = await asyncio.to_thread(self.store.choices, *identity[:2], True, scenes)
            if not choices:
                return
            chosen = best_match(choices, body, scenes, set())
            if not chosen:
                return
            turn = await history_builder(event, body)
            if turn.scope != identity[0] or not turn.history or self._sensitive(turn.history):
                return
            await self._send(event, identity, chosen[0], True)
        except Exception as exc:
            logger.warning("[xiaowang_memes] Standalone reaction skipped: %s", type(exc).__name__)

    async def offer(self, event, body, turn, tools):
        """One draw per actual group reply. Ambient reactions and requests are separate."""
        if (
            turn.scope not in self.saved_groups
            or event.get_platform_name() != "qq_official"
            or tools.get_tool("send_meme")
            or NEEDS_WORDS.search(body)
            or any(not isinstance(p, (Plain, At)) for p in event.get_messages())
        ):
            return NO_TOOL
        identity = self._eligible(event, body)
        if not identity or turn.scope != identity[0] or self._sensitive(turn.history):
            return NO_TOOL
        if event.get_extra("xiaowang_meme_roll") is None:
            event.set_extra("xiaowang_meme_roll", self.policy.reply_mode())
        mode = event.get_extra("xiaowang_meme_roll")
        if mode == "after" or (mode == "only" and standalone(body)):
            return Reaction(identity, mode, body)
        return NO_TOOL

    async def react(self, event, plan, answer=""):
        """Select by the actual chat tone, and reserve just before sending."""
        if not self.policy.send or self.closed or self.identity(event) != plan.identity:
            return False
        if event.get_extra("xiaowang_meme_used") or event.is_stopped():
            return False
        if (plan.mode == "only" and getattr(event, "_has_send_oper", False)) or (
            plan.mode == "after" and (not answer or SERIOUS.search(answer) or NEEDS_WORDS.search(answer))
        ):
            return False
        try:
            incoming = scenes_for(plan.body) | extra_scenes(plan.body)
            outgoing = scenes_for(answer) | extra_scenes(answer) if answer else set()
            if not incoming and not outgoing:
                return False
            choices = await asyncio.to_thread(
                self.store.choices, *plan.identity[:2], False, set(), reaction=True
            )
            chosen = best_match(choices, plan.body + "\n" + answer, incoming, outgoing)
            if not chosen:
                return False
            item, meaning = chosen
            if await self._send(event, plan.identity, item, False, reaction=True):
                return meaning
        except Exception as exc:
            logger.warning("[xiaowang_memes] Reply sticker skipped: %s", type(exc).__name__)
        return False

    async def close(self):
        self.closed = True
        self.targets.close()
        if self.worker and not self.worker.done():
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        while not self.queue.empty():
            self.queue.get_nowait()
            self.queue.task_done()
