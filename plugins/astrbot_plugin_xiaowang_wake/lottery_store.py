"""Xiao Wang's local ledger. All balance, draw and cursor changes are transactional."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .private_config import METRO_DIGEST, PLATFORM, ROOM, STREAMER

PREFIX = PLATFORM + ":GroupMessage:"
COST = 1000  # hundredths of one battery, never yuan
CHECKIN_CENTI = 100  # one additional battery
CHECKIN_GIFT_IDS = frozenset({33988})  # Bilibili's 人气票 in the current catalogue
CHECKIN_MIN_LIVE_SECONDS = 2 * 60 * 60
WIN_HALF = 1  # integer half-points
BATCH = 64
PAGE_SIZE = 20
UID = re.compile(r"[1-9][0-9]{0,18}")
OPENID = re.compile(r"[a-fA-F0-9]{32}")
CONFIRMED = ("battery", "typed", "unit", "converted")
RECEIPT_FIELDS = """g.id,g.event_key,g.user_uid,g.username,g.total_battery_centi,g.battery_source,
    g.event_time,g.received_at,g.blind_name,g.gift_name,g.count,g.unit_battery_centi"""
BLIND_RESULT = "blind_result"
BLIND_PENDING = "blind_pending"
MAX_BALANCE = 10**12
SHANGHAI = ZoneInfo("Asia/Shanghai")


def checkin_day(stamp: int) -> str:
    """Return the activity day. The day boundary is 04:00 Asia/Shanghai."""
    try:
        moment = datetime.fromtimestamp(int(stamp), SHANGHAI) - timedelta(hours=4)
    except (OverflowError, OSError, TypeError, ValueError):
        moment = datetime.now(SHANGHAI) - timedelta(hours=4)
    return moment.date().isoformat()


def checkin_day_before(day: str, count: int = 1) -> str:
    return (datetime.strptime(day, "%Y-%m-%d").date() - timedelta(days=count)).isoformat()


def chance(misses):
    """Basis points before the next draw. The 51st draw is 4%, the 99th is 100%."""
    return min(10000, 200 * (1 + max(0, misses - 49)))


def points(half):
    return ("-" if half < 0 else "") + str(abs(half) // 2) + (".5" if half % 2 else "")


def batteries(centi):
    return f"{centi // 100}.{centi % 100:02d}".rstrip("0").rstrip(".")


def draw_value(row):
    """Use the receipt total for ordinary gifts, the opened value for paid boxes."""
    paid, source = row["total_battery_centi"], row["battery_source"]
    if not row["blind_name"] or source == "free" or paid == 0:
        return paid, source
    unit, quantity = row["unit_battery_centi"], row["count"]
    if (source not in CONFIRMED or type(paid) is not int or paid <= 0
            or type(unit) is not int or unit <= 0 or type(quantity) is not int or quantity <= 0
            or unit * quantity > 10**13 or row["gift_name"] == row["blind_name"]):
        return None, BLIND_PENDING
    return unit * quantity, BLIND_RESULT


def is_metro(openid):
    return bool(OPENID.fullmatch(openid)) and hmac.compare_digest(
        hashlib.sha256(openid.upper().encode("ascii")).hexdigest(), METRO_DIGEST
    )


def valid_origin(origin):
    return origin.startswith(PREFIX) and bool(OPENID.fullmatch(origin[len(PREFIX):]))


@dataclass(frozen=True)
class Actor:
    openid: str
    origin: str
    name: str = ""
    message_id: str = ""

    def __post_init__(self):
        if not OPENID.fullmatch(self.openid) or not valid_origin(self.origin):
            raise ValueError("invalid QQ group identity")
        object.__setattr__(self, "openid", self.openid.upper())


class Refused(Exception):
    """A static, user-facing explanation; never include raw platform identifiers."""


@dataclass(frozen=True)
class BindingTarget:
    """Server-only snapshot for admin actions, including same-second rebindings."""
    bili_uid: str
    openid: str
    group_umo: str
    created_at: int
    previous: int
    revision: int


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS bili_accounts (
    bili_uid TEXT PRIMARY KEY NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    points_half INTEGER NOT NULL DEFAULT 0 CHECK(points_half>=0),
    total_centi INTEGER NOT NULL DEFAULT 0 CHECK(total_centi>=0),
    remainder_centi INTEGER NOT NULL DEFAULT 0 CHECK(remainder_centi BETWEEN 0 AND 999),
    total_draws INTEGER NOT NULL DEFAULT 0,
    wins_total INTEGER NOT NULL DEFAULT 0,
    miss_streak INTEGER NOT NULL DEFAULT 0 CHECK(miss_streak BETWEEN 0 AND 98),
    last_draw_at INTEGER, last_win_at INTEGER, updated_at INTEGER NOT NULL,
    CHECK(total_draws * 1000 + remainder_centi = total_centi),
    CHECK(wins_total BETWEEN 0 AND total_draws)
);
CREATE TABLE IF NOT EXISTS bili_bindings (
    bili_uid TEXT PRIMARY KEY NOT NULL REFERENCES bili_accounts,
    openid TEXT NOT NULL UNIQUE,
    group_umo TEXT NOT NULL,
    display_name TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    after_receipt INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS binding_releases (
    id INTEGER PRIMARY KEY,
    request_key TEXT NOT NULL UNIQUE,
    bili_uid TEXT NOT NULL REFERENCES bili_accounts,
    created_at INTEGER NOT NULL,
    last_event_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS releases_by_uid ON binding_releases(bili_uid,id);
CREATE TABLE IF NOT EXISTS draw_events (
    id INTEGER PRIMARY KEY,
    event_key TEXT UNIQUE NOT NULL,
    receipt_id INTEGER NOT NULL,
    bili_uid TEXT NOT NULL,
    event_time INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    source TEXT NOT NULL,
    centi INTEGER, outcome TEXT NOT NULL,
    draws INTEGER NOT NULL DEFAULT 0,
    wins INTEGER NOT NULL DEFAULT 0,
    added_half INTEGER NOT NULL DEFAULT 0,
    balance_half INTEGER,
    misses INTEGER,
    remainder_centi INTEGER,
    notice TEXT NOT NULL DEFAULT 'none',
    notice_at INTEGER,
    CHECK(added_half=wins AND wins BETWEEN 0 AND draws)
);
CREATE INDEX IF NOT EXISTS batch_by_uid ON draw_events(bili_uid,id);
CREATE INDEX IF NOT EXISTS pending_queue ON draw_events(id) WHERE notice='pending';
CREATE INDEX IF NOT EXISTS sending_queue ON draw_events(id) WHERE notice='sending';
CREATE INDEX IF NOT EXISTS pending_box_prices ON draw_events(id)
    WHERE outcome='review' AND source='blind_pending';
CREATE TABLE IF NOT EXISTS draw_results (
    id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL REFERENCES draw_events,
    bili_uid TEXT NOT NULL REFERENCES bili_accounts,
    draw_no INTEGER NOT NULL,
    probability_bp INTEGER NOT NULL,
    roll_bp INTEGER NOT NULL CHECK(roll_bp BETWEEN 0 AND 9999),
    won INTEGER NOT NULL CHECK(won IN (0,1)),
    added_half INTEGER NOT NULL CHECK(added_half=won),
    misses_before INTEGER NOT NULL,
    misses_after INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE(bili_uid,draw_no)
);
CREATE INDEX IF NOT EXISTS wins_index ON draw_results(id) WHERE won=1;
CREATE INDEX IF NOT EXISTS draws_by_uid ON draw_results(bili_uid,id);
CREATE INDEX IF NOT EXISTS event_results ON draw_results(event_id);
CREATE TABLE IF NOT EXISTS point_adjustments (
    id INTEGER PRIMARY KEY,
    request_key TEXT NOT NULL UNIQUE,
    bili_uid TEXT NOT NULL REFERENCES bili_accounts,
    actor_digest TEXT NOT NULL,
    delta_half INTEGER NOT NULL,
    before_half INTEGER NOT NULL,
    after_half INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    CHECK(after_half = before_half + delta_half AND after_half >= 0)
);
CREATE INDEX IF NOT EXISTS adjustments_by_uid ON point_adjustments(bili_uid,id);
CREATE TABLE IF NOT EXISTS receipt_cursor (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    receipt_id INTEGER NOT NULL,
    event_key TEXT NOT NULL
);
INSERT OR IGNORE INTO receipt_cursor VALUES (1,0,'');
CREATE TABLE IF NOT EXISTS repair_cursor (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), serial INTEGER NOT NULL, event_key TEXT NOT NULL
);
INSERT OR IGNORE INTO repair_cursor VALUES (1,0,'');
CREATE TABLE IF NOT EXISTS repair_notice (
    batch TEXT NOT NULL, bili_uid TEXT NOT NULL, event_id INTEGER NOT NULL UNIQUE REFERENCES draw_events,
    draws INTEGER NOT NULL, wins INTEGER NOT NULL, added_half INTEGER NOT NULL,
    PRIMARY KEY(batch,bili_uid)
);
CREATE INDEX IF NOT EXISTS last_activity ON bili_accounts(updated_at);
-- The existing paid counters keep their battery constraint. Free draws use
-- zero-value ledger events, share the same result sequence and never invent
-- a Bilibili order. Public account totals include both kinds of draw.
CREATE INDEX IF NOT EXISTS grants_by_uid ON draw_events(bili_uid) WHERE outcome='granted';
CREATE VIEW IF NOT EXISTS lottery_account_totals AS
    SELECT a.bili_uid, a.username, a.points_half, a.total_centi, a.remainder_centi,
           a.total_draws + COALESCE(g.draws,0) AS total_draws,
           a.wins_total + COALESCE(g.wins,0) AS wins_total,
           COALESCE(g.draws,0) AS granted_draws, a.miss_streak,
           a.last_draw_at, a.last_win_at, a.updated_at
    FROM bili_accounts a LEFT JOIN (
        SELECT bili_uid,SUM(draws) AS draws,SUM(wins) AS wins FROM draw_events
        WHERE outcome='granted' GROUP BY bili_uid
    ) g USING(bili_uid);
CREATE TABLE IF NOT EXISTS checkin_days (
    bili_uid TEXT PRIMARY KEY NOT NULL REFERENCES bili_accounts,
    last_day TEXT NOT NULL,
    streak INTEGER NOT NULL CHECK(streak >= 1),
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS checkin_events (
    id INTEGER PRIMARY KEY,
    event_key TEXT UNIQUE NOT NULL,
    gift_receipt_id INTEGER NOT NULL,
    bili_uid TEXT NOT NULL REFERENCES bili_accounts,
    checkin_day TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    stream_duration INTEGER NOT NULL DEFAULT 0,
    streak INTEGER NOT NULL DEFAULT 0,
    result TEXT NOT NULL,
    notice TEXT NOT NULL DEFAULT 'none',
    notice_at INTEGER,
    UNIQUE(bili_uid, checkin_day)
);
CREATE INDEX IF NOT EXISTS checkin_notice_queue ON checkin_events(id) WHERE notice='pending';
CREATE TABLE IF NOT EXISTS checkin_cursor (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    receipt_id INTEGER NOT NULL
);
"""


class LotteryStore:
    def __init__(self, directory):
        self._box_scan = 0
        root = Path(directory)
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "bili_lottery.sqlite3"
        self.source = root.parent / "astrbot_plugin_bililive" / "gift_records.sqlite3"
        with self._db() as db:
            db.executescript(SCHEMA)
            # An interrupted HTTP call may have been accepted. Never submit it twice.
            db.execute("UPDATE draw_events SET notice='uncertain' WHERE notice='sending'")
            db.execute("UPDATE checkin_events SET notice='uncertain' WHERE notice='sending'")
        self._init_checkin_cursor()

    def _init_checkin_cursor(self):
        """Start the feature at the current source high-water mark on first install.

        Existing gifts must not be silently converted into historical check-ins.
        New receipts are still picked up immediately after the next source poll.
        """
        with self._db(True) as db:
            if db.execute("SELECT 1 FROM checkin_cursor WHERE singleton=1").fetchone():
                return
            last = 0
            if self.source.is_file():
                try:
                    with closing(self._source()) as src:
                        last = int(src.execute("SELECT COALESCE(MAX(id),0) FROM gift_records").fetchone()[0])
                except (OSError, sqlite3.Error, TypeError, ValueError):
                    last = 0
            db.execute("INSERT INTO checkin_cursor(singleton,receipt_id) VALUES(1,?)", (last,))

    @contextmanager
    def _db(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def _source(self):
        # Read only, including the live writer's uncheckpointed WAL.
        db = sqlite3.connect(self.source.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _ensure(db, uid, now):
        if not UID.fullmatch(uid):
            raise Refused("请提供有效的 B 站数字 UID")
        db.execute("INSERT OR IGNORE INTO bili_accounts(bili_uid,updated_at) VALUES(?,?)", (uid, now))

    @staticmethod
    def _account(db, uid):
        row = db.execute("SELECT * FROM lottery_account_totals WHERE bili_uid=?", (uid,)).fetchone()
        return dict(row) if row else None

    def bind(self, actor, uid):
        with self._db(True) as db:
            row = db.execute("SELECT * FROM bili_bindings WHERE openid=?", (actor.openid,)).fetchone()
            if row:
                if row["bili_uid"] != uid:
                    raise Refused("你已经绑定了另一个 B 站账号，不能自行换绑")
                return False, self._account(db, uid), row["group_umo"] == actor.origin
            if db.execute("SELECT 1 FROM bili_bindings WHERE bili_uid=?", (uid,)).fetchone():
                raise Refused("这个 B 站 UID 已被其他群友绑定，不能覆盖")
            now = int(time.time())
            self._ensure(db, uid, now)
            # Capture the source high-water mark as well as wall time. Pending receipts
            # already on disk at bind time must not generate retroactive announcements.
            last = 0
            if self.source.is_file():
                with closing(self._source()) as src:
                    last = src.execute("SELECT COALESCE(MAX(id),0) FROM gift_records").fetchone()[0]
            db.execute("INSERT INTO bili_bindings VALUES (?,?,?,?,?,?)",
                       (uid, actor.openid, actor.origin, actor.name[:48], now, last))
            return True, self._account(db, uid), True

    def mine(self, actor):
        with self._db() as db:
            row = db.execute("""SELECT a.* FROM lottery_account_totals a JOIN bili_bindings b USING(bili_uid)
                              WHERE b.openid=?""", (actor.openid,)).fetchone()
        if not row:
            raise Refused("你还没绑定，发「小汪，绑定 B站 UID 123456」把数字换成自己的 UID 就行")
        return dict(row)

    @staticmethod
    def _binding_target(db, uid):
        row = db.execute("""SELECT b.bili_uid,b.openid,b.group_umo,b.created_at,b.display_name,
                       a.username,a.points_half,COALESCE((SELECT MAX(id) FROM draw_events
                       WHERE outcome='granted' AND bili_uid=b.bili_uid),0) AS previous,
                       COALESCE((SELECT MAX(id) FROM binding_releases WHERE bili_uid=b.bili_uid),0) AS revision
                       FROM bili_bindings b JOIN bili_accounts a USING(bili_uid)
                       WHERE b.bili_uid=?""", (uid,)).fetchone()
        if not row or not valid_origin(row["group_umo"]) or not OPENID.fullmatch(row["openid"]):
            raise Refused("没有找到有效绑定，请刷新账号列表后核对")
        target = BindingTarget(uid, row["openid"], row["group_umo"], row["created_at"],
                               row["previous"], row["revision"])
        return target, row

    def prepare_grant(self, uid):
        with self._db() as db:
            target, row = self._binding_target(db, uid)
            return target, {k: row[k] for k in ("bili_uid", "username", "display_name", "points_half")}

    @staticmethod
    def _release_result(db, uid, key):
        row = db.execute("SELECT bili_uid,created_at FROM binding_releases WHERE request_key=?", (key,)).fetchone()
        if row and row["bili_uid"] != uid:
            raise Refused("确认信息与账号不符，请刷新后重试")
        return {**dict(row), "released": True} if row else None

    def release_status(self, uid, key):
        with self._db() as db:
            return self._release_result(db, uid, key)

    def unbind(self, uid, key, target, expires):
        """Unlink the verified pair only. All funds and history stay on the Bilibili UID."""
        if (not isinstance(uid, str) or not UID.fullmatch(uid) or not isinstance(key, str)
                or not re.fullmatch(r"unbind:[a-f0-9]{64}", key)):
            raise ValueError("invalid unbind")
        with self._db(True) as db:
            done = self._release_result(db, uid, key)
            if done:
                return done
            if not target or expires <= time.monotonic():
                raise Refused("确认已过期，请关闭后重新核对")
            current, _ = self._binding_target(db, uid)
            if current != target:
                raise Refused("绑定或赠送记录有变化，未解除绑定。请刷新后核对")
            # Both delivery workers must claim a pending row before contacting QQ.
            # This transaction either cancels that claim or waits for a later confirmation.
            if db.execute("""SELECT 1 FROM draw_events WHERE bili_uid=? AND notice='sending'
                    UNION ALL SELECT 1 FROM checkin_events WHERE bili_uid=? AND notice='sending'
                    LIMIT 1""", (uid, uid)).fetchone():
                raise Refused("小汪正在发送这个账号的群提醒，请稍后再试")
            now = int(time.time())
            db.execute("""UPDATE draw_events SET notice='unbound',notice_at=?
                          WHERE bili_uid=? AND notice='pending'""", (now, uid))
            db.execute("""UPDATE checkin_events SET notice='none',notice_at=?
                          WHERE bili_uid=? AND notice='pending'""", (now, uid))
            if db.execute("""DELETE FROM bili_bindings WHERE bili_uid=? AND openid=? AND group_umo=?
                          AND created_at=?""", (uid, target.openid, target.group_umo, target.created_at)).rowcount != 1:
                raise Refused("绑定已变化，请刷新后核对")
            # No OpenID or name is copied to the receipt. Its sequence makes an old
            # confirmation harmless even if the identical pair rebinds immediately.
            db.execute("""INSERT INTO binding_releases(request_key,bili_uid,created_at,last_event_id)
                       VALUES(?,?,?,(SELECT COALESCE(MAX(id),0) FROM draw_events))""", (key, uid, now))
            return self._release_result(db, uid, key)

    @staticmethod
    def _grant_result(db, uid, key):
        row = db.execute("""SELECT id,bili_uid,draws,wins,added_half,balance_half,misses,notice,created_at
                          FROM draw_events WHERE event_key=? AND source='desktop_grant'
                          AND outcome='granted' AND centi=0""", (key,)).fetchone()
        if row and row["bili_uid"] != uid:
            raise Refused("这次确认对应其他账号，请核对赠送记录")
        return dict(row) if row else None

    def grant_status(self, uid, key):
        with self._db() as db:
            return self._grant_result(db, uid, key)

    def grant(self, uid, count, key, target, expires):
        """Only the local admin page calls this. A replay can read its receipt, never reroll."""
        if (not isinstance(uid, str) or not UID.fullmatch(uid) or type(count) is not int
                or count not in (1, 10) or not re.fullmatch(r"grant:[a-f0-9]{64}", key)):
            raise ValueError("invalid grant")
        with self._db(True) as db:
            previous = self._grant_result(db, uid, key)
            if previous:
                if previous["draws"] != count:
                    raise Refused("本次赠送已按原抽数入账，请核对赠送记录")
                return previous, False
            if not target or expires <= time.monotonic():
                raise Refused("确认已过期，请重新选择赠送对象")
            current, _ = self._binding_target(db, uid)
            if current != target:
                raise Refused("绑定或赠送记录有变化，请先核对赠送记录")
            a = self._account(db, uid)
            before = db.execute("""SELECT COUNT(*),COALESCE(MAX(draw_no),0),COALESCE(SUM(won),0)
                                 FROM draw_results WHERE bili_uid=?""", (uid,)).fetchone()
            if tuple(before) != (a["total_draws"], a["total_draws"], a["wins_total"]):
                raise Refused("历史抽数需要核对，本次未赠送")
            now = int(time.time())
            event = db.execute("""INSERT INTO draw_events
                (event_key,receipt_id,bili_uid,event_time,created_at,source,centi,outcome)
                VALUES (?,0,?,?,?,'desktop_grant',0,'granted')""", (key, uid, now, now)).lastrowid
            wins, misses, last_win = self._roll_batch(db, a, event, count, now, now)
            added = wins * WIN_HALF
            balance = a["points_half"] + added
            # Paid draws, bills, battery totals and the gift cursor are deliberately untouched.
            db.execute("""UPDATE bili_accounts SET points_half=?,miss_streak=?,last_draw_at=?,
                       last_win_at=?,updated_at=? WHERE bili_uid=?""",
                       (balance, misses, max(now, a["last_draw_at"] or 0), last_win, now, uid))
            db.execute("""UPDATE draw_events SET draws=?,wins=?,added_half=?,balance_half=?,misses=?,
                       remainder_centi=?,notice='pending' WHERE id=?""",
                       (count, wins, added, balance, misses, a["remainder_centi"], event))
            return self._grant_result(db, uid, key), True

    def adjust(self, actor, *, uid="", target="", half=0):
        if not is_metro(actor.openid):
            raise Refused("只有 Metro 本人的小汪群聊账号可以调整汪汪币")
        if not actor.message_id or len(actor.message_id) > 512:
            raise Refused("这条消息缺少有效记录号，未改动余额，请重新发送")
        if type(half) is not int or not 0 < abs(half) <= MAX_BALANCE:
            raise Refused("请按 0.5 汪汪币的整数倍调整")
        if bool(uid) == bool(target):
            raise Refused("请只指定一位群友或一个 B 站 UID")
        key = hashlib.sha256((actor.origin + "\0" + actor.openid + "\0" + actor.message_id).encode()).hexdigest()
        now = int(time.time())
        with self._db(True) as db:
            if db.execute("SELECT 1 FROM point_adjustments WHERE request_key=?", (key,)).fetchone():
                raise Refused("这条调账消息已经处理过了，不会重复记账")
            if target:
                if not OPENID.fullmatch(target):
                    raise Refused("请使用 QQ 原生提及或指定 B 站 UID")
                row = db.execute("SELECT bili_uid FROM bili_bindings WHERE openid=?", (target.upper(),)).fetchone()
                if not row:
                    raise Refused("这位群友还没有绑定，请直接指定 B 站 UID")
                uid = row[0]
            self._ensure(db, uid, now)
            before = self._account(db, uid)["points_half"]
            after = before + half
            if after < 0:
                raise Refused("余额不足，没有扣除汪汪币")
            if after > MAX_BALANCE:
                raise Refused("汪汪币超出可记录范围，未改动余额")
            db.execute("UPDATE bili_accounts SET points_half=?,updated_at=? WHERE bili_uid=?", (after, now, uid))
            db.execute("""INSERT INTO point_adjustments
                       (request_key,bili_uid,actor_digest,delta_half,before_half,after_half,created_at)
                       VALUES(?,?,?,?,?,?,?)""", (key, uid, METRO_DIGEST, half, before, after, now))
            return uid, after

    def _next(self, cursor, key):
        with closing(self._source()) as src:
            src.execute("BEGIN")
            if cursor and not src.execute("SELECT 1 FROM gift_records WHERE id=? AND event_key=?",
                                           (cursor, key)).fetchone():
                cursor = 0  # source restored from backup; ledger event keys remain authoritative
            return src.execute(f"""SELECT {RECEIPT_FIELDS} FROM gift_records g
                    WHERE streamer_uid=? AND room_id=? AND id>? AND command IN ('SEND_GIFT','SEND_GIFT_V2')
                    ORDER BY id LIMIT ?""", (STREAMER, ROOM, cursor, BATCH)).fetchall()

    def _repairs(self, marker):
        # ID updates can concern an order from before the ordinary receipt cursor.
        serial,key = marker
        with closing(self._source()) as src:
            src.execute("BEGIN")
            if not src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gift_uid_updates'").fetchone():
                return []
            if serial and not src.execute("SELECT 1 FROM gift_uid_updates WHERE serial=? AND event_key=?",marker).fetchone():
                serial = 0
            return src.execute(f"""SELECT {RECEIPT_FIELDS},u.serial,u.batch
                    FROM gift_uid_updates u JOIN gift_records g USING(event_key)
                    WHERE u.serial>? AND g.streamer_uid=? AND g.room_id=?
                      AND g.command IN ('SEND_GIFT','SEND_GIFT_V2') ORDER BY u.serial LIMIT 2000""",
                    (serial,STREAMER,ROOM)).fetchall()

    def _repair_batch(self,db,fixes):
        # Same transaction as the balance, pity, receipt and idempotency cursor.
        totals = {}
        for r in fixes:
            if not UID.fullmatch(r["user_uid"]):
                continue
            old = db.execute("""SELECT id,outcome,centi,event_time,draws,wins,receipt_id,bili_uid,source
                              FROM draw_events WHERE event_key=?""",(r["event_key"],)).fetchone()
            # Uncredited v2.1 records stored the paid amount. New pending rows
            # store the opened value. Never re-price an already credited event.
            expected = r["total_battery_centi"]
            if old and old["source"] == BLIND_RESULT:
                expected = draw_value(r)[0]
            elif old and old["source"] == BLIND_PENDING:
                expected = None
            if old and (old["outcome"]!="no_uid" or old["draws"] or old["wins"] or old["bili_uid"]
                        or old["centi"]!=expected or old["event_time"]!=r["event_time"]
                        or old["receipt_id"]!=r["id"]):
                continue
            initial = r["batch"] == "initial-owner-261-v1"
            n = self._apply(db,r,repair_id=old["id"] if old else None,combined=initial)
            if initial and n:
                e = db.execute("SELECT id,wins,notice FROM draw_events WHERE event_key=?",(r["event_key"],)).fetchone()
                if e["notice"] == "merged":
                    totals_key = (r["batch"],r["user_uid"])
                    _, draws, wins = totals.get(totals_key,(None,0,0))
                    totals[totals_key] = (e["id"],draws+n,wins+e["wins"])
        for (batch,uid),(leader,draws,wins) in totals.items():
            if db.execute("""INSERT OR IGNORE INTO repair_notice(batch,bili_uid,event_id,draws,wins,added_half)
                             VALUES (?,?,?,?,?,?)""",(batch,uid,leader,draws,wins,wins*WIN_HALF)).rowcount:
                db.execute("UPDATE draw_events SET notice='pending' WHERE id=? AND notice='merged'",(leader,))
        db.execute("UPDATE repair_cursor SET serial=?,event_key=?",(fixes[-1]["serial"],fixes[-1]["event_key"]))

    def _completed_boxes(self, db):
        """Check at most one page of unresolved boxes per poll, using indexed keys."""
        waiting = db.execute("""SELECT id,receipt_id,event_key,bili_uid,event_time FROM draw_events
            WHERE outcome='review' AND source='blind_pending' AND id>? ORDER BY id LIMIT ?""",
            (self._box_scan, BATCH)).fetchall()
        self._box_scan = waiting[-1]["id"] if len(waiting) == BATCH else 0
        if not waiting:
            return []
        by_key = {old["event_key"]:old for old in waiting}
        with closing(self._source()) as src:
            rows = src.execute(f"""SELECT {RECEIPT_FIELDS} FROM gift_records g
                WHERE g.event_key IN ({','.join('?' for _ in waiting)}) AND g.streamer_uid=? AND g.room_id=?
                AND g.command IN ('SEND_GIFT','SEND_GIFT_V2') ORDER BY g.id""",(*by_key,STREAMER,ROOM))
            ready = []
            for r in rows:
                old = by_key[r["event_key"]]
                if (old["receipt_id"] == r["id"] and old["bili_uid"] == r["user_uid"]
                        and old["event_time"] == r["event_time"] and draw_value(r)[1] == BLIND_RESULT):
                    ready.append((old["id"],r))
            return ready

    def ingest(self):
        with self._db() as db:
            cursor, key = db.execute("SELECT receipt_id,event_key FROM receipt_cursor").fetchone()
            marker = tuple(db.execute("SELECT serial,event_key FROM repair_cursor").fetchone())
            completed = self._completed_boxes(db)
        rows = self._next(cursor, key)
        fixes = self._repairs(marker)
        if not rows and not fixes and not completed:
            return 0
        with self._db(True) as db:
            if tuple(db.execute("SELECT receipt_id,event_key FROM receipt_cursor").fetchone()) != (cursor, key):
                return BATCH  # another worker completed this batch
            if tuple(db.execute("SELECT serial,event_key FROM repair_cursor").fetchone()) != marker:
                return BATCH
            if fixes:
                self._repair_batch(db,fixes)
            for event_id, r in completed:
                if db.execute("""SELECT 1 FROM draw_events WHERE id=? AND event_key=? AND outcome='review'
                        AND source='blind_pending' AND centi IS NULL AND draws=0 AND wins=0 AND bili_uid=?""",
                        (event_id,r["event_key"],r["user_uid"])).fetchone():
                    self._apply(db,r,repair_id=event_id)
            if not rows:
                return BATCH if len(fixes)>=2000 else len(fixes) + len(completed)
            count = budget = 0
            for r in rows:
                if not db.execute("SELECT 1 FROM draw_events WHERE event_key=?", (r["event_key"],)).fetchone():
                    budget += self._apply(db, r)
                count += 1
                if budget >= 2000:
                    break
            db.execute("UPDATE receipt_cursor SET receipt_id=?,event_key=?", (r["id"], r["event_key"]))
        return BATCH if count < len(rows) or len(fixes)>=2000 else count

    def checkin_batch(self):
        """Read a bounded, append-only window from the private gift ledger."""
        with self._db() as db:
            cursor = int(db.execute("SELECT receipt_id FROM checkin_cursor WHERE singleton=1").fetchone()[0])
        with closing(self._source()) as src:
            rows = src.execute("""SELECT id,event_key,user_uid,username,gift_id,event_time,received_at
                FROM gift_records WHERE id>? ORDER BY id LIMIT ?""", (cursor, BATCH)).fetchall()
        return rows, (int(rows[-1]["id"]) if rows else cursor)

    def advance_checkin_cursor(self, receipt_id):
        with self._db(True) as db:
            db.execute("UPDATE checkin_cursor SET receipt_id=? WHERE singleton=1 AND receipt_id<=?",
                       (int(receipt_id), int(receipt_id)))

    @staticmethod
    def _gap_has_full_stream(last_day, current_day, sessions):
        if not last_day or not sessions:
            return False
        try:
            start = datetime.strptime(last_day, "%Y-%m-%d").date()
            end = datetime.strptime(current_day, "%Y-%m-%d").date()
        except ValueError:
            return True
        for raw_day, duration in (sessions or {}).items():
            try:
                day = datetime.strptime(str(raw_day), "%Y-%m-%d").date()
                seconds = int(duration)
            except (TypeError, ValueError):
                continue
            if start < day < end and seconds >= CHECKIN_MIN_LIVE_SECONDS:
                return True
        return False

    def process_checkin(self, gift, sessions=None):
        """Turn the first 人气票 of a Shanghai activity day into one battery.

        The source gift row is immutable and the event key makes this safe across
        restarts, source replay and repair passes. ``sessions`` maps activity-day
        strings to completed live durations in seconds.
        """
        try:
            gift_id = int(gift["gift_id"])
            uid = str(gift["user_uid"] or "")
            stamp = int(gift["event_time"])
        except (KeyError, TypeError, ValueError):
            return None
        if gift_id not in CHECKIN_GIFT_IDS or not UID.fullmatch(uid) or stamp <= 0:
            return None
        source_key = str(gift["event_key"] or "")
        if not source_key:
            return None
        day = checkin_day(stamp)
        event_key = "checkin:" + source_key
        now = int(time.time())
        with self._db(True) as db:
            if db.execute("SELECT 1 FROM checkin_events WHERE event_key=?", (event_key,)).fetchone():
                return None
            self._ensure(db, uid, now)
            current = db.execute("SELECT * FROM checkin_days WHERE bili_uid=?", (uid,)).fetchone()
            same_day = bool(current and current["last_day"] == day)
            if same_day:
                streak = int(current["streak"])
                # A user may send several popularity tickets in one day. Only
                # the first one is a check-in and the unique day row is enough
                # to make later source replays harmless.
                return {"id": 0, "bili_uid": uid, "checkin_day": day,
                        "streak": streak, "result": "duplicate", "draw_event_id": None, "wins": 0}
            else:
                streak = 1
                if current:
                    try:
                        previous = datetime.strptime(current["last_day"], "%Y-%m-%d").date()
                        today = datetime.strptime(day, "%Y-%m-%d").date()
                        gap = (today - previous).days
                    except ValueError:
                        gap = 0
                    if gap == 1 or (gap > 1 and not self._gap_has_full_stream(current["last_day"], day, sessions)):
                        streak = int(current["streak"]) + 1
                db.execute("""INSERT INTO checkin_days(bili_uid,last_day,streak,updated_at)
                    VALUES(?,?,?,?) ON CONFLICT(bili_uid) DO UPDATE SET last_day=excluded.last_day,
                    streak=excluded.streak,updated_at=excluded.updated_at""", (uid, day, streak, now))
                draw_event_id = db.execute("""INSERT INTO draw_events
                    (event_key,receipt_id,bili_uid,event_time,created_at,source,centi,outcome)
                    VALUES(?,?,?,?,?,'checkin',?,'credited')""",
                    (event_key, int(gift["id"]), uid, stamp, now, CHECKIN_CENTI)).lastrowid
                a = self._account(db, uid)
                n, rem = divmod(a["remainder_centi"] + CHECKIN_CENTI, COST)
                wins, misses, last_win = self._roll_batch(db, a, draw_event_id, n, stamp, now)
                balance = a["points_half"] + wins * WIN_HALF
                db.execute("""UPDATE bili_accounts SET username=?,points_half=?,total_centi=total_centi+?,
                    remainder_centi=?,total_draws=total_draws+?,wins_total=wins_total+?,miss_streak=?,
                    last_draw_at=?,last_win_at=?,updated_at=? WHERE bili_uid=?""",
                    (str(gift["username"] or "")[:128], balance, CHECKIN_CENTI, rem, n, wins, misses,
                     max(a["last_draw_at"] or 0, stamp) if n else a["last_draw_at"], last_win, now, uid))
                # A delayed ticket must not notify a new owner of an older receipt.
                binding = db.execute("""SELECT 1 FROM bili_bindings
                                     WHERE bili_uid=? AND after_receipt<? AND created_at<=?""",
                                     (uid, int(gift["id"]), stamp)).fetchone()
                notice = "none"
                if n:
                    notice = "pending" if binding else "unbound"
                db.execute("""UPDATE draw_events SET draws=?,wins=?,added_half=?,balance_half=?,misses=?,
                    remainder_centi=?,notice=? WHERE id=?""", (n, wins, wins * WIN_HALF, balance, misses, rem, notice, draw_event_id))
                result = "success"
            notify = "pending" if binding and result == "success" else "none"
            db.execute("""INSERT INTO checkin_events(event_key,gift_receipt_id,bili_uid,checkin_day,created_at,
                stream_duration,streak,result,notice) VALUES(?,?,?,?,?,?,?,?,?)""",
                (event_key, int(gift["id"]), uid, day, now, int((sessions or {}).get(day, 0)), streak, result, notify))
            return {
                "id": int(db.execute("SELECT id FROM checkin_events WHERE event_key=?", (event_key,)).fetchone()[0]),
                "bili_uid": uid, "checkin_day": day, "streak": streak, "result": result,
                "draw_event_id": draw_event_id, "wins": 0 if draw_event_id is None else int(db.execute(
                    "SELECT wins FROM draw_events WHERE id=?", (draw_event_id,)).fetchone()[0]),
            }

    def pending_checkin(self):
        with self._db() as db:
            row = db.execute("""SELECT e.id,e.bili_uid,e.checkin_day,e.streak,e.result,e.notice,
                b.openid,b.group_umo,b.display_name FROM checkin_events e JOIN bili_bindings b USING(bili_uid)
                WHERE e.notice='pending' ORDER BY e.id LIMIT 1""").fetchone()
            return dict(row) if row else None

    def checkin_transition(self, event_id, old, new):
        with self._db(True) as db:
            return db.execute("UPDATE checkin_events SET notice=?,notice_at=? WHERE id=? AND notice=?",
                              (new, int(time.time()), event_id, old)).rowcount == 1

    def _apply(self, db, r, *, repair_id=None, combined=False):
        now = int(time.time())
        uid = r["user_uid"]
        centi, source = draw_value(r)
        if not UID.fullmatch(uid):
            outcome = "no_uid"
        elif centi == 0:
            outcome = "free"
        elif source == BLIND_PENDING:
            outcome = "review"
        elif (source not in CONFIRMED and source != BLIND_RESULT) or type(centi) is not int or centi < 0:
            outcome = "unknown"
        elif centi > 1_000_000 * COST:
            # A corrupt receipt must not fill the system drive. Preserve it for review.
            outcome = "review"
        else:
            outcome = "credited"
        if repair_id is not None:
            receipt = repair_id
            if db.execute("""UPDATE draw_events SET bili_uid=?,source=?,centi=?,outcome=?
                WHERE id=? AND event_key=? AND draws=0 AND wins=0 AND
                ((outcome='no_uid' AND bili_uid='') OR (outcome='review' AND source='blind_pending'
                 AND centi IS NULL AND bili_uid=? AND ?='blind_result'))""",
                (uid,source,centi,outcome,receipt,r["event_key"],uid,source)).rowcount!=1:
                raise RuntimeError("receipt already processed")
        else:
            receipt = db.execute("""INSERT INTO draw_events
                (event_key,receipt_id,bili_uid,event_time,created_at,source,centi,outcome)
                VALUES(?,?,?,?,?,?,?,?)""",
                (r["event_key"], r["id"], uid, r["event_time"], now, source, centi, outcome)).lastrowid
        if outcome != "credited":
            return 0
        self._ensure(db, uid, now)
        a = self._account(db, uid)
        n, rem = divmod(a["remainder_centi"] + centi, COST)
        wins, misses, last_win = self._roll_batch(db, a, receipt, n, r["event_time"], now)
        added = wins * WIN_HALF
        balance = a["points_half"] + added
        db.execute("""UPDATE bili_accounts SET username=?,points_half=?,total_centi=total_centi+?,
            remainder_centi=?, total_draws=total_draws+?,wins_total=wins_total+?,miss_streak=?,
            last_draw_at=?,last_win_at=?,updated_at=? WHERE bili_uid=?""",
            (r["username"][:128], balance, centi, rem, n, wins, misses,
             max(a["last_draw_at"] or 0,r["event_time"]) if n else a["last_draw_at"], last_win, now, uid))
        notice = "none"
        if n:
            binding = db.execute("SELECT created_at,after_receipt FROM bili_bindings WHERE bili_uid=?",
                                 (uid,)).fetchone()
            if not binding:
                notice = "unbound"
            elif combined and not db.execute(
                "SELECT 1 FROM binding_releases WHERE bili_uid=? LIMIT 1", (uid,)
            ).fetchone():
                # The one-time historical repair can only notify the original binding.
                notice = "merged"
            elif r["id"] <= binding["after_receipt"] or min(r["received_at"], r["event_time"]) < binding["created_at"]:
                notice = "historical"
            else:
                notice = "pending"
        db.execute("""UPDATE draw_events SET draws=?,wins=?,added_half=?,balance_half=?,misses=?,
                   remainder_centi=?,notice=? WHERE id=?""",
                   (n, wins, added, balance, misses, rem, notice, receipt))
        return n

    @staticmethod
    def _roll_batch(db, account, event_id, count, event_time, now):
        """Insert the canonical sequence inside the caller's settlement transaction."""
        uid, first = account["bili_uid"], account["total_draws"]
        misses, wins, last_win = account["miss_streak"], 0, account["last_win_at"]

        def results():
            nonlocal misses, wins, last_win
            for i in range(1, count + 1):
                before = misses
                bp = chance(before)
                roll = secrets.randbelow(10000)
                won = int(roll < bp)
                if won:
                    wins += 1
                    last_win = max(last_win or 0, event_time)
                    misses = 0
                else:
                    misses += 1
                yield event_id, uid, first+i, bp, roll, won, won * WIN_HALF, before, misses, now

        if count:
            db.executemany("""INSERT INTO draw_results (event_id,bili_uid,draw_no,probability_bp,
                roll_bp,won,added_half,misses_before,misses_after,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""", results())
        return wins, misses, last_win

    def pending(self):
        with self._db() as db:
            row = db.execute("""SELECT e.id,COALESCE(r.draws,e.draws) AS draws,
                                  COALESCE(r.wins,e.wins) AS wins,COALESCE(r.added_half,e.added_half) AS added_half,
                                  r.event_id IS NOT NULL AS combined,e.outcome='granted' AS granted,e.balance_half,e.misses,
                                  b.openid,b.group_umo,b.display_name
                                  FROM draw_events e JOIN bili_bindings b USING(bili_uid)
                                  LEFT JOIN repair_notice r ON r.event_id=e.id AND r.bili_uid=e.bili_uid
                                  WHERE e.notice='pending' ORDER BY e.id LIMIT 1""").fetchone()
            return dict(row) if row else None

    def transition(self, event_id, old, new):
        with self._db(True) as db:
            return db.execute("UPDATE draw_events SET notice=?,notice_at=? WHERE id=? AND notice=?",
                              (new, int(time.time()), event_id, old)).rowcount == 1

    def card_targets(self):
        """Internal, never returned by a report."""
        groups = {}
        with self._db() as db:
            for origin, member in db.execute("SELECT group_umo,openid FROM bili_bindings"):
                if valid_origin(origin) and OPENID.fullmatch(member):
                    groups.setdefault(origin, []).append(member)
        return groups

    def _gift_details(self, db, rows):
        """Read one page of matching original receipts. Never expose order keys."""
        if not rows:
            return
        marks = ",".join("?" for _ in rows)
        keys = dict(db.execute(f"SELECT event_key,id FROM draw_events WHERE id IN ({marks})",
                               [item["id"] for item in rows]))
        by_id = {item["id"]: item for item in rows}
        try:
            with closing(self._source()) as src:
                receipts = src.execute(f"""SELECT event_key,blind_name,gift_name,count,unit_battery_centi,
                    total_battery_centi FROM gift_records WHERE streamer_uid=? AND room_id=?
                    AND event_key IN ({marks})""", (STREAMER, ROOM, *keys))
                for gift in receipts:
                    item = by_id[keys[gift["event_key"]]]
                    item.update(gift_name=gift["gift_name"], quantity=gift["count"])
                    if gift["blind_name"]:
                        item.update(blind_name=gift["blind_name"], paid_centi=gift["total_battery_centi"],
                                    opened_unit_centi=gift["unit_battery_centi"],
                                    legacy_box=item["outcome"] == "credited" and item["source"] != BLIND_RESULT)
        except (OSError, sqlite3.Error):
            # The settled amounts remain viewable even while the source is offline.
            return

    def report(self, view="accounts", page=1, query="", status="all", focus="", *, cards=None):
        # SELECT lists deliberately exclude all OpenIDs, group origins and receipt keys.
        label = "COALESCE(current_card(b.group_umo,b.openid),b.display_name)" if cards else "b.display_name"
        if view in ("grants", "checkins"):
            event = "t.id" if view == "grants" else "(SELECT id FROM draw_events WHERE event_key=t.event_key)"
            label = (f"CASE WHEN {event}<=COALESCE((SELECT last_event_id FROM binding_releases "
                     "WHERE bili_uid=t.bili_uid ORDER BY id DESC LIMIT 1),0) "
                     f"THEN '原绑定已解除' ELSE {label} END")
        views = {
            "accounts": ("", f"a.bili_uid,a.username,{label} AS display_name,b.created_at AS bound_at,"
                         "COALESCE((SELECT MAX(id) FROM binding_releases WHERE bili_uid=a.bili_uid),0) AS binding_revision,"
                         "a.points_half,a.total_centi,a.remainder_centi,a.total_draws,a.wins_total,"
                         "a.granted_draws,a.miss_streak,a.last_draw_at,a.last_win_at,"
                         "COALESCE((SELECT streak FROM checkin_days c WHERE c.bili_uid=a.bili_uid),0) AS checkin_streak,"
                         "COALESCE((SELECT last_day FROM checkin_days c WHERE c.bili_uid=a.bili_uid),'') AS checkin_last_day",
                         "a.updated_at DESC,a.bili_uid"),
            "draws": ("draw_results t JOIN draw_events e ON e.id=t.event_id", "e.outcome='granted' AS granted,t.bili_uid,t.draw_no,t.probability_bp,t.roll_bp,t.won,"
                      "t.added_half,t.misses_before,t.misses_after,t.created_at,t.event_id", "t.id DESC"),
            "wins": ("draw_results t JOIN draw_events e ON e.id=t.event_id", "e.outcome='granted' AS granted,t.bili_uid,t.draw_no,t.probability_bp,t.roll_bp,t.added_half,"
                     "t.misses_before,t.created_at,t.event_id", "t.id DESC"),
            "gifts": ("draw_events t", "t.id,t.bili_uid,t.event_time,t.draws,t.wins,t.added_half,"
                      "t.centi,t.remainder_centi,t.outcome,t.notice,t.source,t.balance_half", "t.id DESC"),
            "grants": ("draw_events t", f"t.id,t.bili_uid,{label} AS display_name,t.created_at,t.draws,t.wins,"
                       "t.added_half,t.balance_half,t.misses,t.notice", "t.id DESC"),
            "adjustments": ("point_adjustments t", "t.bili_uid,t.before_half,t.delta_half,t.after_half,"
                            "t.created_at", "t.id DESC"),
            "checkins": ("checkin_events t", f"t.id,t.bili_uid,{label} AS display_name,t.checkin_day,"
                         "t.streak,t.result,t.stream_duration,t.created_at", "t.id DESC"),
        }
        if (view not in views or status not in ("all", "bound", "unbound") or type(page) is not int
                or not 1 <= page <= 1_000_000 or len(query) > 80 or (focus and not UID.fullmatch(focus))):
            raise ValueError("invalid report request")
        src, fields, order = views[view]
        tables = " FROM " + (src + " LEFT JOIN bili_accounts a ON a.bili_uid=t.bili_uid" if src else "lottery_account_totals a")
        tables += " LEFT JOIN bili_bindings b ON b.bili_uid=a.bili_uid"
        clauses, args = [], []
        if view == "wins":
            clauses.append("t.won=1")
        if view == "gifts":
            clauses.append("t.outcome<>'granted'")
        if view == "grants":
            clauses.append("t.outcome='granted'")
        if focus:
            clauses.append("a.bili_uid=?")
            args.append(focus)
        if query:
            clauses.append("(instr(a.bili_uid,?) OR instr(lower(a.username),lower(?)) OR "
                           f"instr(lower({label}),lower(?)))")
            args.extend([query] * 3)
        if status != "all":
            clauses.append("b.bili_uid IS " + ("NOT NULL" if status == "bound" else "NULL"))
        if clauses:
            tables += " WHERE " + " AND ".join(clauses)
        with self._db() as db:
            if cards:
                db.create_function("current_card", 2, lambda origin, member: cards.get((origin, member)))
            db.execute("BEGIN")
            summary = dict(db.execute("""SELECT COUNT(*) AS accounts,COUNT(b.bili_uid) AS bound,
                    COALESCE(SUM(total_draws),0) AS draws,COALESCE(SUM(wins_total),0) AS wins,
                    COALESCE(SUM(points_half),0) AS half,COALESCE(SUM(total_centi),0) AS centi,
                    COALESCE(SUM(granted_draws),0) AS granted_draws
                    FROM lottery_account_totals a LEFT JOIN bili_bindings b USING(bili_uid)""").fetchone())
            summary.update(db.execute("""SELECT COUNT(CASE WHEN outcome IN ('unknown','no_uid','review') THEN 1 END) AS skipped,
                    COUNT(CASE WHEN outcome='no_uid' THEN 1 END) AS missing_uid,
                    COALESCE(SUM(CASE WHEN outcome='no_uid' THEN centi ELSE 0 END),0) AS missing_centi,
                    COUNT(CASE WHEN notice IN ('pending','sending') THEN 1 END) AS pending,
                    COUNT(CASE WHEN notice IN ('uncertain','failed') THEN 1 END) AS failed,
                    MAX(created_at) AS last_event FROM draw_events""").fetchone())
            total = db.execute("SELECT COUNT(*)" + tables, args).fetchone()[0]
            rows = [dict(r) for r in db.execute("SELECT " + fields + tables + " ORDER BY " + order +
                                                " LIMIT ? OFFSET ?", [*args, PAGE_SIZE, (page-1)*PAGE_SIZE])]
            if view == "gifts":
                self._gift_details(db, rows)
        if view == "accounts":
            for item in rows:
                item["next_percent"] = chance(item["miss_streak"]) // 100
        return {"summary": summary, "rows": rows, "total": total, "page": page,
                "page_size": PAGE_SIZE, "view": view}
