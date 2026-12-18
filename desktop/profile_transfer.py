"""Verified, offline AstrBot profile copies. A failed import never replaces data.

No Docker dependency. Close the source service before invoking this helper.
Source SQL files and sidecars are copied as files into staging. All SQLite
open/checkpoint operations are performed only on the new, private copy.
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path


class TransferError(Exception):
    def __init__(self, code: int):
        self.code = code
        super().__init__(f"Transfer code {code}")


def inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def fingerprint(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def census(path: Path):
    result = {}
    for folder, subdirs, names in path.walk(on_error=fail_walk):
        for name in subdirs + names:
            file = folder / name
            st = file.lstat()
            if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise TransferError(13)
        subdirs[:] = [n for n in subdirs if n != "__pycache__"]
        for name in names:
            if name.endswith((".pyc", ".pyo", "-shm")):
                continue
            file = folder / name
            st = file.stat()
            result[file.relative_to(path)] = (st.st_size, st.st_mtime_ns)
    return result


def fail_walk(error):
    raise error


def copy_checked(source: Path, target: Path):
    snapshot = census(source)
    size = sum(value[0] for value in snapshot.values())
    if shutil.disk_usage(target.parent).free < size + 160 * 1024 * 1024:
        raise TransferError(14)
    target.mkdir()
    for folder, subdirs, _ in source.walk(on_error=fail_walk):
        subdirs[:] = [name for name in subdirs if name != "__pycache__"]
        (target / folder.relative_to(source)).mkdir(parents=True, exist_ok=True)
    for rel in snapshot:
        src = source / rel
        dst = target / rel
        if not inside(src.resolve(), source) or src.is_symlink():
            raise TransferError(13)
        shutil.copy2(src, dst)
        if fingerprint(dst) != fingerprint(src):
            raise TransferError(13)
    if census(source) != snapshot:
        raise TransferError(13)
    return {"files": len(snapshot), "bytes": size}


def read_profile(source):
    cfg = source / "cmd_config.json"
    if not cfg.is_file():
        raise TransferError(11)
    try:
        config = json.loads(cfg.read_text("utf-8-sig"))
        dashboard = config["dashboard"]
        if not dashboard.get("pbkdf2_password") and not dashboard.get("password"):
            raise TransferError(11)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise TransferError(11) from exc
    return config


def existing_path(text: str, prefixes, copy: Path, final: Path) -> str:
    for prefix in prefixes:
        if not text.startswith(prefix):
            continue
        tail = text[len(prefix) :].replace("\\", "/")
        path = copy / tail
        if inside(path.resolve(), copy) and path.is_file():
            return (final / tail).as_posix()
    return text


def adjust_history(db, copy, final, prefixes):
    """Translate existing media references, never rewrite user prose or reasoning."""
    changes = 0

    def visit(item, key=None):
        nonlocal changes
        if isinstance(item, list):
            return [visit(v, key) for v in item]
        if isinstance(item, dict):
            return {k: visit(v, k) for k, v in item.items()}
        if not isinstance(item, str) or not any(p in item for p in prefixes):
            return item
        value = item
        if key in {"id", "path", "file", "image_url", "file_path", "url", "image_path"}:
            value = existing_path(item, prefixes, copy, final)
        elif key == "text":
            label = re.fullmatch(
                r"(\[Image (?:\d+|Attachment)(?: in quoted message)?: original path )([^;\]]+)(.*\])",
                item,
            )
            if label:
                value = (
                    label[1] + existing_path(label[2], prefixes, copy, final) + label[3]
                )
        if value != item:
            changes += 1
        return value

    names = {r[1] for r in db.execute("PRAGMA table_info(conversation_events)")}
    if not {"payload", "conversation_ref", "seq"}.issubset(names):
        return 0
    filters = " OR ".join("instr(payload,?) > 0" for _ in prefixes)
    query = (
        f"SELECT conversation_ref,seq,payload FROM conversation_events WHERE {filters}"
    )
    for ref, seq, value in db.execute(query, prefixes):
        try:
            row = json.loads(value)
        except (ValueError, TypeError):
            continue
        updated = visit(row)
        if updated != row:
            db.execute(
                "UPDATE conversation_events SET payload=? WHERE conversation_ref=? AND seq=?",
                (
                    json.dumps(updated, ensure_ascii=False, separators=(",", ":")),
                    ref,
                    seq,
                ),
            )
    return changes


def verify_databases(copy, final=None, previous=None):
    count = media = 0
    rows = {}
    prefixes = ["/AstrBot/data/"]
    if previous and isinstance(previous, str):
        prefixes.extend(
            [
                previous.rstrip("/\\") + "/",
                previous.replace("/", "\\").rstrip("\\") + "\\",
            ]
        )
    for file in sorted(copy.rglob("*")):
        if (
            file.suffix.lower() not in {".sqlite3", ".db", ".sqlite"}
            or not file.is_file()
        ):
            continue
        rel = file.relative_to(copy)
        if rel.parts[0] in {"backups", "temp", "site-packages", "config_backups"}:
            continue
        with file.open("rb") as handle:
            is_db = handle.read(16) == b"SQLite format 3\0"
        if not is_db:
            if rel.as_posix() == "data_v4.db":
                raise TransferError(14)
            continue
        with closing(sqlite3.connect(file, timeout=5)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise TransferError(14)
            count += 1
            if rel.as_posix() == "data_v4.db" and final:
                with db:
                    media += adjust_history(db, copy, final, prefixes)
            tables = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            for table in (
                "platform_message_history",
                "personas",
                "conversations_v3",
                "conversation_events",
                "preferences",
                "cron_jobs",
                "stickers",
                "sightings",
                "documents",
            ):
                if table in tables:
                    rows[table] = (
                        rows.get(table, 0)
                        + db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    )
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise TransferError(13)
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise TransferError(14)
    return {"databases": count, "media": media, "rows": rows}


def transfer(home: Path, folder: Path, importing: bool):
    home = home.resolve()
    folder = folder.resolve(strict=True)
    data = home / "data"
    if not importing and not data.is_dir():
        raise TransferError(11)
    if importing:
        source = folder if (folder / "cmd_config.json").exists() else folder / "data"
        if source.is_symlink() or source.is_junction():
            raise TransferError(13)
        source = source.resolve()
        destination = data
        parent = home
    else:
        source = data.resolve()
        parent = folder
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        destination = folder / f"AstrBot-{stamp}"
    read_profile(source)
    if (
        destination.exists()
        or inside(destination, source)
        or inside(source, destination)
    ):
        raise TransferError(12)
    if importing and (source.parent / "desktop.lock").exists():
        try:
            with (source.parent / "desktop.lock").open("rb"):
                pass
        except PermissionError as exc:
            raise TransferError(13) from exc
    parent.mkdir(exist_ok=True, parents=True)
    previous = None
    manifest = source.parent / "astrbot-backup.json"
    if importing and manifest.is_file():
        metadata = json.loads(manifest.read_text("utf-8-sig"))
        previous = metadata.get("media_root")
    staging = parent / (".astrbot-transfer-" + uuid.uuid4().hex)
    staging.mkdir()
    try:
        copy = staging / "data"
        report = copy_checked(source, copy)
        read_profile(copy)
        report.update(verify_databases(copy, data if importing else None, previous))
        if importing:
            # Windows rename fails if a new directory appeared after preflight.
            if destination.exists():
                raise TransferError(12)
            copy.rename(destination)
        else:
            manifest = dict(report, format=1, media_root=source.as_posix())
            (staging / "astrbot-backup.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8"
            )
            staging.rename(destination)
        return report
    finally:
        # This private random staging tree is the only disposable directory.
        if (
            staging.exists()
            and staging.resolve().parent == parent
            and re.fullmatch(r"\.astrbot-transfer-[a-f0-9]{32}", staging.name)
        ):
            shutil.rmtree(staging)


if __name__ == "__main__":
    try:
        action = os.environ["ASTRBOT_TRANSFER_ACTION"]
        if action not in {"import", "export"}:
            raise TransferError(11)
        print(
            json.dumps(
                transfer(
                    Path(os.environ["ASTRBOT_DESKTOP_HOME"]),
                    Path(os.environ["ASTRBOT_TRANSFER_FOLDER"]),
                    action == "import",
                )
            )
        )
    except TransferError as exc:
        sys.exit(exc.code)
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        sys.exit(14)
