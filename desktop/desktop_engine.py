"""Run the unmodified AstrBot core under the desktop process supervisor.

The parent owns stdin. The first line is a private startup frame. Subsequent
STOP or EOF requests graceful shutdown. No credentials appear on the CLI.
"""

import asyncio
import base64
import contextlib
import importlib
import json
import os
import re
import socket
import sys
import threading
from pathlib import Path

APP = Path(__file__).resolve().parent
ENGINE = APP / "engine"
DIST = ENGINE / "astrbot/dashboard/dist"
HOST = "127.0.0.1"
MARKER = "@@ASTRBOT-DESKTOP "
OUT = sys.stdout


def send(topic, *values):
    print(MARKER + " ".join(map(str, (topic, *values))), file=OUT, flush=True)


def configure(home: Path, port: int):
    home.mkdir(parents=True, exist_ok=True)
    os.chdir(home)
    for key in (
        "ASTRBOT_RESET_DASHBOARD_PASSWORD",
        "ASTRBOT_DASHBOARD_INITIAL_PASSWORD",
        "ASTRBOT_DASHBOARD_SKIP_DEFAULT_PASSWORD_AUTH",
        "ASTRBOT_DESKTOP_SESSION_SECRET",
        "PYTHONHOME",
        "PYTHONPATH",
        "VIRTUAL_ENV",
    ):
        os.environ.pop(key, None)
    runtime = APP / "runtime"
    tools = [
        runtime,
        runtime / "Scripts",
        APP / "bin",
        APP / "git/cmd",
        runtime / "Lib/site-packages/playwright/driver",
        home / "data/site-packages/bin",
        home / "data/site-packages/Scripts",
    ]
    os.environ.update(
        ASTRBOT_ROOT=str(home),
        ASTRBOT_DESKTOP_CLIENT="1",
        ASTRBOT_DESKTOP_MANAGED="1",
        ASTRBOT_DESKTOP_CORE_LOCK_PATH=str(APP / "desktop-core-lock.json"),
        ASTRBOT_WEBUI_DIR=str(DIST),
        DASHBOARD_HOST=HOST,
        DASHBOARD_PORT=str(port),
        DASHBOARD_SSL_ENABLE="false",
        PLAYWRIGHT_BROWSERS_PATH=str(APP / "browsers"),
        IMAGEIO_FFMPEG_EXE=str(APP / "bin/ffmpeg.exe"),
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        PIP_DISABLE_PIP_VERSION_CHECK="1",
        PATH=os.pathsep.join([*map(str, tools), os.environ.get("PATH", "")]),
    )
    sys.path.insert(0, str(ENGINE))


def boot(home: Path, port: int, first_line: bytes):
    # On Windows, initializing NumPy inside the ONNX worker while a server
    # thread starts can block the DLL loader. Load native modules first.
    for module in ("numpy", "onnxruntime", "tokenizers", "faiss", "cv2"):
        importlib.import_module(module)
    config_file = home / "data/cmd_config.json"
    first = not config_file.exists()
    if first:
        if not first_line.startswith(b"CREATE "):
            raise ValueError("Setup required")
        raw = base64.b64decode(first_line[7:], validate=True).decode("utf-8")
        if len(raw) < 8 or not all(
            re.search(p, raw) for p in ("[a-z]", "[A-Z]", "[0-9]")
        ):
            raise ValueError("Invalid initial password")
        os.environ["ASTRBOT_DASHBOARD_INITIAL_PASSWORD"] = raw
        del raw
    elif first_line != b"START":
        raise ValueError("An existing dashboard cannot be reset from the startup pipe")
    else:
        dashboard = json.loads(config_file.read_text("utf-8-sig")).get("dashboard", {})
        if not (dashboard.get("password") or dashboard.get("pbkdf2_password")):
            raise ValueError(
                "Dashboard credentials missing from the imported configuration"
            )
    try:
        import main
        from astrbot.core import astrbot_config
    finally:
        os.environ.pop("ASTRBOT_DASHBOARD_INITIAL_PASSWORD", None)
    if first:
        astrbot_config["dashboard"].update(
            host=HOST,
            port=port,
            password_change_required=False,
        )
        object.__setattr__(astrbot_config, "_generated_dashboard_password", None)
        object.__setattr__(
            astrbot_config, "_generated_dashboard_password_change_required", False
        )
        astrbot_config.save_config()
    # Desktop management must remain available even for an imported headless profile.
    astrbot_config["dashboard"]["enable"] = True
    main.check_env()
    user_packages = str(home / "data/site-packages")
    if user_packages not in sys.path:
        sys.path.append(user_packages)
    main.log_broker = main.LogBroker()
    main.LogManager.set_queue_handler(main.logger, main.log_broker)
    return main


def owns_listener(process, port):
    return any(
        con.status == "LISTEN" and con.laddr == (HOST, port)
        for con in process.net_connections(kind="tcp4")
    )


def counts(core):
    from astrbot.core.star.star import star_registry

    third_party = [s for s in star_registry if not s.reserved and s.activated]
    failed = len(core.plugin_manager.failed_plugin_dict)
    qq = [
        inst.client
        for inst in core.platform_manager.get_insts()
        if hasattr(getattr(inst, "client", None), "_active_websockets")
    ]
    online = sum(
        any(
            ws._session.get("session_id")
            and ws._conn is not None
            and not ws._conn.closed
            for ws in tuple(client._active_websockets)
        )
        for client in qq
    )
    return len(third_party), failed, online, len(qq)


def admin_listener(process):
    from astrbot.core.star.star import star_registry

    for entry in star_registry:
        if entry.name != "astrbot_plugin_proactive_chat" or not entry.activated:
            continue
        settings = (entry.config or {}).get("web_admin", {})
        if settings.get("enabled") and settings.get("host") == HOST:
            port = int(settings.get("port", 4100))
            if 1024 <= port <= 65535 and owns_listener(process, port):
                return port
    return 0


async def observe(loader, port):
    import psutil

    process = psutil.Process()
    last = None
    ready = False
    admin = 0
    next_check = 0.0
    while True:
        await asyncio.sleep(3 if ready else 0.4)
        dashboard = getattr(loader, "dashboard_server", None)
        if dashboard is None:
            continue
        if not ready:
            if not await asyncio.to_thread(owns_listener, process, port):
                continue
            try:
                async with asyncio.timeout(4):
                    reader, writer = await asyncio.open_connection(HOST, port)
                    try:
                        writer.write(
                            f"GET /api/v1/auth/setup-status HTTP/1.1\r\nHost: {HOST}:{port}\r\nConnection: close\r\n\r\n".encode()
                        )
                        await writer.drain()
                        if b" 200 " not in await reader.readline():
                            continue
                    finally:
                        writer.close()
            except (OSError, TimeoutError):
                continue
            send("READY", os.getpid())
            ready = True
        try:
            send("ALIVE")
            if asyncio.get_running_loop().time() > next_check:
                next_check = asyncio.get_running_loop().time() + 30
                with contextlib.suppress(Exception):
                    admin = await asyncio.to_thread(admin_listener, process)
            current = (*counts(dashboard.core_lifecycle), admin)
            if current != last:
                send("STATE", *current)
                last = current
        except (RuntimeError, AttributeError, TypeError, KeyError):
            # A new adapter can change internal statistics without affecting the core.
            continue


async def supervise(main, port):
    if main.resolve_dashboard_dist(str(DIST)) is None:
        raise RuntimeError("Packaged dashboard missing or incompatible")
    loader = main.InitialLoader(main.db_helper, main.log_broker)
    loader.webui_dir = str(DIST)
    loop = asyncio.get_running_loop()
    task = loop.create_task(loader.start())
    observer = loop.create_task(observe(loader, port))
    stopping = threading.Event()

    def receive():
        try:
            while line := sys.stdin.buffer.readline():
                if line.strip() == b"STOP":
                    break
        finally:
            stopping.set()
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(task.cancel)

    threading.Thread(target=receive, name="desktop-stdin", daemon=True).start()
    try:
        with contextlib.suppress(asyncio.CancelledError):
            await task
    finally:
        observer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await observer
    return 0 if stopping.is_set() else 21


def run():
    home = Path(os.environ["ASTRBOT_DESKTOP_HOME"]).resolve()
    port = int(os.environ.get("ASTRBOT_DESKTOP_PORT", "6185"))
    if not 1024 <= port <= 65535:
        raise ValueError("Invalid desktop port")
    configure(home, port)
    try:
        with socket.socket() as test:
            test.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            test.bind((HOST, port))
    except OSError:
        send("BUSY", port)
        return 20
    first_line = sys.stdin.buffer.readline(4096).strip()
    if not first_line:
        return 0
    main = boot(home, port, first_line)
    del first_line
    send("LOADING")
    return asyncio.run(supervise(main, port))


if __name__ == "__main__":
    try:
        sys.exit(run())
    except Exception as exc:
        send("ERROR", type(exc).__name__)
        raise
