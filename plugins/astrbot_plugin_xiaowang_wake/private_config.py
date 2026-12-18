"""Local-only Xiaowang ledger settings."""
from __future__ import annotations

import os

try:
    from .private_defaults import PLATFORM, STREAMER, ROOM, METRO_DIGEST  # type: ignore
except ImportError:
    PLATFORM = os.environ.get("XIAOWANG_PLATFORM_ID", "").strip()
    STREAMER = os.environ.get("XIAOWANG_STREAMER_UID", "").strip()
    ROOM = int(os.environ.get("XIAOWANG_ROOM_ID", "0") or 0)
    METRO_DIGEST = os.environ.get("XIAOWANG_ADMIN_DIGEST", "").strip().lower()

PLATFORM = str(PLATFORM)
STREAMER = str(STREAMER)
ROOM = int(ROOM or 0)
METRO_DIGEST = str(METRO_DIGEST).lower()

