"""Group-scoped @everyone preferences. Ordinary push permissions are checked separately."""

from __future__ import annotations

BASE = {
    "live": "开播",
    "end": "关播",
    "guard": "上舰",
    "renew": "续舰",
    "dyn": "动态",
    "comment": "置顶评论",
}
DYNAMIC = {
    "video": "投稿视频",
    "draw": "图文",
    "article": "专栏",
    "word": "纯文字",
    "forward": "转发",
    "live": "直播卡片",
    "music": "音频",
    "other": "其他动态",
}
LABELS = {**BASE, **{"dyn_" + k: v for k, v in DYNAMIC.items()}}
PREFIX = "notify_at_all_"
KEYS = {PREFIX + name: label for name, label in LABELS.items()}
LEGACY = "notify_at_all"


def dynamic_type(kind):
    return "dyn_" + (kind if isinstance(kind, str) and kind in DYNAMIC else "other")


def resolve(settings, category, subscription=False):
    """Per-type > dynamic default > previous group switch > previous UP flag."""
    if category not in LABELS:
        return False
    key = PREFIX + category
    if key in settings:
        return settings[key] is True
    if category.startswith("dyn_") and PREFIX + "dyn" in settings:
        return settings[PREFIX + "dyn"] is True
    if LEGACY in settings:
        return settings[LEGACY] is True
    return subscription is True and category in {"live", "comment", "dyn_video", "dyn_live"}


def target_view(umo, settings, legacy_sources):
    """Use the sending path's resolver and label mixed per-UP defaults explicitly."""
    def option(category):
        key = PREFIX + category
        source = "live" if category == "live" else "dynamic"
        inherited = category.startswith("dyn_") and PREFIX + "dyn" in settings
        legacy = (
            category in {"live", "comment", "dyn_video", "dyn_live"}
            and source in legacy_sources and LEGACY not in settings and not inherited
        )
        return {
            "kind": key,
            "label": LABELS[category],
            "enabled": resolve(settings, category),
            "overridden": key in settings,
            "legacy": legacy,
        }

    return {
        "umo": umo,
        "platform": umo.split(":", 1)[0],
        "options": [option(k) for k in BASE],
        "dynamic": [option("dyn_" + k) for k in DYNAMIC],
    }
