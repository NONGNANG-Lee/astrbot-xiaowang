"""Minimal wire schema for the Bilibili web SEND_GIFT_V2 batch payload.

Field numbers cross-checked with the public blivedm protocol definitions
(https://github.com/xfgryujk/blivedm/blob/master/blivedm/models/pb.py).
Only receipt fields are decoded. Unknown fields stay local to the parser.
"""
from __future__ import annotations

import base64
from functools import lru_cache


@lru_cache(maxsize=1)
def schema():
    # Keep the schema local to this plugin, including across AstrBot hot reloads.
    from google.protobuf import descriptor_pb2 as proto, descriptor_pool, message_factory

    spec = proto.FileDescriptorProto(name="live_gifts.proto", package="live_gifts", syntax="proto2")
    field = proto.FieldDescriptorProto
    number, text = field.TYPE_UINT64, field.TYPE_STRING

    def message(name, fields):
        msg = spec.message_type.add(name=name)
        for tag, key, kind in fields:
            f = msg.field.add(name=key, number=tag, label=field.LABEL_OPTIONAL)
            if isinstance(kind, str):
                f.type, f.type_name = field.TYPE_MESSAGE, ".live_gifts." + kind
                if key == "gift_list":
                    f.label = field.LABEL_REPEATED
            else:
                f.type = kind

    message("Blind", [(3, "original_gift_name", text), (6, "original_gift_price", number)])
    message("Item", [
        (1, "gift_id", number), (2, "gift_name", text), (3, "num", number),
        (5, "price", number), (7, "total_coin", number), (8, "coin_type", text),
        (9, "tid", text), (10, "timestamp", number), (12, "rnd", text),
        (18, "action", text),
    ])
    message("Batch", [
        (1, "uid", number), (2, "uname", text), (9, "blind_gift", "Blind"),
        (10, "gift_list", "Item"),
    ])
    pool = descriptor_pool.DescriptorPool()
    pool.Add(spec)
    return message_factory.GetMessageClass(pool.FindMessageTypeByName("live_gifts.Batch"))


def unpack(data):
    payload = data.get("pb")
    if not payload and isinstance(data.get("gift_list"), list):
        items = data["gift_list"]
        if not 1 <= len(items) <= 2048:
            raise ValueError("invalid gift batch")
        # Some relays expose already decoded items. Never copy one outer payment
        # to every item, nor allow an item to redirect the room being recorded.
        room = {k: data[k] for k in ("roomid", "room_id", "ruid") if k in data}
        common = {k: data[k] for k in ("sender_uinfo", "uid", "uname", "is_blind_gift",
                                      "blind_gift_name", "blind_price", "original_gift_name",
                                      "timestamp", "coin_type", "is_free") if k in data}
        outer = data.get("blind_gift") or data.get("blindGift")
        for item in items:
            if isinstance(item, dict) and all(k not in item or str(item[k]) == str(v)
                                              for k, v in room.items()):
                result = {**common, **item, **room}
                result["blind_gift"] = item.get("blind_gift") or item.get("blindGift") or outer
                yield result
        return
    if not isinstance(payload, str) or not 1 <= len(payload) <= 384 * 1024:
        raise ValueError("missing gift batch")
    blob = base64.b64decode(payload + "=" * (-len(payload) % 4), validate=True)
    batch = schema().FromString(blob)
    if not 1 <= len(batch.gift_list) <= 2048:
        raise ValueError("invalid gift batch")
    base = {key: data[key] for key in ("roomid", "room_id", "ruid", "sender_uinfo", "is_free") if key in data}
    if len(batch.gift_list) == 1:
        for field in ("total_battery", "total_battery_num", "total_price_battery", "battery_num",
                      "battery", "battery_info", "payment", "pay_info", "unit_battery", "price_battery"):
            if field in data:
                base[field] = data[field]
    # V2 batches can arrive with the canonical ID only in the authenticated
    # envelope. Neither the receiving anchor nor a masked nickname is an ID.
    base.update(uid=batch.uid or data.get("uid"), uname=batch.uname or data.get("uname"))
    blind = data.get("blind_gift") or data.get("blindGift")
    if batch.blind_gift.original_gift_name or batch.blind_gift.original_gift_price:
        blind = {field.name: value for field, value in batch.blind_gift.ListFields() if value}
    base["blind_gift"] = blind
    for k in ("is_blind_gift", "blind_gift_name", "blind_price", "original_gift_name"):
        if k in data:
            base[k] = data[k]
    for item in batch.gift_list:
        # Explicit zero totals are meaningful. Do not synthesize missing fields.
        yield {**base, **{field.name: value for field, value in item.ListFields()}}
