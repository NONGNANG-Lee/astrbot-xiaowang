"""Local-only Bilibili owner settings."""
from __future__ import annotations

import os

try:
    from .private_defaults import OWNER, ROOM, OWNER_NAME  # type: ignore
except ImportError:
    OWNER = os.environ.get("BILILIVE_OWNER_UID", "").strip()
    ROOM = int(os.environ.get("BILILIVE_OWNER_ROOM_ID", "0") or 0)
    OWNER_NAME = os.environ.get("BILILIVE_OWNER_NAME", "").strip()

OWNER = str(OWNER)
ROOM = int(ROOM or 0)
OWNER_NAME = str(OWNER_NAME)

