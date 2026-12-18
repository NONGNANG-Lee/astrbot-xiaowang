"""Runtime-only settings for the local deployment.

The repository intentionally carries no account, room, group or administrator
identifiers. Put a private_defaults.py beside this file when deploying, or set
the documented environment variables.
"""
from __future__ import annotations
import os

try:
    from .private_defaults import (  # type: ignore
        XIAOWANG_PLATFORM_ID, XIAOWANG_STREAMER_UID, XIAOWANG_ROOM_ID,
        XIAOWANG_ADMIN_DIGEST,
    )
except ImportError:
    XIAOWANG_PLATFORM_ID = os.environ.get("XIAOWANG_PLATFORM_ID", "").strip()
    XIAOWANG_STREAMER_UID = os.environ.get("XIAOWANG_STREAMER_UID", "").strip()
    try:
        XIAOWANG_ROOM_ID = int(os.environ.get("XIAOWANG_ROOM_ID", "0") or 0)
    except ValueError:
        XIAOWANG_ROOM_ID = 0
    XIAOWANG_ADMIN_DIGEST = os.environ.get("XIAOWANG_ADMIN_DIGEST", "").strip().lower()

PLATFORM = XIAOWANG_PLATFORM_ID
STREAMER = XIAOWANG_STREAMER_UID
ROOM = XIAOWANG_ROOM_ID
METRO_DIGEST = XIAOWANG_ADMIN_DIGEST
