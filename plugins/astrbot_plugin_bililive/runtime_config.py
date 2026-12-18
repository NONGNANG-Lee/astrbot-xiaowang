"""Runtime-only settings for the local Bilibili helper.

The repository keeps no owner identity or QQ platform instance. Configure the
values with private_defaults.py or environment variables on the desktop host.
"""
from __future__ import annotations
import os

try:
    from .private_defaults import OWNER, ROOM, PLATFORM, OWNER_NAME  # type: ignore
except ImportError:
    OWNER = os.environ.get("BILILIVE_OWNER_UID", "").strip()
    try:
        ROOM = int(os.environ.get("BILILIVE_OWNER_ROOM_ID", "0") or 0)
    except ValueError:
        ROOM = 0
    PLATFORM = os.environ.get("BILILIVE_NOTIFY_PLATFORM_ID", "").strip()
    OWNER_NAME = os.environ.get("BILILIVE_OWNER_NAME", "目标主播").strip() or "目标主播"
