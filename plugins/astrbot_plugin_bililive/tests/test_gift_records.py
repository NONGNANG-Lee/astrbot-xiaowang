"""Offline gift, accounting, persistence, and WebSocket wire tests."""
from __future__ import annotations

import base64
import json
import sqlite3
import sys
import tempfile
import unittest
import zlib
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_bililive.gift_records import GiftRecords, parse, parse_all
from astrbot_plugin_bililive.guard_events import HEADER, brotli, decode, packet, purchase

NOW, ROOM, ANCHOR = 1797515663, 12345, "4567"


def msg(**fields):
    return {"cmd": "SEND_GIFT", "data": {
        "uid": 9988, "uname": "观众一", "giftId": 1, "giftName": "星星", "num": 2, "price": 1000,
        "total_coin": 2000, "coin_type": "gold", "timestamp": NOW, "tid": "order-1", **fields}}


def receipt(**fields):
    return parse(msg(**fields), ANCHOR, ROOM, "主播一", NOW)


def v2():
    # Independently constructed wire bytes, no generated code or live account required.
    def number(n):
        return bytes([n]) if n < 128 else bytes([(n & 127) | 128]) + number(n >> 7)

    def pack(*pairs):
        raw = b""
        for idx, value in pairs:
            if type(value) is int:
                raw += number(idx * 8) + number(value)
            else:
                value = value.encode() if isinstance(value, str) else value
                raw += number(idx * 8 + 2) + number(len(value)) + value
        return raw
    first = pack((1, 1), (2, "星星"), (3, 2), (5, 1000), (7, 2000), (8, "gold"), (9, "order-1"), (10, NOW))
    second = pack((1, 8), (2, "心心"), (3, 1), (5, 100), (7, 0), (8, "silver"), (9, "order-2"), (10, NOW))
    data = pack((1, 9988), (2, "观众一"), (10, first), (10, second), (64, "ignored"))
    return {"cmd": "SEND_GIFT_V2", "data": {"pb": base64.b64encode(data).decode()}}


class GiftTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = GiftRecords(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_legacy_and_identity(self):
        gift = receipt(roomid=ROOM, ruid=ANCHOR, sender_uinfo={"uid": "333", "base": {"name": "反馈者"}})
        self.assertEqual((gift.user_uid, gift.username), ("333", "反馈者"))
        self.assertEqual((gift.gift_name, gift.count, gift.unit_price_coin, gift.total_coin), ("星星", 2, 1000, 2000))
        self.assertTrue(self.store.record(gift))
        self.assertFalse(GiftRecords(self.tmp.name).record(gift))
        row, = self.store.query()
        self.assertEqual((row["streamer_uid"], row["room_id"], row["event_time"], row["received_at"]),
                         (ANCHOR, ROOM, NOW, NOW))
        self.assertEqual(row["streamer_name"], "主播一")
        self.assertNotIn("order-1", str(row))

    def test_independent_v2_and_cross_format_dedupe(self):
        gifts = parse_all(v2(), ANCHOR, ROOM, "主播一", NOW)
        self.assertEqual([(g.username, g.gift_name, g.count) for g in gifts],
                         [("观众一", "星星", 2), ("观众一", "心心", 1)])
        self.assertEqual(self.store.record_batch([receipt(), *gifts, *gifts]), (2, 3, 0))
        self.assertEqual(self.store.summary()["total_coin"], 2000)

    def test_silver_zero_unknown_discount_and_blind(self):
        cases = [
            ({"coin_type": "silver"}, 0, "silver"),
            ({"total_coin": 0}, 0, "reported"),
            ({"coin_type": ""}, None, "unknown"),
            ({"total_coin": None}, 2, "estimated"),
            ({"total_coin": None, "discount_price": 700}, 1.4, "estimated"),
            ({"total_coin": None, "price": None}, None, "unknown"),
            ({"total_coin": 1357}, 1.357, "reported"),
            ({"total_coin": None, "blind_gift": {"original_gift_price": 500, "original_gift_name": "盲盒"}}, 1, "estimated"),
            ({"total_coin": 300, "blind_gift": {"original_gift_price": 500, "original_gift_name": "盲盒"}}, .3, "reported"),
        ]
        for i, (fields, amount, source) in enumerate(cases):
            gift = receipt(**fields, tid=f"pay-{i}")
            self.assertEqual(gift.amount_yuan, amount)
            self.assertEqual(gift.amount_source, source)
            self.assertTrue(self.store.record(gift))
        s = self.store.summary()
        self.assertEqual((s["total_coin"], s["estimated_coin"], s["unknown"], s["silver"]), (1657, 4400, 2, 1))

    def test_invalid_room_time_data(self):
        for fields in [{"roomid":ROOM+1}, {"room_id":ROOM+1,"roomid":ROOM}, {"ruid":654}, {"num": False},
                       {"num":0}, {"num":-1}, {"num":10**22}, {"num":"1.25"},
                       {"giftName":None,"giftId":0}, {"timestamp":NOW+121}, {"timestamp":NOW-90000}]:
            self.assertIsNone(receipt(**fields), fields)
        self.assertEqual(receipt(timestamp=NOW*1000).event_time, NOW)
        self.assertEqual(receipt(timestamp=None).time_source, "received")
        self.assertIsNone(parse({"cmd":"SEND_GIFT","data":{"x":1}}, ANCHOR, ROOM, "", NOW))
        self.assertEqual(receipt(uid=0,uname="").username, "匿名观众")
        self.assertEqual(receipt(uid=0,uname="某**人").user_uid, "")
        self.assertEqual(receipt(uid=0,uname="某**人").username, "某**人")

    def test_combo_snapshot_does_not_add_revenue(self):
        def combo(n):
            doc = msg(num=None, batch_combo_id="series", combo_num=n, combo_total_coin=n*1000)
            doc["cmd"] = "COMBO_SEND"
            return parse(doc, ANCHOR, ROOM, "主播一", NOW)
        self.store.record_batch([combo(1), receipt(batch_combo_id="series"), combo(2), combo(1)])
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("SELECT count,total_coin FROM gift_combos_seen").fetchall(), [(2,2000)])
        self.assertEqual(self.store.summary()["total_coin"], 2000)
        self.assertEqual(self.store.summary()["records"], 1)

    def test_record_boundaries(self):
        self.store.record_batch([receipt(tid=f"{x}",uid=x%3+1,timestamp=NOW-(x%3)) for x in range(1, 1201)])
        self.assertEqual(self.store.summary()["records"],1200)
        self.assertEqual(self.store.summary()["users"],3)
        self.assertEqual(self.store.summary()["total_coin"],2400000)
        self.assertEqual(self.store.summary(streamer_uid=ANCHOR,user_uid="2")["records"],400)
        self.assertEqual(self.store.summary(since=NOW-1,until=NOW)["records"],400)
        self.assertEqual(self.store.query(streamer_uid="1234567"),[])
        self.assertEqual(len(self.store.query(limit=20,offset=1199)),1)

    def test_same_time_different_orders(self):
        self.assertEqual(self.store.record_batch([receipt(tid="one"),receipt(tid="two"),receipt(tid="one")]),(2,1,0))
        a,b=receipt(tid=0,rnd="x"),receipt(tid=0,rnd="y")
        self.assertEqual(self.store.record_batch([a,b,a]),(2,1,0))
        self.assertEqual(self.store.record_batch([receipt(tid="",combo_num=1),receipt(tid="",combo_num=2)]),(2,0,0))

    def test_wire_frames_and_original_guard(self):
        guard = {"cmd": "GUARD_BUY", "data":{"uid":1234, "username":"会员", "guard_level":3, "start_time":NOW, "num":1}}
        docs = [msg(), v2(), {"cmd":"COMBO_SEND","data":{"combo_num":2}}, guard]
        raw = b"".join(packet(5, json.dumps(doc).encode()) for doc in docs + [{"cmd":"DANMU_MSG"}])
        self.assertEqual(decode(raw), [(5, d) for d in docs])
        codecs = [(2,zlib.compress)] + ([(3,brotli.compress)] if brotli else [])
        for version, compress in codecs:
            body = compress(raw)
            frame = HEADER.pack(16+len(body),16,version,5,1)+body
            self.assertEqual(decode(frame), [(5,d) for d in docs])
        self.assertIsNone(purchase(msg(), ROOM, "", NOW))
        self.assertEqual(purchase(guard, ROOM, "", NOW).level, "舰长")
        self.assertEqual(parse_all(guard, ANCHOR, ROOM, "", NOW), [])


if __name__ == "__main__":
    unittest.main()
