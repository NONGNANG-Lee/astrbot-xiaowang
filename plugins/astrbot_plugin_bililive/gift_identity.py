"""Owner-authorized gift feed for the local Desktop build. Never export a token via the Web UI."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlsplit

import aiohttp

from .runtime_config import OWNER, ROOM
PLUGIN = "astrbot_plugin_bililive"
NAV = "https://api.bilibili.com/x/web-interface/nav"
QR = "https://passport.bilibili.com/x/passport-login/web/qrcode/"
AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
HEAD = {"Referer": "https://www.bilibili.com/", "Origin": "https://www.bilibili.com", "User-Agent": AGENT}
ENTROPY = ("AstrBotDesktop/BiliGift/v1/" + (OWNER or "unset")).encode("ascii")


def location(directory):
    """Never pick up a production account in a test or imported profile."""
    base = Path(os.environ.get("LOCALAPPDATA", ".")) / "AstrBotDesktop"
    if os.name != "nt" or Path(directory).resolve() != (base / "data/plugin_data" / PLUGIN).resolve():
        return None
    return base / "LocalAccounts" / ("gift-owner-" + OWNER + ".dpapi")


def revision(directory):
    path = location(directory)
    try:
        return path.stat().st_mtime_ns if path else 0
    except OSError:
        return 0


def _valid(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9%._~+/:,=$@!*-]{10,2048}", value) is not None


def save_session(path, session):
    import win32crypt
    if not _valid(session):
        raise ValueError("invalid sign-in data")
    protected = win32crypt.CryptProtectData(session.encode("ascii"), "AstrBot 直播礼物", ENTROPY, None, None, 1)
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(protected)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def load_session(path):
    import win32crypt
    if not path or not path.is_file() or not 1 <= path.stat().st_size <= 8192:
        return ""
    raw = win32crypt.CryptUnprotectData(path.read_bytes(), ENTROPY, None, None, 1)[1]
    value = raw.decode("ascii")
    return value if _valid(value) else ""


def cookie(session):
    if not _valid(session):
        raise ValueError("invalid session")
    return "SESSDATA=" + session + "; DedeUserID=" + OWNER


async def owner_check(client, session):
    async with client.get(NAV, headers={**HEAD, "Cookie": cookie(session)}, allow_redirects=False) as resp:
        if resp.status != 200:
            return "network"
        doc = await resp.json()
    body = doc.get("data") or {}
    if doc.get("code") == -101 or body.get("isLogin") is False:
        return "expired"
    if doc.get("code") != 0 or body.get("isLogin") is not True:
        return "network"
    return "owner" if str(body.get("mid")) == OWNER else "wrong"


async def owner_session(directory, client):
    path = location(directory)
    if path is None or not path.is_file():
        return "guest", ""
    try:
        value = await asyncio.to_thread(load_session, path)
        if not value:
            return "expired", ""
    except Exception:
        return "expired", ""
    try:
        async with asyncio.timeout(10):
            status = await owner_check(client, value)
        return status, value if status == "owner" else ""
    except Exception:
        return "network", ""


async def generate(client):
    async with client.get(QR + "generate", headers=HEAD, allow_redirects=False) as resp:
        if resp.status != 200:
            raise ValueError("QR unavailable")
        doc = await resp.json()
    qr = doc.get("data") or {}
    url, key = qr.get("url"), qr.get("qrcode_key")
    dest = urlsplit(url or "")
    if (doc.get("code") != 0 or dest.scheme != "https" or dest.hostname not in ("passport.bilibili.com", "account.bilibili.com")
            or dest.username or dest.port not in (None, 443) or not isinstance(key, str) or not 8 <= len(key) <= 256):
        raise ValueError("unexpected QR response")
    return url, key


async def sign_in(path, push, stopped):
    """Run only after an explicit login action in the local desktop utility."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12),
                                     cookie_jar=aiohttp.DummyCookieJar()) as client:
        url, key = await generate(client)
        push(("qr", url))
        deadline = time.monotonic() + 175
        while time.monotonic() < deadline and not stopped.is_set():
            await asyncio.sleep(2.2)
            if stopped.is_set():
                return
            try:
                async with client.get(QR + "poll", params={"qrcode_key": key}, headers=HEAD,
                                      allow_redirects=False) as resp:
                    if resp.status != 200:
                        continue
                    doc = await resp.json()
                    code = (doc.get("data") or {}).get("code")
                    session = resp.cookies.get("SESSDATA") if code == 0 else None
            except (TimeoutError, aiohttp.ClientError):
                continue
            if stopped.is_set():
                return
            if code == 86101:
                continue
            if code == 86090:
                push(("wait", "已扫码，请在手机上确认登录"))
                continue
            if code == 86038:
                break
            if doc.get("code") != 0 or code != 0 or not session or not _valid(session.value):
                return push(("error", "登录未完成，请重新扫码"))
            push(("wait", "正在核实主播账号…"))
            status = await owner_check(client, session.value)
            if status == "wrong":
                return push(("error", "账号不匹配，未保存。请用指定主播账号重试"))
            if status != "owner":
                return push(("error", "暂时无法核实账号，请重试"))
            if not stopped.is_set():
                save_session(path, session.value)
                push(("success", "主播账号已核实，登录已保存"))
            return
    push(("error", "二维码已过期，点击下方按钮刷新"))


def window():
    import ctypes
    import tkinter as tk
    import queue
    import threading
    from tkinter import messagebox
    from PIL import ImageTk
    import qrcode

    ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    root.title("小汪 · B 站礼物登录")
    root.configure(bg="#f3f6fb")
    root.resizable(False, False)
    base = Path(os.environ["LOCALAPPDATA"]) / "AstrBotDesktop"
    directory = base / "data/plugin_data" / PLUGIN
    vault = location(directory)
    if not vault or not directory.is_dir():
        root.withdraw()
        messagebox.showerror("小汪", "找不到桌面版 B 站订阅助手的数据目录。", parent=root)
        root.destroy()
        return
    scale = max(1., root.winfo_fpixels("1i") / 96)
    def size(x):return int(x * scale)
    def label(parent, msg, pt=10, color="#334562", bold=False, **opts):
        return tk.Label(parent,text=msg,fg=color,bg=parent["bg"],font=("Microsoft YaHei UI",pt,"bold" if bold else "normal"),**opts)
    frame = tk.Frame(root,bg="white",padx=size(24),pady=size(22))
    frame.pack(padx=size(14),pady=size(14))
    label(frame,"小汪  /  B 站直播礼物",15,"#16243f",True).pack(anchor="w")
    label(frame,"主播礼物账号    ·    UID " + (OWNER or "未配置"),10,"#3572c6").pack(anchor="w",pady=(size(3),size(12)))
    image_box = tk.Frame(frame,width=size(244),height=size(244),bg="#f5f8fc")
    image_box.pack()
    image_box.pack_propagate(False)
    picture = label(image_box,"由哔哩哔哩提供登录二维码\n\n请使用哔哩哔哩 App 扫码",11)
    picture.pack(expand=True,fill="both")
    info = label(frame,"请确认是本人的主播账号",10,"#1b4987",True,wraplength=size(345))
    info.pack(pady=size(10))
    notice = label(frame,"仅用于本直播间的送礼身份核对和主播礼物明细。\n登录状态由 Windows 为当前用户加密保存在此电脑。\n请勿把二维码转发给他人。",9,"#5e6c87",justify="left")
    notice.pack(anchor="w")
    actions = tk.Frame(frame,bg="white")
    actions.pack(fill="x",pady=(size(17),0))
    q = queue.Queue()
    stop = threading.Event()
    def dismiss():
        stop.set()
        root.destroy()
    def start():
        btn.config(state="disabled")
        remove.config(state="disabled")
        info.config(text="正在向哔哩哔哩申请二维码…",fg="#1b4987")
        picture.config(text="请稍候",image="")
        def work():
            try:
                asyncio.run(sign_in(vault, q.put, stop))
            except Exception:
                q.put(("error","网络或本机保存失败，请稍后重试"))
        threading.Thread(target=work,daemon=True).start()
    def signout():
        if vault.exists() and messagebox.askyesno("解除本机登录", "仅清除此电脑保存的礼物登录。已记录的礼物和汪汪币不受影响。确定继续吗？",parent=root):
            vault.unlink(missing_ok=True)
            remove.config(state="disabled")
            info.config(text="已解除本机登录")
    def poll():
        while not q.empty():
            mode,value=q.get()
            if mode=="qr":
                qr=qrcode.QRCode(border=4,box_size=4)
                qr.add_data(value)
                qr.make(fit=True)
                qr.box_size=max(2,size(240)//(qr.modules_count+8))
                photo=ImageTk.PhotoImage(qr.make_image().convert("RGB"))
                picture.config(image=photo,text="",bg="white")
                picture.photo=photo
                info.config(text="请用哔哩哔哩 App 扫码，约 3 分钟内有效")
            else:
                info.config(text=value,fg={"success":"#087659","error":"#b33932"}.get(mode,"#265ba8"))
                if mode in ("success","error"):
                    picture.config(image="",text="登录成功\n\n可关闭本窗口" if mode=="success" else "请重新获取二维码")
                    picture.photo=None
                    btn.config(state="normal",text="完成" if mode=="success" else "重新获取二维码",command=dismiss if mode=="success" else start)
                    remove.config(state="normal" if vault.exists() else "disabled")
        root.after(180,poll)
    btn=tk.Button(actions,text="获取登录二维码",command=start,font=("Microsoft YaHei UI",10,"bold"),
                  bg="#255fc6",fg="white",activebackground="#164aab",activeforeground="white",relief="flat",padx=size(15),pady=size(7))
    btn.pack(side="right")
    remove=tk.Button(actions,text="解除本机登录",command=signout,font=("Microsoft YaHei UI",9),relief="flat",bg="white",fg="#587195",
                     state="normal" if vault.exists() else "disabled")
    remove.pack(side="left")
    if vault.exists():
        info.config(text="本机已有登录，可重新扫码更新")
        btn.config(text="重新扫码")
    root.protocol("WM_DELETE_WINDOW",dismiss)
    root.update_idletasks()
    x=(root.winfo_screenwidth()-root.winfo_width())//2
    y=max(0,(root.winfo_screenheight()-root.winfo_height())//2-30)
    root.geometry(f"+{x}+{y}")
    root.after(200,poll)
    root.mainloop()


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--login"]:
        window()
