"""A narrow grammar for group actions. No calls to the chat model or tool execution."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .lottery_store import Actor, COST, OPENID, Refused, batteries, chance, is_metro, points

HELP = ("报「小汪，绑定B站 UID 123456」就能绑定自己的账号，绑定后不能自行换绑\n"
        "盲盒按开出的礼物价值累计，盒价不另算\n"
        "每累计10电池抽1次，中奖加 0.5 汪汪币。前50抽每抽2%，连空50抽后每抽加2个百分点，"
        "第99抽必中，中奖后重置\n问「小汪，我多少抽没中了」就能查进度")
BIND_HINT = "请发「小汪，绑定B站 UID 123456」，把数字换成你自己的 UID，绑定后不能自行换绑"
ADJUST_HINT = "请指定一个 B 站 UID 或用 QQ 原生提及一位群友，例如「小汪，给 UID 123456 加 0.5 汪汪币」"
BILI = r"(?:(?:b站|哔哩哔哩|bilibili|阿b)(?:的)?(?:账号|帐号|号|账户)?(?:的)?(?:uid|id)?|uid)"
D = r"(?P<uid>[1-9][0-9]{0,18})"
BIND = re.compile(
    rf"(?:(?:帮我|给我|我要|我想|我来|请帮我|麻烦帮我|请)?(?:绑定|绑一下|绑上|关联)(?:一下|下|到)?"
    rf"(?:我(?:的)?)?(?:{BILI})?(?:,(?:我的?)?(?:uid|id)?)?(?:为|是|:|=)?|我的?{BILI}(?:为|是|:|=))"
    rf"[:：]?{D}(?:吧|呀|谢谢)?"
)
TARGET = rf"(?:{BILI})?[:#]?{D}|(?P<at>＠)"
VERB = r"(?P<op>增加|加上|加给|加|添加|发放|补发|补|扣除|减少|减去|扣掉|减掉|扣|减|\+|-)"
UNIT = r"(?:汪汪币|积分|分)"
NUMBER = r"(?P<num>[0-9]{1,10}(?:\.(?:0|5)0*)?|半|一|二|两|三|四|五|六|七|八|九|十)"
QTY = rf"(?:{NUMBER}(?:个|点|枚)?{UNIT})"
# Only an entire, single, imperative message can mutate a balance.
ADJUST = [re.compile(pattern) for pattern in (
    rf"(?:请|帮我|请帮我|麻烦)?(?:给|为|帮|把)?(?:{TARGET})(?:的)?{VERB}{QTY}",
    rf"(?:请|帮我|请帮我)?(?:给|为|把)?(?:{TARGET})(?:的)?{VERB}{UNIT}[:]?{NUMBER}(?:分|个|枚)?",
    rf"(?:请|帮我|请帮我)?(?:给|为|把)?(?:{TARGET})(?:的)?{UNIT}{VERB}{NUMBER}(?:分|个|枚)?",
    rf"(?:请|帮我|请帮我)?{VERB}(?:给)?(?:{TARGET})(?:的)?{UNIT}[:]?{NUMBER}(?:分|个|枚)?",
    rf"(?:请|帮我|请帮我)?{VERB}{QTY}给(?:{TARGET})",
)]
ME = re.compile(r"(?:请|帮我|给我|麻烦|请帮我|我想知道|我想查|我想看|麻烦你|能不能帮我)?(?:查|查查|查询|看|看看|查看|报|告诉我)?"
                r"(?:一下|下)?(?:我|本人|自己|我的|本人的|自己的)?(?:当前|现在|目前|累计|一共|总共|已经)?"
                r"(?:的)?(?:还有|有|剩下|剩|已|有了)?(?:了)?(?:多少|几个|几)?(?:个|枚)?"
                r"(?:汪汪币|抽奖|抽卡|中奖|保底|抽数|抽奖进度|抽奖结果|抽奖记录|积分余额|积分)"
                r"(?:还剩|有|是|为|到|还有|剩|余额|进度|记录|情况|次数|概率|抽数|了|多少|几|抽|次|分|点|个|呢|呀|吗|啊|啦|吧|没中奖|没中|没出|没抽中|没抽到|汪汪币|六星|6星|保底)*+")
DRAW_QUERY = re.compile(
    r"(?:请|帮我|给我|麻烦|请帮我|我想知道|我想查|我想看|麻烦你|能不能帮我|能帮我|可以帮我|麻烦帮我)?"
    r"(?:查|查查|查询|看|看看|查看|告诉我)?(?:一下|下)?"
    r"(?:我|本人|自己|这次|已经|已|目前|现在|一共|总共|累计|累积|总计|连续|都|又|才|还有|还差|还要|还剩|离|距离|距|自从|从|"
    r"上次|上一次|最近|中奖|抽|获得|中|出|以来|之后|到现在|过|有|了|还|的|到|能|下次|下一|一|得|第|再|这个|"
    r"多少|几率|几|多长时间|多久|保底|奖|卡|数|进度|概率|次|发|垫|空|没|未|连空|六星|6星|汪汪币|积分|"
    r"电池|啦|吗|呀|啊|呢|吧|是|后|通共|差|更|高|多大|为)++"
)
MARKUP = re.compile(r'<qqbot-at-user\s+id="([0-9a-f]{32})"\s*/>|<@!?([0-9a-f]{32})>', re.I)


@dataclass(frozen=True)
class Action:
    kind: str
    uid: str = ""
    target: str = ""
    half: int = 0


def _amount(raw):
    if raw == "半":
        return 1
    if not raw[0].isdigit():
        return ("零一二三四五六七八九十".index(raw.replace("两", "二"))) * 2
    whole, _, part = raw.partition(".")
    return int(whole)*2 + int(part.startswith("5"))


def parse_action(body, explicit, mentions=()):
    if not body or len(body) > 240 or "\n" in body or "\r" in body:
        return None
    text = unicodedata.normalize("NFKC", body).strip().lower()
    question = text.endswith("?")
    if "小星" in text and "小汪" not in text:
        return None
    addressed = explicit or "小汪" in text
    text = text.strip(" ,.!?。~、/:").removeprefix("小汪").removesuffix("小汪").strip(" ,.!?。~、/:")
    text = re.sub(r"^(?:那个|请问|麻烦|能不能|可以让|让|可以请|请|你好)[, ]*小汪[, ]*", "", text)
    targets = [str(uid).upper() for uid in mentions]

    def mention(m):
        uid = (m[1] or m[2]).upper()
        return "＠" if targets == [uid] and OPENID.fullmatch(uid) else "无效提及"

    text = MARKUP.sub(mention, text)
    # Normalize both legacy currency names and the current name into a single grammar.
    text = re.sub(r"汪\s*汪\s*[币幣]|舰长\s*(?:积分|分)", "汪汪币", text)
    if re.search(r"\d\s+\d", text):
        return Action("bad_adjust") if addressed and "汪汪币" in text else None
    text = re.sub(r"\s+", "", text)
    if not text:
        return None
    is_bili = bool(re.search(BILI, text))
    if not targets and (addressed or is_bili and re.search(r"绑定|绑定一下|关联", text)):
        if not question and (m := BIND.fullmatch(text)):
            return Action("bind", m["uid"])
    if addressed and is_bili and not targets and re.search(r"我|自己|查",text) and re.search(
            r"绑定了|绑定的|绑了|绑的是|是多少|是什么|查.*绑定|是否绑定",text):
        return Action("binding")
    if is_bili and ("绑定" in text or "绑一下" in text or "关联" in text):
        if not addressed and not re.match(r"^(?:(?:请|麻烦)?帮我|我要|我想|我来)?(?:绑定|关联)",text):
            return None
        return Action("bind_hint")
    if addressed and re.fullmatch(r"(?:送的?|开了?)?盲盒(?:礼物)?(?:的)?(?:汪汪币|电池|抽奖|抽数)?(?:怎么|如何)(?:算|计算|记账|累计|计入|折算)(?:汪汪币|电池|抽奖|抽数)?[呀呢啊]?", text):
        return Action("box_help")
    if text in ("抽奖规则", "汪汪币规则", "汪汪币怎么抽", "汪汪币帮助", "怎么抽奖", "怎么获得汪汪币",
                "怎么绑定", "如何绑定", "抽奖帮助", "抽奖说明", "积分规则", "抽奖概率怎么算", "保底规则",
                "怎么增加汪汪币", "如何增加汪汪币", "怎么赚汪汪币", "汪汪币怎么获得"):
        return Action("help") if addressed or "汪汪币" in text else None
    if addressed or "汪汪币" in text:
        for pattern in ADJUST:
            m = pattern.fullmatch(text)
            if not m:
                continue
            if question or bool(m["at"]) != bool(targets) or len(targets) > 1 or (targets and not OPENID.fullmatch(targets[0])):
                return Action("bad_adjust")
            sign = -1 if m["op"].startswith(("扣", "减", "-")) else 1
            return Action("adjust", m["uid"] or "", targets[0] if targets else "", sign * _amount(m["num"]))
    topic = "汪汪币" in text
    if (topic or addressed and "积分" in text) and re.search(r"加|扣|减|调分|增加|发放|修改|改成|加给|减去|补发", text) and (
            addressed or targets or re.search("[0-9]",text)):
        return Action("bad_adjust")
    if text in ("汪汪币查询", "汪汪币余额查询", "抽奖查询", "查询抽奖", "查询汪汪币", "查询我的抽奖", "查询我的汪汪币"):
        return Action("query")
    if (addressed or topic) and not targets and ME.fullmatch(text) and not (
            not addressed and text == "汪汪币"):
        return Action("query")
    if (addressed or topic) and not targets and re.search(r"抽|保底|中奖|没中|汪汪币|连空", text) and (
        re.search(r"多少|几|多久|进度|概率|抽数|几率|没中|上次|还差|垫了|连空", text)
        and DRAW_QUERY.fullmatch(text.replace("小汪", "").replace(",", ""))
    ):
        return Action("query")
    if addressed and (topic or text.startswith(("查询抽奖", "查询我的抽奖", "查询积分", "我的抽奖", "我的保底"))):
        if targets or re.search(r"别人|其他人|他|她|[0-9]{2,}|@|谁的", text):
            return Action("private")
        if re.search(r"怎么|规则|如何|为什么|什么是|是什么|说明", text):
            return Action("help")
        return Action("query")
    return None


def status_text(a, *, show_uid=False):
    prefix = f"UID {a['bili_uid']} · " if show_uid else ""
    extra = f"（含赠送 {a['granted_draws']} 抽）" if a.get("granted_draws") else ""
    return (f"{prefix}当前有 {points(a['points_half'])} 汪汪币\n"
            f"累计 {a['total_draws']} 抽{extra}，中了 {a['wins_total']} 次，连续 {a['miss_streak']} 抽没中\n"
            f"下一抽 {chance(a['miss_streak']) // 100}%，最多再 {99 - a['miss_streak']} 抽必中\n"
            f"已攒 {batteries(a['remainder_centi'])} 电池，还差 {batteries(COST - a['remainder_centi'])} 电池抽一次")


def reply(store, actor: Actor, action: Action):
    try:
        if action.kind == "bind":
            created, a, here = store.bind(actor, action.uid)
            prefix = "绑定好了，之后在本群提醒" if created else (
                "已绑定，抽奖提醒发在本群" if here else "已绑定，提醒仍发在原绑定群")
            return prefix + "\n" + status_text(a, show_uid=True)
        if action.kind == "query":
            return status_text(store.mine(actor))
        if action.kind == "binding":
            return "你绑定的 B 站 UID 是 " + store.mine(actor)["bili_uid"]
        if action.kind == "private":
            return "群里只查自己的汪汪币和抽奖进度"
        if action.kind == "help":
            return HELP
        if action.kind == "box_help":
            return "盲盒按开出来的礼物价值算汪，盒价不另加。比如开出 25 电池，之前没余量就抽 2 次，剩下 5 电池接着攒"
        if action.kind == "bind_hint":
            return BIND_HINT
        if action.kind == "bad_adjust":
            return ADJUST_HINT if is_metro(actor.openid) else "只有 Metro 本人可以调整汪汪币"
        if action.kind == "adjust":
            uid, after = store.adjust(actor, uid=action.uid, target=action.target, half=action.half)
            sign = "+" if action.half > 0 else ""
            who = "这位群友 " if action.target else f"UID {uid} "
            return f"{who}{sign}{points(action.half)} 汪汪币，调整后 {points(after)} 汪汪币"
    except Refused as ex:
        return str(ex)
    raise ValueError("unknown action")


def notice_name(value):
    """A QQ group card may be plain text, a placeholder, or an echoed identifier."""
    if not isinstance(value, str) or len(value) > 256:
        return ""
    name = "".join(c for c in value if c == "\u200d" or unicodedata.category(c) not in {"Cc", "Cf", "Cs"})
    name = name.strip().lstrip("@＠").strip()
    normalized = unicodedata.normalize("NFKC", name).casefold()
    folded = re.sub(r"[\s_\-.\u200d]", "", normalized)
    if (not folded or folded in {"unknown", "null", "none", "userid", "openid", "uid",
            "未提供", "未知", "未知用户", "全体", "全体成员", "群友", "群成员"} or
            re.search(r"[0-9a-f]{24,}|\d{6,}|[<>@]|\[cq:|qqbotat|&(?:lt|gt|#\w+);|(?:userid|openid|uid)[:=]?\d",folded)
            or re.fullmatch(r"(?:用户|user|qq|id)?[:=]?\d+", folded)):
        return ""
    return name[:48]


WIN_WISHES = (
    "好耶，祝你今天打游戏也这么顺！",
    "恭喜呀，愿你惦记的好事也快点来～",
    "拿下啦，祝你今天还有别的小惊喜！",
    "本汪也来沾沾喜气，祝你事事顺心～",
    "恭喜！祝你今天的烦心事统统掉线～",
    "好耶，祝你出门一路绿灯，回家刚好开饭！",
    "祝你今天想吃的都吃得上，想做的都顺顺利利～",
    "恭喜呀，愿这份好心情陪你一整天！",
)


def announcement(item, current_name=""):
    name = notice_name(current_name) or notice_name(item.get("display_name")) or "这位群友"
    reward = (f"中了 {item['wins']} 次，+{points(item['added_half'])} 汪汪币"
              if item["wins"] else "这次没中")
    title = "历史礼物已补记，共补抽 " if item.get("combined") else "这笔共 "
    if item.get("granted"):
        title = "送你的 "
    text = (f"{name}，{title}{item['draws']} 抽，{reward}\n"
            f"当前 {points(item['balance_half'])} 汪汪币，连续 {item['misses']} 抽没中，"
            f"下一抽 {chance(item['misses']) // 100}%")
    if item["wins"] > 0:
        # One line per notification. Always render the same result on transport retries.
        text += "\n" + WIN_WISHES[item.get("id", 0) % len(WIN_WISHES)]
    return text


def checkin_announcement(item, current_name=""):
    """The short public confirmation used by the daily activity."""
    name = notice_name(current_name) or notice_name(item.get("display_name")) or "这位群友"
    return f"打卡成功！{name}已连续打卡{int(item.get('streak') or 1)}天，感谢支持大狗汪！"
