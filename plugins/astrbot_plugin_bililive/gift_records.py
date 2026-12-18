"""Local Bilibili gift ledger. One row per delivery, never per combo animation."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .gift_v2 import unpack


def _number(value, upper=2**63 - 1):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value.strip()):
        value = int(value)
    return value if type(value) is int and 0 <= value <= upper else None


def _pick(data, *keys):
    return next((data[k] for k in keys if data.get(k) not in ("", None)), None)


def _text(value, limit=128):
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value[:limit] if c.isprintable()).strip()


def _obj(value):
    return value if isinstance(value, dict) else {}


def _identity(*values):
    blob = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def _id(*values):
    for v in values:
        if type(v) in (str, int):
            key = _text(str(v), 256)
            if key not in ("", "0", "-1", "null"):
                return key
    return ""


# 1 电池 = 100 个内部金额单位。全程用整数保存到 0.01 电池。
# The web gift catalogue and SEND_GIFT_V2 still use "gold" and total_coin.
# The platform total is always the reconciliation amount. For a blind box the
# delivered item's unit value is separate and is used only by the draw ledger.
BATTERY_TYPES = {"battery", "batteries", "electricity", "电池"}
MAX_CENTI = 10**13


def _centi(value):
    if type(value) not in (int, str, float):
        return None
    m = re.fullmatch(r"([0-9]{1,12})(?:\.([0-9]{1,2})0*)?", str(value).strip())
    if not m:
        return None
    return _number(int(m[1]) * 100 + int((m[2] or "").ljust(2, "0")), MAX_CENTI)


def blind_origin(data, title):
    """An empty protobuf Blind message is also present on ordinary gifts."""
    meta = _obj(data.get("blind_gift")) or _obj(data.get("blindGift"))
    name = (_text(_pick(meta, "original_gift_name", "originalGiftName"))
            or _text(_pick(data, "original_gift_name", "blind_gift_name")))
    if name:
        return name
    if (_number(_pick(meta, "original_gift_id", "originalGiftId"))
            or _number(_pick(meta, "original_gift_price", "originalGiftPrice"))
            or _number(data.get("blind_price"))
            or data.get("is_blind_gift") in (1, "1", True)
            or data.get("blind_gift") in (1, "1", True)
            or data.get("action") in ("爆出", "开出")
            or title.endswith("盲盒")):
        return title if title.endswith("盲盒") else "盲盒"
    return ""


def _opened_unit(data, currency, gift_id, title, box):
    """Read only the delivered item's price, never the box cost or order total."""
    meta = _obj(data.get("blind_gift")) or _obj(data.get("blindGift"))
    original_id = _number(_pick(meta, "original_gift_id", "originalGiftId"))
    if (title == box or title.endswith("盲盒") or (original_id and original_id == gift_id)
            or (not title and not (original_id and gift_id))):
        return None
    raw = _pick(data, "price", "unit_price", "gift_price")
    if raw is not None and currency in ("gold", "battery"):
        unit = _number(raw, 10**10) if currency == "gold" else _centi(raw)
    else:
        # A payment envelope can contain the box's unit cost. Only an item
        # or its own gift_info may supply an explicit battery denomination.
        keys = ("unit_battery", "unit_battery_num", "unit_price_battery",
                "unitBattery", "price_battery", "battery_price")
        value = _pick(data, *keys)
        if value is None:
            value = _pick(_obj(data.get("gift_info")), *keys)
        unit = _centi(value)
    return unit if unit and unit <= MAX_CENTI else None


def _battery(data, count, currency, raw_total, unit, combo):
    """Distinguish a confirmed zero, an unknown value, and a paid receipt."""
    if combo:
        return None, None, "combo"
    if currency == "silver" or data.get("is_free") in (1, "1", True):
        return 0, 0, "free"
    sources = [data, *(_obj(data.get(k)) for k in ("battery_info", "payment", "pay_info", "gift_info"))]

    def find(keys):
        for key in keys:
            for src in sources:
                v = _pick(src, key)
                if v is not None:
                    return v

    raw = find(("total_battery", "total_battery_num", "total_price_battery", "totalBattery",
                "totalBatteryNum", "battery_total", "pay_battery", "battery_num", "battery"))
    each = find(("unit_battery", "unit_battery_num", "unit_price_battery", "unitBattery",
                 "price_battery", "battery_price"))
    if isinstance(raw, dict):
        each = _pick(raw, "unit", "unit_price") if each is None else each
        raw = _pick(raw, "total", "amount", "num", "total_battery") if raw else None
    unit_centi = _centi(each)
    if raw is not None:
        total = _centi(raw)
        return unit_centi, total, "battery" if total is not None else "invalid"
    if currency == "battery" and raw_total not in (None, ""):
        total = _centi(raw_total)
        return unit_centi if each is not None else _centi(unit), total, "typed" if total is not None else "invalid"
    if currency == "gold" and raw_total not in (None, ""):
        total = _number(raw_total, MAX_CENTI)
        return unit_centi if each is not None else unit, total, "converted" if total is not None else "invalid"
    if each is not None:
        if unit_centi is not None and unit_centi * count <= MAX_CENTI:
            return unit_centi, unit_centi * count, "unit"
        return None, None, "invalid"
    return None, None, "unknown"


@dataclass(frozen=True, slots=True)
class Gift:
    event_key: str
    streamer_uid: str
    streamer_name: str
    room_id: int
    user_uid: str
    username: str
    gift_id: int
    gift_name: str
    count: int
    unit_price_coin: int | None
    total_coin: int | None
    coin_type: str
    amount_source: str
    event_time: int
    time_source: str
    received_at: int
    command: str
    key_source: str
    combo_key: str
    blind_name: str
    unit_battery_centi: int | None
    total_battery_centi: int | None
    battery_source: str

    @property
    def amount_yuan(self):
        if self.total_battery_centi is not None:
            return self.total_battery_centi / 1000
        if self.coin_type == "silver":
            return 0.0
        if self.coin_type == "gold" and self.total_coin is not None:
            return self.total_coin / 1000
        return None


def _parse(command, data, streamer_uid, room_id, streamer_name, now):
    room = _number(room_id)
    streamer = _number(streamer_uid)
    if not room or not streamer or not data:
        return None
    for key, expected in (("roomid", room), ("room_id", room), ("ruid", streamer)):
        if key in data and data[key] not in (None, "", 0, "0") and _number(data[key]) != expected:
            return None
    sender = _obj(data.get("sender_uinfo"))
    uid = _number(sender.get("uid")) or _number(data.get("uid"))
    name = _text(_obj(sender.get("base")).get("name")) or _text(_pick(data, "uname", "username"))
    gift_id = _number(_pick(data, "giftId", "gift_id")) or 0
    gift_name = _text(_pick(data, "giftName", "gift_name"))
    combo = command == "COMBO_SEND"
    qty = _pick(data, "combo_num", "batch_combo_num", "num") if combo else _pick(data, "num", "gift_num")
    count = _number(qty, 10**7)
    if not count or not (gift_id or gift_name) or not (uid or name or _id(data.get("tid"), data.get("order_id"))):
        return None
    stamp = _number(_pick(data, "timestamp", "ts", "send_time")) or 0
    when = stamp
    while when >= 10**12:
        when //= 1000
    if when and not now - 86400 <= when <= now + 120:
        return None
    currency = _text(_pick(data, "coin_type", "currency", "currency_type")).lower()
    if currency in BATTERY_TYPES:
        currency = "battery"
    elif currency not in ("gold", "silver"):
        currency = "unknown"
    blind = _obj(data.get("blind_gift")) or _obj(data.get("blindGift"))
    blind_name = blind_origin(data, gift_name)
    unit = _number(_pick(data, "price", "unit_price", "gift_price"), 10**10)
    raw_total = _pick(data, "combo_total_coin", "total_coin") if combo else data.get("total_coin")
    battery = _battery(data, count, currency, raw_total, unit, combo)
    if blind_name and not combo:
        opened = _opened_unit(data, currency, gift_id, gift_name, blind_name)
        battery = opened, battery[1], battery[2]
    total = _number(raw_total, 10**13)
    source = "reported" if total is not None else "unknown"
    if raw_total in (None, "") and not combo:
        discount = _number(data.get("discount_price"), 10**10)
        estimate = _number(blind.get("original_gift_price"), 10**10) if blind_name else (
            discount if discount is not None and discount > 0 else unit)
        if estimate and estimate * count <= 10**13:
            total, source = estimate * count, "estimated"
    if currency == "silver":
        source = "silver"
    elif currency != "gold":
        source = "unknown"
    if battery[2] == "free" and currency != "silver":
        source = "free"
    elif battery[2] in ("battery", "typed", "unit"):
        source = "battery"
    if combo:
        source = "combo"
    combo_id = _id(data.get("batch_combo_id"), _obj(data.get("batch_combo_send")).get("batch_combo_id"),
                   data.get("combo_id"), _obj(data.get("combo_send")).get("combo_id"))
    actor = str(uid) if uid else name
    stream = (streamer, room, actor, gift_id or gift_name)
    combo_key = _identity(*stream, combo_id) if combo_id else ""
    tid = _id(data.get("tid"), data.get("order_id"), data.get("transaction_id"))
    rnd = _id(data.get("rnd"))
    step = _number(_obj(data.get("batch_combo_send")).get("batch_combo_num")) or (
        _number(_obj(data.get("combo_send")).get("combo_num")) or _number(data.get("combo_num")))
    # Legacy and V2 copies of the same order must resolve to the same key.
    if tid:
        key, strategy = _identity(streamer, room, "order", tid, gift_id or gift_name), "order"
    elif rnd:
        key, strategy = _identity(*stream, "rnd", rnd, when, count, step), "rnd"
    else:
        key = _identity(*stream, "fallback", stamp or now, count, battery[1] if battery[1] is not None else total, combo_key, step)
        strategy = "fingerprint"
    return Gift(
        key, str(streamer), _text(streamer_name) or "主播", room, str(uid or ""), name or "匿名观众",
        gift_id, gift_name or "未命名礼物", count, unit, total, currency, source, when or now,
        "platform" if when else "received", now, command, strategy, combo_key, blind_name,
        *battery,
    )


def parse_all(doc, streamer_uid, room_id, streamer_name, now=None):
    now = int(time.time() if now is None else now)
    if not isinstance(doc, dict):
        return []
    command = str(doc.get("cmd", "")).partition(":")[0]
    data = _obj(doc.get("data"))
    if command in ("SEND_GIFT", "COMBO_SEND"):
        items = [data]
    elif command == "SEND_GIFT_V2":
        items = unpack(data)
    else:
        return []
    gifts, seen = [], Counter()
    for item in items:
        gift = _parse(command, item, streamer_uid, room_id, streamer_name, now)
        if gift:
            # Identical items can be present twice in a single batch.
            seen[gift.event_key] += 1
            if seen[gift.event_key] > 1 and gift.key_source != "order":
                gift = replace(gift, event_key=_identity(gift.event_key, seen[gift.event_key]))
            gifts.append(gift)
    return gifts


def parse(doc, streamer_uid, room_id, streamer_name, now=None):
    items = parse_all(doc, streamer_uid, room_id, streamer_name, now)
    return items[0] if items else None


class GiftRecords:
    """Use short-lived connections on worker threads and integer coin arithmetic."""

    def __init__(self, directory):
        self.path = Path(directory) / "gift_records.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._db()) as db, db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS gift_records (
                    id INTEGER PRIMARY KEY,
                    event_key TEXT NOT NULL UNIQUE,
                    streamer_uid TEXT NOT NULL,
                    streamer_name TEXT NOT NULL,
                    room_id INTEGER NOT NULL,
                    user_uid TEXT NOT NULL,
                    username TEXT NOT NULL,
                    gift_id INTEGER NOT NULL,
                    gift_name TEXT NOT NULL,
                    count INTEGER NOT NULL CHECK(count>0),
                    unit_price_coin INTEGER, total_coin INTEGER,
                    coin_type TEXT NOT NULL, amount_source TEXT NOT NULL,
                    event_time INTEGER NOT NULL, time_source TEXT NOT NULL, received_at INTEGER NOT NULL,
                    command TEXT NOT NULL CHECK(command IN ('SEND_GIFT','SEND_GIFT_V2')),
                    key_source TEXT NOT NULL, combo_key TEXT NOT NULL, blind_name TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS gift_user_time ON gift_records(streamer_uid,user_uid,event_time);
                CREATE INDEX IF NOT EXISTS gift_stream_time ON gift_records(streamer_uid,event_time);
                CREATE INDEX IF NOT EXISTS gift_stream_id ON gift_records(streamer_uid,room_id,id);
                CREATE TABLE IF NOT EXISTS gift_uid_updates (
                    serial INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_key TEXT NOT NULL UNIQUE, how TEXT NOT NULL,
                    batch TEXT NOT NULL DEFAULT '', resolved_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS gift_owner_slot ON gift_records
                    (room_id,streamer_uid,event_time,gift_id,count);
                CREATE TABLE IF NOT EXISTS gift_late_orders (
                    observed_key TEXT PRIMARY KEY, canonical_key TEXT NOT NULL UNIQUE
                );
                CREATE INDEX IF NOT EXISTS gift_combos ON gift_records(combo_key) WHERE combo_key<>'';
                CREATE TABLE IF NOT EXISTS gift_combos_seen (
                    combo_key TEXT PRIMARY KEY, streamer_uid TEXT NOT NULL,
                    room_id INTEGER NOT NULL, user_uid TEXT NOT NULL, username TEXT NOT NULL,
                    gift_id INTEGER NOT NULL, gift_name TEXT NOT NULL, count INTEGER NOT NULL,
                    total_coin INTEGER, event_time INTEGER NOT NULL, received_at INTEGER NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            cols = {r["name"] for r in db.execute("PRAGMA table_info(gift_records)")}
            for key, kind in (("unit_battery_centi", "INTEGER"), ("total_battery_centi", "INTEGER"),
                              ("battery_source", "TEXT NOT NULL DEFAULT 'unknown'")):
                if key not in cols:
                    db.execute(f"ALTER TABLE gift_records ADD COLUMN {key} {kind}")
            if "battery_source" not in cols:
                db.execute("""UPDATE gift_records SET unit_battery_centi=unit_price_coin,
                    total_battery_centi=total_coin,battery_source='converted'
                    WHERE coin_type='gold' AND amount_source='reported' AND total_coin>=0""")
                db.execute("""UPDATE gift_records SET total_battery_centi=0,battery_source='free'
                    WHERE coin_type='silver'""")

    def _db(self):
        db = sqlite3.connect(self.path, timeout=2)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _complete_box(db, key, gift):
        # Only fill a missing item price. The original debit, owner and order
        # stay immutable, and a later replay can never change a known price.
        if (not gift.blind_name or not gift.user_uid or not gift.gift_id or
                not gift.unit_battery_centi or not gift.total_battery_centi
                or gift.time_source != "platform"):
            return
        db.execute("""UPDATE gift_records SET unit_battery_centi=?,unit_price_coin=?,blind_name=?
            WHERE event_key=? AND user_uid=? AND streamer_uid=? AND room_id=?
            AND time_source='platform' AND event_time=? AND gift_id=? AND gift_name=?
            AND count=? AND total_battery_centi=? AND unit_battery_centi IS NULL
            AND blind_name IN (?, '盲盒', '疑似盲盒')""",
            (gift.unit_battery_centi,gift.unit_price_coin,gift.blind_name,key,gift.user_uid,
             gift.streamer_uid,gift.room_id,gift.event_time,gift.gift_id,gift.gift_name,
             gift.count,gift.total_battery_centi,gift.blind_name))

    def record_batch(self, gifts):
        saved = duplicates = combos = 0
        with closing(self._db()) as db, db:
            for gift in gifts:
                row = asdict(gift)
                if gift.command == "COMBO_SEND":
                    # Cumulative combo displays may trail, precede or repeat a SEND_GIFT.
                    # Preserve only the highest snapshot per combo, never as another payment.
                    row["combo_key"] = gift.combo_key or gift.event_key
                    db.execute("""
                        INSERT INTO gift_combos_seen VALUES
                        (:combo_key,:streamer_uid,:room_id,:user_uid,:username,:gift_id,:gift_name,
                         :count,:total_coin,:event_time,:received_at)
                        ON CONFLICT(combo_key) DO UPDATE SET
                          count=excluded.count, total_coin=excluded.total_coin,
                          event_time=excluded.event_time,received_at=excluded.received_at
                        WHERE excluded.count>gift_combos_seen.count""", row)
                    combos += 1
                    continue
                if gift.key_source in ("order", "rnd", "fingerprint"):
                    # An authenticated copy of the SAME order can supply a formerly
                    # missing UID. Never replace a known owner, even on a replay.
                    if gift.key_source == "order" and gift.user_uid and db.execute("""UPDATE gift_records SET user_uid=?,username=?
                        WHERE event_key=? AND user_uid='' AND key_source='order' AND streamer_uid=?
                        AND room_id=? AND event_time=? AND gift_id=? AND count=? AND total_battery_centi IS ?""",
                        (gift.user_uid,gift.username,gift.event_key,gift.streamer_uid,gift.room_id,
                         gift.event_time,gift.gift_id,gift.count,gift.total_battery_centi)).rowcount:
                        db.execute("""INSERT OR IGNORE INTO gift_uid_updates(event_key,how,resolved_at)
                                      VALUES(?, 'same_order', ?)""",(gift.event_key,int(time.time())))
                    late = db.execute("SELECT canonical_key FROM gift_late_orders WHERE observed_key=?", (gift.event_key,)).fetchone()
                    if late:
                        self._complete_box(db, late[0], gift)
                        duplicates += 1
                        continue
                    if (gift.user_uid and gift.time_source == 'platform' and
                            not db.execute("SELECT 1 FROM gift_records WHERE event_key=?", (gift.event_key,)).fetchone()):
                        replacement = db.execute("""SELECT event_key FROM gift_records g
                            WHERE key_source='owner_report' AND streamer_uid=? AND room_id=?
                            AND event_time=? AND gift_id=? AND count=? AND total_battery_centi=? AND user_uid=?
                            AND NOT EXISTS(SELECT 1 FROM gift_late_orders a WHERE a.canonical_key=g.event_key)
                            ORDER BY g.id LIMIT 1""", (gift.streamer_uid,gift.room_id,gift.event_time,
                            gift.gift_id,gift.count,gift.total_battery_centi,gift.user_uid)).fetchone()
                        if replacement:
                            db.execute("INSERT INTO gift_late_orders VALUES(?,?)",(gift.event_key,replacement[0]))
                            self._complete_box(db, replacement[0], gift)
                            duplicates += 1
                            continue
                cur = db.execute("""
                    INSERT INTO gift_records
                    (event_key,streamer_uid,streamer_name,room_id,user_uid,username,gift_id,gift_name,
                     count,unit_price_coin,total_coin,coin_type,amount_source,event_time,time_source,
                     received_at,command,key_source,combo_key,blind_name,
                     unit_battery_centi,total_battery_centi,battery_source)
                    VALUES (:event_key,:streamer_uid,:streamer_name,:room_id,:user_uid,:username,
                     :gift_id,:gift_name,:count,:unit_price_coin,:total_coin,:coin_type,:amount_source,
                     :event_time,:time_source,:received_at,:command,:key_source,:combo_key,:blind_name,
                     :unit_battery_centi,:total_battery_centi,:battery_source)
                    ON CONFLICT(event_key) DO NOTHING""", row)
                saved += cur.rowcount
                duplicates += 1 - cur.rowcount
                if not cur.rowcount and gift.key_source == "order":
                    self._complete_box(db, gift.event_key, gift)
        return saved, duplicates, combos

    def record(self, gift):
        return bool(self.record_batch([gift])[0])

    @staticmethod
    def _where(streamer_uid=None, user_uid=None, since=None, until=None):
        clauses, args = [], []
        for name, value in (("streamer_uid", streamer_uid), ("user_uid", user_uid)):
            if value is not None:
                clauses.append(name + "=?")
                args.append(str(value))
        if since is not None:
            clauses.append("event_time>=?")
            args.append(int(since))
        if until is not None:
            clauses.append("event_time<?")
            args.append(int(until))
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), args

    def report(self, *, limit=20, offset=0, **filters):
        where, args = self._where(**filters)
        with closing(self._db()) as db, db:
            db.execute("BEGIN")
            summary = dict(db.execute("""
                SELECT COUNT(*) AS records, COUNT(DISTINCT NULLIF(user_uid,'')) AS users,
                  COALESCE(SUM(count),0) AS quantity, COUNT(CASE WHEN user_uid='' THEN 1 END) AS missing_uid,
                  COALESCE(SUM(CASE WHEN user_uid='' THEN total_battery_centi ELSE 0 END),0) AS missing_centi,
                  COUNT(CASE WHEN event_key IN (SELECT event_key FROM gift_uid_updates) THEN 1 END) AS recovered,
                  COALESCE(SUM(CASE WHEN amount_source='reported' THEN total_coin END),0) AS total_coin,
                  COALESCE(SUM(CASE WHEN amount_source='estimated' THEN total_coin END),0) AS estimated_coin,
                  COALESCE(SUM(total_battery_centi),0) AS total_battery_centi,
                  COUNT(CASE WHEN total_battery_centi IS NULL AND amount_source<>'estimated' THEN 1 END) AS unknown,
                  COUNT(CASE WHEN amount_source='silver' THEN 1 END) AS silver,
                  COUNT(CASE WHEN battery_source='free' THEN 1 END) AS free,
                  MAX(event_time) AS last_event
                  FROM gift_records""" + where, args).fetchone())
            rows = db.execute(
                "SELECT * FROM gift_records" + where + " ORDER BY event_time DESC,id DESC LIMIT ? OFFSET ?",
                [*args, min(1000, max(0, int(limit))), max(0, int(offset))]).fetchall()
        summary["total_yuan"] = summary["total_battery_centi"] / 1000
        return {"rows": [dict(row) for row in rows], "summary": summary}

    def query(self, *, limit=100, **filters):
        return self.report(limit=limit, **filters)["rows"]

    def summary(self, **filters):
        return self.report(limit=0, **filters)["summary"]
