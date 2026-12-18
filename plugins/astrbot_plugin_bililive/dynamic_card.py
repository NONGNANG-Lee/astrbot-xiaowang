"""小汪的无配图动态。只排版 B 站返回的文字，不访问网络或落盘。"""

import io
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path


WIDTH, MARGIN = 1080, 64
INNER = WIDTH - MARGIN * 2
MAX_BODY_HEIGHT = 3700
INK, TEAL = "#182C3C", "#006D76"
BEIJING = timezone(timedelta(hours=8))


def _font(size, bold=False):
    from PIL import ImageFont

    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for path in (
        fonts / ("msyhbd.ttc" if bold else "msyh.ttc"),
        fonts / "msyh.ttc", fonts / "simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ):
        if Path(path).is_file():
            return ImageFont.truetype(str(path), size)
    raise OSError("找不到中文字体")


def _clip(text, font, width):
    if font.getlength(text) <= width:
        return text
    while text and font.getlength(text + "…") > width:
        text = text[:-1]
    return text + "…"


def _wrap(text, font, width):
    """优先保留完整英文单词、时刻和标点，不让超长单词溢出画布。"""
    line = ""
    for token in re.findall(r"[a-zA-Z0-9_]+(?::[0-9]+)?|.", text):
        for part in ([token] if len(token) < 24 and font.getlength(token) <= width else token):
            if line and font.getlength(line + part) > width:
                keep = part in "，。！？：、；）】》」”’" or line[-1] in "（【《「“‘"
                carry = keep and len(line) > 1 and font.getlength(line[-1] + part) <= width
                cut = len(line) - 1 if carry else len(line)
                yield line[:cut].rstrip()
                line = line[cut:]
            line = (line + part).lstrip()
    if line:
        yield line


def render(parsed):
    """返回单张 PNG。过长或 B 站仅提供摘要时标明节选，原帖链接由消息附带。"""
    from PIL import Image, ImageDraw

    raw = parsed["text"].strip()
    truncated = len(raw) > 4096 or bool(parsed.get("has_more"))
    paragraphs = raw[:4096].replace("\t", " ").splitlines()
    title = (parsed.get("title") or "").strip()
    if not title and len(paragraphs) > 1 and len(paragraphs[0]) <= 40:
        title = paragraphs[0].strip()
    if title and paragraphs[0].strip() == title:
        paragraphs.pop(0)

    heading, body, label = _font(52, True), _font(42), _font(42, True)
    author, meta = _font(37, True), _font(31)
    y = 164
    lines = []
    if title:
        for line in _wrap(title[:80], heading, INNER):
            lines.append((MARGIN, y, line, heading, INK))
            y += 76
        y += 16
    gap = 0
    for paragraph in paragraphs:
        paragraph = paragraph.strip()
        if not paragraph:
            gap = 24
            continue
        section = len(paragraph) <= 18 and paragraph.endswith(("：", ":"))
        bullet = paragraph.startswith(("◆", "●", "•")) and len(paragraph) > 1
        y += gap
        gap = 10
        font, color = (label, TEAL) if section else (body, INK)
        indent = 52 if bullet else 0
        if bullet:
            lines.append((MARGIN, y + 9, paragraph[0], body, TEAL))
            paragraph = paragraph[1:].lstrip()
        for line in _wrap(paragraph, font, INNER - indent):
            if y > MAX_BODY_HEIGHT:
                truncated = True
                break
            lines.append((MARGIN + indent, y, line, font, color))
            y += 65
        if y > MAX_BODY_HEIGHT:
            truncated = True
            break
    if truncated:
        lines.append((MARGIN, y + 8, "…  更多内容请查看原动态", meta, TEAL))
        y += 64

    im = Image.new("RGB", (WIDTH, y + 132), "#FFFFFF")
    draw = ImageDraw.Draw(im)
    draw.rectangle((0, 0, WIDTH, 117), fill=INK)
    draw.rectangle((0, 0, 13, 117), fill="#30D4C0")
    source = _clip((parsed.get("uname") or "B 站")[:64], author, 480)
    draw.text((MARGIN, 56), source, fill="white", font=author, anchor="lm")
    if parsed.get("pub_ts"):
        stamp = datetime.fromtimestamp(parsed["pub_ts"], BEIJING).strftime("%Y.%m.%d  %H:%M")
        draw.text((WIDTH - MARGIN, 56), stamp + " 北京时间", font=meta, fill="#D4E5EA", anchor="rm")
    for x, top, text, font, color in lines:
        draw.text((x, top), text, fill=color, font=font, anchor="lt")
    draw.line((MARGIN, y + 20, WIDTH - MARGIN, y + 20), fill="#D5E2E8", width=2)
    draw.text((MARGIN, y + 74), "来源  B 站动态", fill="#50687B", font=meta, anchor="lm")
    draw.text((WIDTH - MARGIN, y + 74), "小汪排版", fill=TEAL, font=meta, anchor="rm")
    buffer = io.BytesIO()
    im.save(buffer, format="PNG")
    return buffer.getvalue()
