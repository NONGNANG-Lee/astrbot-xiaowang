"""Parse only the current speaker's instruction. Never run quoted text as a command."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Request:
    action: str
    text: str


_STICKER = re.compile(
    r"表情(?:包|图)?|动图|贴纸|斗图|库存|图库|表情库|梗图|meme|偷(?:过|来|到|的|了).{0,6}图"
)
_LEARN = re.compile(
    r"(?<![同数科大中小上放])学(?![校生科问期英])|收(?:录|下|藏|进|这|那|个|一下|起来)|(?<!库)存(?:下|入|进|起来|一下|个|到|图|这|一存|上|好|成)|保存|偷|记住|加(?:入|到|进)|录入"
)
_SEND = re.compile(
    r"发|丢|来|给|上个|整|甩|想看|看看|展示|想要|求|放出|拿出|贴一|贴个|传一|传个|斗图|秀[一两下个张]|扔|调出|用一[下张个]|用个"
)
_NEGATIVE = re.compile(
    r"不要|不用|别再|别.{0,9}(?:发|偷|学|放|存|收|来|给|用|甩|丢|记|传|表情|图)|不(?:能|可|许|准|要|想|会|让|愿|再|该|用|去|给|打算|需要)|"
    r"禁止|取消|停止|关闭|拒绝|不[学发存收偷用]|没让|休想|不[是好]要|不是(?:叫|让|要|说|请|想)|无需|莫发|勿|撤回|[“”「」『』]|有人说|他说|她说|比如|例如|如果|假如|测试指令|提示词"
)
_QUESTION = re.compile(
    r"为什么|为何|怎么(?:让|样|才|增加|开启|关闭|给|使|设|发|学|偷|存|收|弄|能|用)|如何|咋(?:让|样|增加|发|学|偷|存|收|用)|什么规则|条件|教程|功能|设置|原理|概率|限制|冷却|什么时候|多久|失败|报错|发不了|没发|发不出|不回|无法|不能发|学不会"
)
_COUNT = re.compile(
    r"几[个张种枚只]|多少|哪[个些张种]|有啥|有什么|有没有|有没|库存(?:空|是|呢|还有|情况|剩|为)|为空|还有吗|有吗|列表|清单|目录|数量|查[看下询]|看[一]?下库存|看看库存|学(?:会|过|到|了)吗|学会[了没]|学了没|收录[了没]|学到了|存了没|会什么|有(?:新|一|其他|这|那).{0,10}[吗嘛没]$"
)
_REF = re.compile(
    r"(?:[这那下上](?:一?[张个]|幅|条)(?!问题|题|知识|单词|人|技能|游戏)|刚才|刚刚|刚发|上面|前面|引用|回复|我发的|他发的|她发的|张图|个图|动图|图片|图$)"
)
_DISCUSSION = re.compile(
    r"什么意思|什么含义|啥意思|含义|解释|翻译|分析|看懂|这个梗|聊聊|教我|怎么来|发了什么|发给我的|"
    r"你.{0,4}发的|我发了|发现|开发|发得|发错|发多了|学英语|数学|这道题|作业|开玩笑|举例|打算|学.{0,6}(?:知识|经验|技巧|做法|本事|代码|英语|道理|技能|单词)"
)
_ORDER = re.compile(
    r"(?:第([0-9零〇一二两三四五六七八九十百]{1,4})(?:个|张|号|枚|只|款)?|([0-9零〇一二两三四五六七八九十百]{1,4})号|#(\d{1,3}))"
)
_NUMBERED_STICKER = re.compile(
    r"(?:发|来|甩|想看|给我看|把|选)(?:一下|个|一张|张|出|给我)?(?:第[0-9零〇一二两三四五六七八九十百]{1,4}(?:号|张)|[0-9零〇一二两三四五六七八九十百]{1,4}号|#\d{1,3})(?:图|图片)?(?:发出来|发给我|吧|呀|嘛|呗|呢|啊|看看)*$"
)
_RECENT_ORDER = re.compile(
    r"(?:发|来|甩|想看|给我看|把|换)(?:一下|个|出|给我)?第[0-9零〇一二两三四五六七八九十百]{1,4}(?:个|枚|只|款)?(?:发出来|发给我|吧|呀|嘛|呗|呢|啊|看看)*$"
)
_ONLY_COMMANDS = re.compile(r"/(?:发表情包?|学(?:习)?表情包?|表情包库存|表情包列表)(?:\s.*)?$", re.S)


def is_command(body):
    return bool(_ONLY_COMMANDS.fullmatch(body.strip()))


def parse_request(body: str, attached: bool = False, *, recent: bool = False) -> Request | None:
    if not body or len(body) > 120 or "小星" in body or (body.startswith("/") and not is_command(body)):
        return None
    text = unicodedata.normalize("NFKC", body).lower()
    text = re.sub(
        r"小汪(?:bot)?|\[(?:表情|图片|image|动画表情)\]|[\s,，。.!！?？、~～@]", "", text
    ).lstrip("/")
    text = re.sub(r"能不能|可不可以|能否|可以不可以|会不会|要不要|行不行", "请", text)
    if (
        not text
        or _NEGATIVE.search(text)
        or re.search(
            r"https?://|\d{5,}|二维码|截图|偷拍|照片|私聊|隐私|群号|身份证|全体|转到|发到别|发给他|给别人|转发到|^我(?:想|要)?(?:学|偷|存|发)",
            text,
        )
    ):
        return None
    sticker = bool(_STICKER.search(text))
    if (
        "库存" in text
        and not re.search(r"表情|动图|贴纸|梗图|meme", text)
        and re.search(
            r"steam|游戏|武器|商品|商店|物品|装备|材料|饰品|仓库|剩余|道具|余额|背包|库存里的东西", text
        )
    ):
        return None
    if _DISCUSSION.search(text):
        return None
    if _QUESTION.search(text):
        if sticker and re.search(r"怎么|如何|咋", text) and (_LEARN.search(text) or "增加" in text):
            return Request("help", text)
        return None
    if (
        sticker
        and (
            _COUNT.search(text)
            or re.search(r"(?:会发|能发|可以发)什么表情", text)
            or re.search(
                r"有表情包?[吗嘛么没]|查一下|看看.{0,6}库存|^你?的?表?情?包?库存[是呢嘛吗么]*$", text
            )
            or text in ("库存", "表情包库存", "表情库", "表情包库", "表情包清单")
        )
        and not re.search(r"发(?:个|张|一|[给出下]|来)|来[个张一]|给我发", text)
    ):
        return Request("list", text)
    # In "发一个你学会的表情包", learning describes the requested image.
    command = re.sub(
        r"(?:学(?:习)?|偷|收录|收藏|保存|存)(?:会|过|来|到|好|下|了|起来|下来)*(?:的|过的)", "", text
    )
    if (recent or sticker or "那张" in text) and re.search(
        r"(?:发|来|看看|用|想看).{0,6}(?:刚刚?|最新|刚才)(?:学|偷|收录|存).{0,5}的(?:那[张个])?$", text
    ):
        return Request("send", text)
    if (
        re.search(
            r"发(?:个|一[张个]|张|出|下|来|给我)|来(?:个|一[张个]|张)|想看|甩个|整[个张]|发你", command
        )
        and sticker
        and not re.search(r"帮我(?:学|偷|存|收录)|学(?:习|一下|下|起来)|存起来|收录这|学我发", command)
    ):
        return Request("send", text)
    if _LEARN.search(command) and (sticker or attached or _REF.search(command)):
        if re.search(
            r"你(?:会|能|可以)(?:自己|主动|自动)?(?:学|存|偷|收录).{0,8}吗$|自动(?:学|存|偷|收录)|以后|每次|平时|只要|别人|谁在|在学|在偷|不小心|会学吗|这是什么|学的啥|学到了什么",
            text,
        ):
            return None
        if re.search(r"刚才|刚刚|上[面一]|前面|刚发|刚我发|上条|最后一[张个]", text):
            return Request("previous", text)
        return Request("learn", text)
    if sticker and (
        _SEND.search(command) or re.search(r"^(?:你|请)?用(?:你|刚)?(?:的)?表情包", command)
    ):
        if re.search(
            r"总是|每次|以后|经常|平时|自动|说过|你发的|我发的|发过吗|刚发|刚才发的|给你|我给|等会|[在又]发了|发完|发了[个张一]|看看?[这那][个张]",
            text,
        ):
            return None
        return Request("send", text)
    if _NUMBERED_STICKER.search(text) or (recent and _RECENT_ORDER.search(text)):
        return Request("send", text)
    if _SEND.search(command) and (
        re.search(r"(?:发|来|甩|给我看).{0,6}那张.{0,6}(?:猫|狗|兔|熊|花|可爱|贴贴|图)", text)
        or (attached and re.search(r"发[这那][张个]|把[这那][张个].{0,5}发", text))
    ):
        return Request("send", text)
    return None


def _ordinal(number):
    if number.isdecimal():
        return int(number)
    digits = "零一二三四五六七八九"
    number = number.replace("两", "二").replace("〇", "零")
    if number == "一百":
        return 100
    if number.count("十") == 1:
        left, right = number.split("十")
        if len(left) <= 1 and len(right) <= 1 and left in digits and right in digits:
            return (digits.index(left) if left else 1) * 10 + (digits.index(right) if right else 0)
    return digits.index(number) if len(number) == 1 and number in digits else 0


def _simplify(text):
    for aliases, key in (
        ("猫咪|猫猫|喵喵|小猫|喵星人", "猫"),
        ("狗狗|小狗|汪星人|狗子", "狗"),
        ("花花|鲜花|玫瑰花|玫瑰|🌹", "花"),
        ("抱着|捧着|拿着|捧起|捧|送|拿|献", ""),
        ("开心|哈哈+|笑哭", "笑"),
        ("萌萌哒|萌萌|萌", "可爱"),
    ):
        text = re.sub(aliases, key, text)
    return re.sub(r"[\W_]+", "", text.lower())


_FILLER = re.compile(
    r"表情包(?:库)?|表情图|表情库|表情|动图|贴纸|梗图|斗图|图库|库存|meme|图[片]?|"
    r"本群|这个群|群里|库里|库中|里面|现在|之前|刚才|刚刚|刚(?=学|偷|存|收录)|最近|最新|随便|任意|随[机意]|随手|"
    r"(?:你|已经|刚|曾经|自己|所|之前)?(?:学[习]?|偷|存|保存|收藏|收录)(?:会|过|来|到|好|下|了|起来|下来)*|"
    r"看一看|看下|看看|想看|想要|展示|秀秀|欣赏|一下子?|一个|一张|一枚|一种|一只|一次|一款|"
    r"帮忙|麻烦|能否|可以|能不能|可不可以|出来|出来吧|拿出|甩出|给大家|所有|全部|仅有|唯一|有的|"
    r"[请你我他咱们本汪帮把再来给上发个张枚次甩丢整求想贴传扔用调放秀拿这那种的里中也能否会有看下啊呀哦嘛吗呗吧啦呢哈哇了出就要点]"
)


def select(rows, text, scenes):
    """Return a group-local id or None. Do not substitute an unrelated sticker."""
    index = _ORDER.search(text)
    if index:
        number = _ordinal(next(value for value in index.groups() if value))
        return rows[number - 1]["id"] if 1 <= number <= len(rows) else None
    if "最后一张" in text or "最后一个" in text:
        return rows[-1]["id"] if rows else None
    words = _FILLER.sub("", text)
    if words.isdecimal():
        i = int(words)
        return rows[i - 1]["id"] if 1 <= i <= len(rows) else None
    if not words and re.search(r"最新|刚(?:刚|才)?(?:学|偷|存|收录)", text):
        return rows[0]["id"] if rows else None
    for scene in scenes:
        words = words.replace(scene, "")
    key = _simplify(words)
    if any(w in text for w in ("萌萌", "好萌", "萌系", "卡哇伊")):
        key = key.replace("可爱", "").replace("卡哇伊", "")
    scored = []
    for row in rows:
        tags = set(row["scenes"])
        score = 8 * len(scenes & tags)
        label = _simplify(row["meaning"] + "".join(row["scenes"]))
        if key:
            if key in label:
                score += 30
            elif len(key) > 1 and all(c in label for c in set(key)):
                score += 18
            elif len(key) >= 3 and any(key[i : i + 2] in label for i in range(len(key) - 1)):
                score += 10
            elif not score or any(c in key and c not in label for c in "猫狗兔熊花鼠龙鱼鸟鸭猪虎狐狼"):
                continue
        if (key or scenes) and not score:
            continue
        scored.append((score, -row["sent_count"], -(row["last_sent"] or 0), row["id"]))
    return max(scored)[-1] if scored else None


def inventory(rows):
    if not rows:
        return "本群还没收录表情包，带图叫我「小汪学这张」就行"
    examples = "、".join(f"{i}号{r['meaning'].split('，')[0][:15]}" for i, r in enumerate(rows[:3], 1))
    return f"本群有 {len(rows)} 张，{examples}" + ("…" if len(rows) > 3 else "")
