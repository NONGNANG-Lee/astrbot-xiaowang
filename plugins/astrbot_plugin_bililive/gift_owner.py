"""Verify platform receipts against this streamer's read-only Bilibili income list.

Never infer an ID from a nickname. The official table has no order ID, so only
a stable, unambiguous multiset can be used for identity repair. A complete
page set is required before counting missing copies. No other streamers.
"""
from __future__ import annotations

import asyncio
import time
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import aiohttp

from . import gift_identity as identity
from .gift_identity import OWNER, ROOM, OWNER_NAME
from .gift_records import _identity, _number, _obj, _text, blind_origin

TZ = timezone(timedelta(hours=8))
REPORT = "https://api.live.bilibili.com/xlive/revenue/v1/giftStream/getReceivedGiftStreamList"
PAGE = 20
MAX_PAGES = 80
INTERVAL = 180
SETTLE = 120
HISTORICAL = "initial-owner-v1"


class NotReady(Exception):
    """Fixed status keys only. No request or account data in diagnostics."""


@dataclass(frozen=True,slots=True)
class Receipt:
    stamp: int
    gift: int
    count: int
    paid: int
    uid: str
    name: str
    title: str
    blind_name: str = ""

    @property
    def slot(self):
        return self.stamp, self.gift, self.count, self.paid


def day(stamp):
    return datetime.fromtimestamp(stamp,TZ).strftime("%Y-%m-%d")


def normalize(row, date):
    """Only positively priced, unambiguous gifts on the authorized date."""
    if not isinstance(row,dict):
        raise NotReady("format")
    gold = _number(row.get("gold"), 10**13)
    if gold == 0 or _number(row.get("silver")):
        return None
    if gold is None:
        raise NotReady("format")
    try:
        stamp = int(datetime.strptime(row["time"],"%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp())
    except (TypeError,KeyError,ValueError):
        raise NotReady("format") from None
    if day(stamp) != date:
        raise NotReady("date")
    info = _obj(row.get("uinfo"))
    uid = _number(row.get("uid"))
    other = _number(info.get("uid"))
    if not uid or (other and other != uid):
        raise NotReady("ambiguous")
    for field, expected in (("room_id", ROOM), ("roomid", ROOM), ("ruid", int(OWNER))):
        if row.get(field) not in (None, "", 0, "0") and _number(row[field]) != expected:
            raise NotReady("scope")
    count = _number(row.get("gift_num"), 10**7)
    gift = _number(row.get("gift_id"))
    title = _text(row.get("gift_name"))
    if not (gift and count and title):
        # The income page can also contain non-gift revenue.
        return None
    name = _text(row.get("uname")) or _text(_obj(info.get("base")).get("name"))
    return Receipt(stamp,gift,count,gold,str(uid),name,title,blind_origin(row, title))


async def fetch_day(client, session, date, start, end):
    """Read only the minimal subset. Never retain photos, medals or the full API result."""
    async def page(index):
        params = dict(page_num=index,page_size=PAGE,coin_type=0,gift_id="",begin_time=date,uname="")
        heads = {**identity.HEAD, "Origin":"https://link.bilibili.com",
                 "Referer":"https://link.bilibili.com/p/center/index", "Cookie":identity.cookie(session)}
        async with client.get(REPORT,params=params,headers=heads,allow_redirects=False) as resp:
            if resp.status != 200:
                raise NotReady("network")
            body = await resp.json()
        if body.get("code") == -101:
            raise NotReady("expired")
        if body.get("code") != 0:
            raise NotReady("network")
        data = _obj(body.get("data"))
        total = _number(data.get("total"))
        rows = data.get("list") or []
        if total is None or not isinstance(rows,list) or len(rows) != min(PAGE,max(0,total-(index-1)*PAGE)):
            raise NotReady("incomplete")
        return total, rows

    index, reported, output, last = 1, None, [], None
    while True:
        total, rows = await page(index)
        if reported is not None and reported != total:
            raise NotReady("changing")
        reported = total
        for row in rows:
            item = normalize(row,date)
            if item is None:
                continue
            if last is not None and item.stamp > last:
                raise NotReady("ordering")
            last = item.stamp
            if start <= item.stamp <= end:
                output.append(item)
        if index*PAGE >= total or (last is not None and last < start):
            return output
        if index >= MAX_PAGES:
            raise NotReady("incomplete")
        await asyncio.sleep(.55)
        index += 1


async def download(directory, start, end):
    if start > end or end - start > 86400 * 3:
        raise NotReady("date")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12),
                                     cookie_jar=aiohttp.DummyCookieJar()) as client:
        mode, session = await identity.owner_session(directory,client)
        if mode != "owner":
            raise NotReady(mode)
        result = []
        moment = datetime.fromtimestamp(start,TZ).date()
        while moment <= datetime.fromtimestamp(end,TZ).date():
            result.extend(await fetch_day(client,session,moment.isoformat(),start,end))
            moment += timedelta(days=1)
    return result


def _mark(db,key,method,batch,now):
    db.execute("""INSERT INTO gift_uid_updates(event_key,how,batch,resolved_at)
                  VALUES(?,?,?,?)""",(key,method,batch,now))


def reconcile(store, rows, start, end, *, fill_gaps=False, batch="", now=None):
    """All edits in one transaction. Existing UID, amount, timestamps and event keys are immutable."""
    now = int(time.time()) if now is None else now
    if end > now-SETTLE or start > end or batch not in ("",HISTORICAL):
        raise ValueError("invalid reconciliation bounds")
    report = defaultdict(list)
    for item in rows:
        if not isinstance(item,Receipt) or not (start <= item.stamp <= end and _number(item.uid)
            and item.gift > 0 and item.count > 0 and 0 < item.paid <= 10**13):
            raise ValueError("invalid receipt")
        report[item.slot].append(item)
    changes = dict(matched=0,restored=0,ambiguous=0,checked=len(rows))
    with closing(store._db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        local = defaultdict(list)
        peers = defaultdict(set)
        unknown_time = set()
        blind = defaultdict(set)
        for row in db.execute("""SELECT id,event_key,event_time,user_uid,gift_id,count,total_battery_centi,
                             time_source,blind_name,battery_source FROM gift_records WHERE streamer_uid=? AND room_id=?
                             AND event_time BETWEEN ? AND ? ORDER BY event_time,id""",(OWNER,ROOM,start-3,end+3)):
            key = (row["event_time"],row["gift_id"],row["count"],row["total_battery_centi"])
            local[key].append(row)
            peers[key[:2]].add(key)
            if row["time_source"] != "platform":
                unknown_time.add(key[1])
            if row["blind_name"]:
                blind[key[0]].add(key)
        # The order of receipts matters for the user's pity counter.
        for slot, received in sorted(report.items()):
            t, gift, quantity, centi = slot
            existing = local[slot]
            available = Counter(i.uid for i in received)
            by_id = {i.uid:i for i in received}
            missing = []
            conflict = False
            for row in existing:
                if row["time_source"]!="platform" or row["battery_source"] not in ("battery","typed","unit","converted"):
                    conflict = True
                if row["user_uid"]:
                    available[row["user_uid"]] -= 1
                else:
                    missing.append(row)
            if (conflict or any(v<0 for v in available.values()) or
                    len(existing)>len(received) or len({(item.title, item.blind_name) for item in received})!=1):
                changes["ambiguous"] += len(missing) or 1
                continue
            owners = [u for u,n in available.items() if n>0]
            if not owners:
                continue
            if len(owners)!=1:
                changes["ambiguous"] += len(missing) or 1
                continue
            uid = owners[0]
            item = by_id[uid]
            for record in missing:
                if not db.execute("""UPDATE gift_records SET user_uid=?,username=CASE WHEN ?<>'' THEN ? ELSE username END
                        WHERE id=? AND event_key=? AND user_uid=''""",
                        (uid,item.name,item.name,record["id"],record["event_key"])).rowcount:
                    raise RuntimeError("changed during repair")
                _mark(db,record["event_key"],"owner_uid",batch,now)
                changes["matched"] += 1
            if not fill_gaps or len(existing)==len(received):
                continue
            # Never create a second payment for a time-skewed, bundled, blind or
            # differently-priced local receipt. Identity and quantity must reconcile.
            if (gift in unknown_time or peers[(t,gift)]-{slot} or
                any(len(local[other])>len(report.get(other,())) for seconds in range(-2,3)
                    for other in blind[t+seconds]) or
                any(len(local[other])>len(report.get(other,())) for seconds in (-2,-1,1,2)
                    for other in peers[(t+seconds,gift)])):
                changes["ambiguous"] += 1
                continue
            # An income-only row reports the amount paid, not the opened value.
            # A known box delivery with the same gift and cost is a review signal
            # only. Never borrow a past item's unit price for a new draw.
            box = item.blind_name
            if not box and db.execute("""SELECT 1 FROM gift_records WHERE streamer_uid=? AND room_id=?
                    AND gift_id=? AND gift_name=? AND blind_name<>'' AND count=? AND total_battery_centi=?
                    AND unit_battery_centi * count <> total_battery_centi LIMIT 1""",
                    (OWNER, ROOM, gift, item.title, quantity, centi)).fetchone():
                box = "疑似盲盒"
            for index in range(len(existing), len(received)):
                key = _identity(OWNER,ROOM,"owner_report",t,gift,quantity,centi,uid,index)
                unit = centi//quantity if not box and centi%quantity==0 else None
                db.execute("""INSERT INTO gift_records
                 (event_key,streamer_uid,streamer_name,room_id,user_uid,username,gift_id,gift_name,
                  count,unit_price_coin,total_coin,coin_type,amount_source,event_time,time_source,
                  received_at,command,key_source,combo_key,blind_name,
                  unit_battery_centi,total_battery_centi,battery_source)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,'gold','reported',?,'platform',?,'SEND_GIFT_V2',
                     'owner_report','',?,?,?,'converted')""",
                  (key,OWNER,OWNER_NAME or "本机主播",ROOM,uid,item.name,gift,item.title,quantity,
                   unit,centi,t,now,box,unit,centi))
                _mark(db,key,"owner_gap",batch,now)
                changes["restored"] += 1
    return changes


def window(store, now, active=False, enabled_at=None):
    end = now - SETTLE
    with closing(store._db()) as db:
        first, missing, last = db.execute("""SELECT MIN(event_time),
            MIN(CASE WHEN user_uid='' AND total_battery_centi>0 AND event_time>=? THEN event_time END),MAX(event_time)
            FROM gift_records WHERE streamer_uid=? AND room_id=?""",(now-172800,OWNER,ROOM)).fetchone()
    if not first:
        start = max(enabled_at or now,now-1200)
        return (start,end) if active and start<=end else None
    start = max(first,now-172800,min(missing or now,now-1200))
    return (start,end) if start<=end and (active or (missing and missing<=end) or last>=now-1200) else None


def importing(store):
    # An explicit initial import coalesces notifications. A crashed importer
    # must never permanently disable ordinary reconciliation.
    try:
        age = time.time() - store.path.with_name("owner-import.pending").stat().st_mtime
        return -5 <= age < 600
    except FileNotFoundError:
        return False


class OwnerSync:
    def __init__(self,plugin):
        self.plugin = plugin
        self.status = "idle"
        self.stamp = 0
        self.corrected = 0
        self.ambiguous = 0
        self.running = None
        self.enabled_at = int(time.time())

    def start(self):
        if self.running is None or self.running.done():
            self.running = asyncio.create_task(self.run(),name="bili-gift-owner-sync")

    async def close(self):
        if self.running:
            self.running.cancel()
            await asyncio.gather(self.running,return_exceptions=True)
            self.running=None

    async def run(self):
        await asyncio.sleep(28)
        while True:
            try:
                if (OWNER in self.plugin.gift_monitor_uids() and self.plugin.gift_records and
                    identity.revision(self.plugin.data_dir)):
                    store = self.plugin.gift_records
                    if importing(store):
                        await asyncio.sleep(5)
                        continue
                    # Check even when the socket missed every gift in a live interval.
                    active = not self.stamp or getattr(self.plugin,"live_status_cache",{}).get(OWNER)==1
                    bounds = await asyncio.to_thread(window,store,int(time.time()),active,self.enabled_at)
                    if bounds:
                        data = await download(self.plugin.data_dir,*bounds)
                        # A new page can shift a moving feed. Two equal snapshots
                        # are mandatory before filling gaps, even if the count matches.
                        if data:
                            await asyncio.sleep(3)
                            second = await download(self.plugin.data_dir,*bounds)
                            if Counter(data)!=Counter(second):
                                raise NotReady("changing")
                            if importing(store) or not identity.revision(self.plugin.data_dir) or OWNER not in self.plugin.gift_monitor_uids():
                                raise NotReady("guest")
                            stats = await asyncio.to_thread(reconcile,store,data,*bounds,fill_gaps=True)
                            self.corrected += stats["matched"]+stats["restored"]
                            self.ambiguous = stats["ambiguous"]
                        self.stamp=int(time.time())
                        self.status="checked"
                else:
                    self.status="guest"
            except NotReady as exc:
                self.status=str(exc)
            except Exception:
                self.status="retry"
            await asyncio.sleep(INTERVAL)
