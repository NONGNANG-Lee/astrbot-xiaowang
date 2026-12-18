"""Group-local SQLite sticker library with sampling, deduplication and cooldowns."""

from __future__ import annotations

import json
import random
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .meme_images import Artwork, Candidate, Label, similar

DAY = 86400
WINDOW = DAY * 14
MAX_STICKERS = 100
MAX_STORAGE_BYTES = 48 * 1024 * 1024

# Each sticker id belongs to exactly one group. Both listing and reserving
# use the same open lower bound, including for simultaneous sends.
AVAILABLE = """(SELECT COUNT(*) FROM sticker_auto_usage u
                 WHERE u.item=stickers.id AND u.at_ms>?) < ?"""


@dataclass(frozen=True)
class Policy:
    learn: bool = True
    send: bool = True
    first_percent: int = 20
    popular_percent: int = 60
    only_percent: int = 10
    after_percent: int = 10
    repeat_minutes: int = 3
    repeat_limit: int = 5
    ambient_percent: int = 5
    interval_minutes: int = 10

    @classmethod
    def read(cls, config):
        def number(key, default, limit, minimum=0):
            try:
                return min(limit, max(minimum, int(config.get(key, default))))
            except (ValueError, TypeError, OverflowError):
                return default

        only = number("sticker_only_percent", 10, 100)
        return cls(
            learn=config.get("learn_memes", True) is True,
            send=config.get("send_memes", True) is True,
            first_percent=number("cute_sample_percent", 20, 100),
            popular_percent=number("popular_sample_percent", 60, 100),
            only_percent=only,
            after_percent=min(100 - only, number("after_text_percent", 10, 100)),
            repeat_minutes=number("reply_repeat_minutes", 3, 720, 1),
            repeat_limit=number("reply_repeat_limit", 5, 100, 1),
            ambient_percent=number("ambient_percent", 5, 30),
            interval_minutes=number("cooldown_minutes", 10, 1440, 1),
        )

    def reply_mode(self):
        """A single draw keeps text + image and image alone mutually exclusive."""
        roll = random.randrange(100)
        if roll < self.only_percent:
            return "only"
        if roll < self.only_percent + self.after_percent:
            return "after"
        return "text"


def chance(percent):
    return percent > 0 and random.random() * 100 < percent


@dataclass(frozen=True)
class Review:
    item: int
    reason: str


class MemeStore:
    def __init__(self, root: Path, policy: Policy):
        self.path = root / "memes.sqlite3"
        self.policy = policy

    @contextmanager
    def _db(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db

    def start(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            upgrading = not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sticker_auto_usage'"
            ).fetchone()
            db.executescript("""
                CREATE TABLE IF NOT EXISTS stickers (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL,
                  fingerprint TEXT NOT NULL, visual TEXT NOT NULL, last_seen INTEGER NOT NULL,
                  state TEXT NOT NULL DEFAULT 'new', meaning TEXT, scenes TEXT, cute INTEGER,
                  picture BLOB, thumb BLOB, saved_at INTEGER, reason TEXT,
                  last_sent INTEGER, sent_count INTEGER NOT NULL DEFAULT 0,
                  UNIQUE(scope, fingerprint)
                );
                CREATE INDEX IF NOT EXISTS ix_stickers ON stickers(scope,state,last_seen);
                CREATE TABLE IF NOT EXISTS sightings (
                  item INTEGER REFERENCES stickers(id) ON DELETE CASCADE,
                  message TEXT NOT NULL, member TEXT NOT NULL, at INTEGER NOT NULL,
                  PRIMARY KEY(item,message)
                );
                CREATE TABLE IF NOT EXISTS usage (
                  scope TEXT NOT NULL, kind TEXT NOT NULL, at INTEGER NOT NULL, message TEXT
                );
                CREATE INDEX IF NOT EXISTS ix_usage ON usage(scope,kind,at);
                CREATE INDEX IF NOT EXISTS ix_usage_message ON usage(scope,message,kind,at);
                CREATE INDEX IF NOT EXISTS ix_usage_at ON usage(at);
                CREATE TABLE IF NOT EXISTS sticker_auto_usage (
                  item INTEGER NOT NULL REFERENCES stickers(id) ON DELETE CASCADE,
                  at_ms INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_auto_item ON sticker_auto_usage(item,at_ms);
                CREATE INDEX IF NOT EXISTS ix_auto_time ON sticker_auto_usage(at_ms);
            """)
            now = int(time.time())
            # v1.8.7 only allowed one automatic use per sticker in 12h.
            # Carry it over if present, never infer usage from manual requests.
            if upgrading:
                db.execute(
                    """INSERT INTO sticker_auto_usage(item,at_ms)
                       SELECT s.id,s.last_sent*1000 FROM stickers s
                       WHERE s.state='saved' AND s.last_sent>?
                         AND EXISTS (SELECT 1 FROM usage WHERE scope=s.scope
                                     AND at=s.last_sent AND kind IN ('chat','ambient'))
                         AND NOT EXISTS (SELECT 1 FROM usage WHERE scope=s.scope
                                         AND at=s.last_sent AND kind='requested')""",
                    (now - self.policy.repeat_minutes * 60,),
                )
            self._purge(db, now)

    @staticmethod
    def _purge(db, now):
        db.execute("DELETE FROM sightings WHERE at<=?", (now - WINDOW,))
        db.execute("DELETE FROM usage WHERE at<=?", (now - DAY,))
        db.execute("DELETE FROM sticker_auto_usage WHERE at_ms<=?", ((now - DAY) * 1000,))
        db.execute(
            "DELETE FROM stickers WHERE state IN ('new','rejected') AND last_seen<=?", (now - WINDOW,)
        )

    @staticmethod
    def _space(db, group, incoming=1):
        count, size = db.execute(
            "SELECT COUNT(*),coalesce(sum(length(picture)+length(thumb)),0) FROM stickers WHERE scope=? AND state='saved'",
            (group,),
        ).fetchone()
        return count < MAX_STICKERS and size + incoming <= MAX_STORAGE_BYTES

    @staticmethod
    def _find(db, group, photo):
        row = db.execute(
            "SELECT id,state FROM stickers WHERE scope=? AND fingerprint=?",
            (group, photo.fingerprint),
        ).fetchone()
        if not row and photo.visual.startswith("0:"):
            # Match lightly recompressed copies. Never group GIFs by a common cover.
            others = db.execute(
                "SELECT id,state,visual FROM stickers WHERE scope=? AND visual LIKE '0:%' "
                "ORDER BY last_seen DESC LIMIT 1000",
                (group,),
            )
            row = next((other for other in others if similar(photo.visual, other["visual"])), None)
        return row

    def match_saved(self, group, photo):
        with self._db() as db:
            row = self._find(db, group, photo)
            return row["id"] if row and row["state"] == "saved" else None

    def observe(self, group, message, member, photo: Candidate, *, request=None) -> Review | str | None:
        """Count an occurrence once. A same-member burst is a single sighting."""
        now = int(time.time())
        with self._db(True) as db:
            self._purge(db, now)
            row = self._find(db, group, photo)
            if row and row["state"] in ("blocked", "rejected"):
                return row["state"] if request else None
            if request and row and row["state"] == "saved":
                return "known"
            if (
                request
                and db.execute(
                    "SELECT 1 FROM usage WHERE scope=? AND kind='review' AND message=?",
                    (group, request),
                ).fetchone()
            ):
                return "duplicate"
            repeat = False
            if not row:
                item = db.execute(
                    "INSERT INTO stickers(scope,fingerprint,visual,last_seen) VALUES(?,?,?,?)",
                    (group, photo.fingerprint, photo.visual, now),
                ).lastrowid
            else:
                item = row["id"]
                repeat = bool(
                    db.execute(
                        "SELECT 1 FROM sightings WHERE item=? AND (message=? OR (member=? AND at>?))",
                        (item, message, member, now - 120),
                    ).fetchone()
                )
                if repeat and not request:
                    return None
                if not repeat:
                    db.execute("UPDATE stickers SET last_seen=? WHERE id=?", (now, item))
            if not repeat:
                db.execute("INSERT INTO sightings VALUES(?,?,?,?)", (item, message, member, now))
            if row and row["state"] == "saved":
                return None
            count = db.execute("SELECT COUNT(*) FROM sightings WHERE item=?", (item,)).fetchone()[0]
            if request:
                reason = "requested"
            elif count == 1 and chance(self.policy.first_percent):
                reason = "cute"
            elif count >= 3 and count % 3 == 0 and chance(self.policy.popular_percent):
                reason = "popular"
            else:
                return None
            if not self._space(db, group):
                return "space" if request else None
            if request:
                db.execute("INSERT INTO usage VALUES(?,'review',?,?)", (group, now, request))
            return Review(item, reason)

    def finish(self, group, job: Review, art: Artwork | None, label: Label | None):
        now = int(time.time())
        with self._db(True) as db:
            if label is None or art is None:
                db.execute(
                    "UPDATE stickers SET state='rejected' WHERE scope=? AND id=? AND state='new'",
                    (group, job.item),
                )
                return False
            if job.reason == "cute" and label.cute < 90:
                # A normal but safe reaction may later qualify through popularity.
                return False
            if not self._space(db, group, len(art.image) + len(art.thumb)):
                return False
            changed = db.execute(
                """UPDATE stickers SET state='saved',meaning=?,scenes=?,cute=?,picture=?,thumb=?,saved_at=?,reason=?
                   WHERE scope=? AND id=? AND state='new'""",
                (
                    label.meaning,
                    json.dumps(label.scenes, ensure_ascii=False),
                    label.cute,
                    art.image,
                    art.thumb,
                    now,
                    job.reason,
                    group,
                    job.item,
                ),
            ).rowcount
            return bool(changed)

    def _can_send(self, db, group, message, ambient, now, *, requested=False, reaction=False):
        # The one-day window is for replay protection only. Each new explicit
        # request can send immediately, regardless of the number of prior sends.
        if db.execute(
            "SELECT 1 FROM usage WHERE scope=? AND message=? "
            "AND kind IN ('chat','ambient','requested') AND at>? LIMIT 1",
            (group, message, now - DAY),
        ).fetchone():
            return False
        if requested or reaction:
            return True
        if db.execute(
            "SELECT 1 FROM usage WHERE scope=? AND kind IN ('chat','ambient','requested') "
            "AND at>? LIMIT 1",
            (group, now - self.policy.interval_minutes * 60),
        ).fetchone():
            return False
        if (
            ambient
            and db.execute(
                "SELECT 1 FROM usage WHERE scope=? AND kind='ambient' AND at>? LIMIT 1",
                (group, now - 1800),
            ).fetchone()
        ):
            return False
        return True

    def _window(self, now_ms):
        return now_ms - self.policy.repeat_minutes * 60000, self.policy.repeat_limit

    def choices(self, group, message, ambient, scenes, *, reaction=False):
        now_ms = int(time.time() * 1000)
        with self._db() as db:
            if not self._can_send(db, group, message, ambient, now_ms // 1000, reaction=reaction):
                return []
            rows = db.execute(
                f"""SELECT id,meaning,scenes FROM stickers WHERE scope=? AND state='saved'
                   AND {AVAILABLE}
                   ORDER BY sent_count,random()""",
                (group, *self._window(now_ms)),
            )
            result = []
            for row in rows:
                tags = json.loads(row["scenes"])
                if scenes and not scenes.intersection(tags):
                    continue
                result.append((row["id"], row["meaning"], tags))
                if not reaction and len(result) >= 5:
                    break
            return result

    def catalog(self, group):
        """Same group and ordering as the dashboard, independent of send eligibility."""
        with self._db() as db:
            rows = db.execute(
                """SELECT id, meaning, scenes, sent_count, last_sent FROM stickers
                   WHERE scope=? AND state='saved' ORDER BY saved_at DESC,id DESC""",
                (group,),
            )
            return [dict(r, scenes=json.loads(r["scenes"])) for r in rows]

    def claim(self, group, message, item, ambient, *, requested=False, reaction=False):
        # Atomic reservation before network I/O. An ambiguous QQ timeout must
        # not trigger a retry or two concurrent replies with the same sticker.
        with self._db(True) as db:
            now_ms = int(time.time() * 1000)
            now = now_ms // 1000
            if not self._can_send(db, group, message, ambient, now, requested=requested, reaction=reaction):
                return "duplicate" if requested else None
            row = db.execute(
                f"""SELECT picture FROM stickers WHERE scope=? AND id=? AND state='saved'
                   AND (? OR {AVAILABLE})""",
                (group, item, requested, *self._window(now_ms)),
            ).fetchone()
            if not row or not row["picture"]:
                return None
            # Expire replay records even in groups that have learning disabled.
            db.execute("DELETE FROM usage WHERE at<=?", (now - DAY,))
            db.execute("DELETE FROM sticker_auto_usage WHERE at_ms<=?", (now_ms - DAY * 1000,))
            if not requested:
                db.execute("INSERT INTO sticker_auto_usage(item,at_ms) VALUES(?,?)", (item, now_ms))
            db.execute(
                "UPDATE stickers SET last_sent=?,sent_count=sent_count+1 WHERE id=?", (now, item)
            )
            db.execute(
                "INSERT INTO usage VALUES(?,?,?,?)",
                (group, "requested" if requested else "ambient" if ambient else "chat", now, message),
            )
            return row["picture"]

    def groups(self):
        with self._db() as db:
            return {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT scope,count(*) FROM stickers WHERE state='saved' GROUP BY scope ORDER BY count(*) DESC"
                )
            }

    def gallery(self, group):
        with self._db() as db:
            return [
                dict(r)
                for r in db.execute(
                    """SELECT id,meaning,scenes,thumb,saved_at,reason,sent_count,
                   length(picture)+length(thumb) AS stored_bytes,
                   (SELECT COUNT(*) FROM sightings WHERE item=stickers.id AND at>?) AS seen
                   FROM stickers WHERE scope=? AND state='saved' ORDER BY saved_at DESC,id DESC""",
                    (int(time.time()) - WINDOW, group),
                )
            ]

    def block(self, group, item):
        """Stop using a mistaken selection, retaining only its exclusion fingerprint."""
        with self._db(True) as db:
            changed = db.execute(
                """UPDATE stickers SET state='blocked',meaning=NULL,scenes=NULL,cute=NULL,
                   thumb=NULL,picture=NULL,reason=NULL,saved_at=NULL,last_sent=NULL,sent_count=0
                   WHERE scope=? AND id=? AND state='saved'""",
                (group, item),
            ).rowcount
            if changed:
                db.execute("DELETE FROM sightings WHERE item=?", (item,))
                db.execute("DELETE FROM sticker_auto_usage WHERE item=?", (item,))
            return bool(changed)
