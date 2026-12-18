"""QQ group routing and per-broadcast state for Xiao Xing's live reminders."""
from __future__ import annotations

import hashlib
import re
import time

from .runtime_config import PLATFORM as XING
PREFIX = XING + ":GroupMessage:"
RETRY_WINDOW = 180
HISTORY_SIZE = 24


class NotReady(Exception):
    """No QQ message was submitted. It is safe to check again later."""


def prepare_xing(context, origin):
    """Restore only this exact official group, with no borrowed bot or message ID."""
    if not origin.startswith(PREFIX):
        return None
    group = origin[len(PREFIX):]
    if not re.fullmatch("[A-Fa-f0-9]{32}", group):
        raise ValueError("invalid Xiao Xing group OpenID")
    platform = context.get_platform_inst(XING)
    if platform is None:
        raise NotReady
    meta = platform.meta()
    if meta.id != XING or meta.name != "qq_official":
        raise ValueError("unexpected Xiao Xing adapter")
    client = getattr(platform, "client", None)
    if client is None or getattr(client, "is_shutting_down", False) is True:
        raise NotReady
    # botpy creates its connection after logging in. The group API is HTTP,
    # so a temporary WebSocket reconnect alone should not block it.
    if hasattr(client, "_active_websockets") and not getattr(client, "_connection", None):
        raise NotReady
    scenes = getattr(platform, "_session_scene", None)
    if not isinstance(scenes, dict) or not getattr(platform, "_allow_group_proactive_send", False):
        raise RuntimeError("official group push unavailable")
    if scenes.get(group) not in (None, "group"):
        raise ValueError("unexpected Xiao Xing session type")
    if not scenes.get(group):
        platform.remember_session_scene(group, "group")
    if scenes.get(group) != "group":
        raise NotReady
    return platform


def start_time(value):
    """The Bilibili batch endpoint returns Unix seconds, or zero when unavailable."""
    try:
        number = int(str(value).strip())
    except (ValueError, TypeError):
        return 0
    return number if 1_000_000_000 <= number <= time.time() + 300 else 0


def live_status(entry):
    value = str(entry.get("live_status", "")).strip()
    if value not in ("0", "1", "2") or not (entry.get("room_id") or entry.get("uname")):
        return None
    return int(value)


def target_key(uid, origin):
    return hashlib.sha256((str(uid) + "\n" + origin).encode()).hexdigest()[:20]


class LiveDelivery:
    def __init__(self):
        self.started = {}
        self.waiting = {}
        self.history = []

    def read(self, data):
        if not isinstance(data, dict):
            return
        starts = data.get("started")
        if isinstance(starts, dict):
            self.started = {str(uid): start_time(t) for uid, t in starts.items() if start_time(t)}
        waiting = data.get("waiting")
        if isinstance(waiting, dict):
            self.waiting = {key: row for key, row in waiting.items()
                            if isinstance(row, dict) and self.fresh(row)}
        history = data.get("history")
        if isinstance(history, list):
            self.history = [row for row in history[-HISTORY_SIZE:] if isinstance(row, dict)]

    def dump(self):
        return {"started": self.started, "waiting": self.waiting, "history": self.history}

    @staticmethod
    def fresh(row):
        created = row.get("time")
        return isinstance(created, int) and 0 <= time.time() - created <= RETRY_WINDOW

    def prune(self, subs):
        keys = {target_key(uid, g["umo"]) for uid, sub in subs.items()
                for g in sub.get("groups", ()) if str(g.get("umo", "")).startswith(PREFIX)}
        self.waiting = {k: row for k, row in self.waiting.items() if k in keys and self.fresh(row)}
        for uid in self.started.keys() - subs.keys():
            self.started.pop(uid, None)

    def events(self, uid, previous, current, stamp):
        """None indicates an older cached Bilibili response that must not roll back state."""
        old = self.started.get(uid, 0)
        if current == 1 and stamp and old and stamp < old:
            return None
        if previous is None:
            return ()
        if current == 1 and previous != 1:
            return ("live",)
        if current != 1 and previous == 1:
            return ("end",)
        if current == 1 and old and stamp > old:
            return ("end", "live")
        return ()

    def remember(self, uid, current, stamp):
        if current != 1:
            self.started.pop(uid, None)
        elif stamp:
            self.started[uid] = stamp

    def record(self, uid, kind, outcome, started=0):
        self.history.append({"uid": str(uid), "time": int(time.time()), "kind": kind,
                             "result": outcome, "started": started})
        del self.history[:-HISTORY_SIZE]
