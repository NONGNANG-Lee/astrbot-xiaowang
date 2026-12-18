"""Adapt the packaged dashboard's login hint to the desktop setup wizard."""

import sys
from pathlib import Path

assets = (
    Path(sys.executable).resolve().parents[1] / "engine/astrbot/dashboard/dist/assets"
)
changes = {
    "如果这是首次登录，请在日志中查看默认密码。": "新建账号请使用 astrbot 和刚设置的密码。导入数据后请用原管理账号登录。",
    "If this is your first login, check the logs for the default password.": "Use astrbot and the password you just set. Imported profiles keep their original login.",
    'title:"AstrBot WebUI",totpTitle:"两步验证"': 'title:"AstrBot 桌面版",totpTitle:"两步验证"',
}
applied = set()
for path in assets.glob("*.js"):
    source = path.read_text("utf-8")
    patched = source
    for old, new in changes.items():
        if old in source or new in source:
            applied.add(old)
        patched = patched.replace(old, new)
    if patched != source:
        path.write_text(patched, "utf-8", newline="")
if applied != set(changes):
    raise RuntimeError("Check translations for a new dashboard release")
