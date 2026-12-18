"""Bilibili live guard purchase protocol and data minimisation, independent of AstrBot."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import struct
import unicodedata
import zlib
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

try:
    import brotli

    # Bound output even for a single hostile compressed frame. Older versions
    # without this parameter can negotiate the zlib protocol instead.
    brotli.Decompressor().process(b"", 128)
except (ImportError, TypeError, AttributeError):
    brotli = None

VERSION = 3 if brotli is not None else 2
HEADER = struct.Struct(">IHHII")
MAX_EXPANDED = 6 * 1024 * 1024
LEVELS = {1: "总督", 2: "提督", 3: "舰长"}
COMMANDS = ("GUARD_BUY", "USER_TOAST_MSG", "USER_TOAST_MSG_V2")
GIFT_COMMANDS = ("SEND_GIFT", "SEND_GIFT_V2", "COMBO_SEND")
TEMPLATE = "⚓ {username} 在 {uname} 的直播间{action}啦（{level}），谢谢支持汪～"


def packet(op: int, payload: bytes) -> bytes:
    return HEADER.pack(HEADER.size + len(payload), HEADER.size, 1, op, 1) + payload


def _expand(version, payload, limit):
    if limit <= 0:
        raise ValueError("expansion limit")
    if version == 2:
        decoder = zlib.decompressobj()
        chunk = decoder.decompress(payload, limit + 1)
        if not decoder.eof or len(chunk) > limit:
            raise ValueError("invalid zlib payload")
        return chunk
    if version == 3 and brotli is not None:
        decoder = brotli.Decompressor()
        try:
            chunk = decoder.process(payload, limit + 1)
        except brotli.error as exc:
            raise ValueError("invalid brotli payload") from exc
        if not decoder.is_finished() or len(chunk) > limit:
            raise ValueError("brotli expansion limit")
        return chunk
    raise ValueError("unexpected codec")


def decode(data: bytes):
    """Yield just authentication, heartbeat, gift and guard events from a binary WS frame."""
    events = []
    budget = MAX_EXPANDED
    packets = 0

    def unpack(blob, depth):
        nonlocal packets, budget
        pos = 0
        while pos < len(blob):
            if len(blob) - pos < HEADER.size or packets >= 4096:
                raise ValueError("invalid packet header")
            size, start, ver, op, _seq = HEADER.unpack_from(blob, pos)
            if not HEADER.size <= start <= size <= len(blob) - pos:
                raise ValueError("invalid packet size")
            packets += 1
            body = blob[pos + start : pos + size]
            pos += size
            if op == 3:
                events.append((3, None))
                continue
            if op not in (5, 8):
                continue
            if ver in (2, 3):
                if depth >= 2:
                    raise ValueError("nested compression")
                plain = _expand(ver, body, budget)
                budget -= len(plain)
                unpack(plain, depth + 1)
                continue
            if ver not in (0, 1) or len(body) > 384 * 1024:
                continue
            if op == 5 and not any(
                marker in body
                for marker in (
                    b'"GUARD_BUY',
                    b'"USER_TOAST_MSG',
                    b'"SEND_GIFT',
                    b'"COMBO_SEND',
                )
            ):
                continue
            try:
                doc = json.loads(body.rstrip(b"\0"))
            except (ValueError, RecursionError):
                continue
            if not isinstance(doc, dict):
                continue
            if op == 8:
                events.append((8, doc.get("code")))
            elif str(doc.get("cmd") or "").partition(":")[0] in (*COMMANDS, *GIFT_COMMANDS):
                events.append((5, doc))

    unpack(data, 0)
    return events


def _obj(data):
    return data if isinstance(data, dict) else {}


def _int(value):
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if 0 < value < 10**20 else 0
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        return int(value)
    return 0


def clean_name(raw: str, default: str) -> str:
    if not isinstance(raw, str):
        return default
    # Plain text only. Do not embed markup, control characters, links or mentions.
    name = "".join(
        c
        for c in unicodedata.normalize("NFKC", raw)
        if unicodedata.category(c) not in {"Cc", "Cs", "Cf", "Zl", "Zp"}
    )
    name = re.sub(r"[<>{}\[\]@#\\|]", "", name).strip()[:36]
    if not name or re.search(r"(?i)https?[:/]|www\.|\b\w+\.(?:com|cn|net|org|xyz)\b|\d{11,}", name):
        return default
    return name


def _action(text, username, uname):
    if not isinstance(text, str):
        return "上舰"
    text = re.sub(r"<%.*?%>", "", text[:512])
    for name in (username, uname):
        if name:
            text = text.replace(name, "")
    if re.search(r"(?:自动|连续)续(?:费|订|期|舰)", text):
        return "自动续舰"
    if re.search(r"续(?:费|订|期|舰|购|开|约|航)", text):
        return "续舰"
    if re.search(r"首(?:次|度|回)(?:开通|购买|上舰|加入)", text):
        return "首次上舰"
    return "上舰"


def digest(*values):
    return hashlib.blake2s("\0".join(str(x) for x in values).encode(), digest_size=16).hexdigest()


def valid_days(value):
    n = _int(value)
    return n if 0 < n <= 10000 else 0


def _reported_days(data, guard, raw_user, host):
    # A purchase length, a start/end interval and a fan medal are not tenure.
    for field in (guard, data):
        days = valid_days(field.get("accompany_days"))
        if days:
            return days
    text = data.get("toast_msg")
    if not isinstance(text, str):
        return 0
    text = re.sub(r"<%.*?%>", "", text[:512])
    for name in (raw_user, host):
        if isinstance(name, str) and name:
            text = text.replace(name, "")
    text = re.sub(r"\s+", "", text)
    # Accept the server's explicit day counter only. Do not parse gifts of extra days.
    match = re.search(r"(?:累计陪伴|已陪伴|今天是(?:TA|ta|他|她)?陪伴)(?:了)?(?:主播|你|您)?(?:的)?(?:第)?([0-9]{1,5})天", text)
    return valid_days(match[1]) if match else 0


@dataclass(frozen=True)
class Purchase:
    user: str
    actor: str
    level: str
    action: str
    count: int
    when: int
    command: str
    identifiable: bool
    accompany_days: int = 0

    @property
    def accompany(self):
        return f"已陪伴{self.accompany_days}天" if valid_days(self.accompany_days) else ""

    @property
    def priority(self):
        return (self.action != "上舰", self.user != "一位观众", self.command.endswith("_V2"))

    def same_purchase(self, other):
        if self.actor == other.actor:
            return abs(self.when - other.when) <= 3
        # A public toast can have a masked name or no uid. Only pair it with
        # a matching purchase of a different format, in the same room/second.
        # Two distinct user IDs are never merged because of their nicknames.
        if (
            self.identifiable
            and other.identifiable
            or self.command == other.command
            or self.level != other.level
            or self.when != other.when
        ):
            return False
        if self.user == other.user:
            return True
        for name, other_name in ((self.user, other.user), (other.user, self.user)):
            if "*" in name and name.strip("*") and other_name != "一位观众":
                parts = re.split(r"\*+", name)
                if (
                    len(parts) == 2
                    and len(other_name) >= len(parts[0]) + len(parts[1])
                    and other_name.startswith(parts[0])
                    and other_name.endswith(parts[1])
                ):
                    return True
        return False

    def merge(self, other):
        # Prefer the more detailed platform notification, but keep a masked
        # name masked even if another format reveals more of it.
        main = max((self, other), key=lambda e: e.priority)
        key = self if self.identifiable else other
        name = next((n for n in (self.user, other.user) if "*" in n), main.user)
        if name == "一位观众":
            name = next((n for n in (self.user, other.user) if n != "一位观众"), name)
        return Purchase(
            name,
            key.actor,
            main.level,
            main.action,
            main.count,
            key.when,
            main.command,
            key.identifiable,
            main.accompany_days or self.accompany_days or other.accompany_days,
        )


def purchase(doc: dict, room_id: int, uname: str, now: int) -> Purchase | None:
    cmd = str(doc.get("cmd") or "").partition(":")[0]
    if cmd not in COMMANDS:
        return None
    data = _obj(doc.get("data"))
    guard = _obj(data.get("guard_info"))
    sender = _obj(data.get("sender_uinfo"))
    pay = _obj(data.get("pay_info"))
    option = _obj(data.get("option"))
    if not data or _int(option.get("source", data.get("source"))) == 2:
        return None  # bonus days accompanying a paid purchase
    for key in ("roomid", "room_id"):
        if _int(data.get(key)) not in (0, room_id):
            return None
    level = _int(guard.get("guard_level") or data.get("guard_level"))
    if level not in LEVELS:
        return None
    uid = _int(sender.get("uid") or data.get("uid"))
    raw = _obj(sender.get("base")).get("name") or data.get("username") or data.get("uname")
    username = clean_name(raw, "一位观众")
    when = _int(
        data.get("timestamp") or data.get("ts") or guard.get("start_time") or data.get("start_time")
    )
    if when > 10**12:
        when //= 1000
    if when and not (now - 600 <= when <= now + 120):
        return None
    num = _int(pay.get("num") or data.get("num")) or 1
    if not uid and not raw and not when:
        return None
    # Timestamp and room are separate: merge the two message formats even if
    # the platform time differs by a second. Masked names stay masked.
    return Purchase(
        username,
        digest(room_id, "uid" if uid else "name", uid or username, level),
        LEVELS[level],
        _action(data.get("toast_msg"), username, uname),
        min(num, 999),
        when or now,
        cmd,
        bool(uid),
        _reported_days(data, guard, raw, uname),
    )


class Receipts:
    """Reserve a delivery before I/O so retries and hot reloads do not double-post.
    Only one-way hashes and times are persisted. No usernames, user IDs or chat records.
    """

    def __init__(self, directory):
        self.path = Path(directory) / "guard_receipts.sqlite3"

    def claim(self, target, event, now):
        key = digest(target, event.actor)
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS receipts (key TEXT, ts INTEGER, recorded INTEGER, PRIMARY KEY(key,ts))"
            )
            db.execute("DELETE FROM receipts WHERE recorded < ?", (now - 172800,))
            if db.execute(
                "SELECT 1 FROM receipts WHERE key=? AND ts BETWEEN ? AND ?",
                (key, event.when - 3, event.when + 3),
            ).fetchone():
                return False
            db.execute("INSERT INTO receipts VALUES(?,?,?)", (key, event.when, now))
            return True
