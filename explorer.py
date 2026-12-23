#!/usr/bin/env python3
"""faylik проводник — двухпанельный файловый менеджер: файлы компьютера и память телефона.

Правая панель работает с телефоном двумя способами:
  * Wi‑Fi: FTP‑сервер на телефоне (ftplib из стандартной библиотеки);
  * USB:  MTP через проводник Windows (mtp_bridge.ps1 + PowerShell).
Сервер слушает только 127.0.0.1 и защищён одноразовым токеном.

Запуск: python explorer.py [--port 8770] [--no-open]
"""

import argparse
import base64
import calendar
import concurrent.futures
import ftplib
import hashlib
import hmac
import http.client
import json
import os
import posixpath
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
PS_SCRIPT = BASE_DIR / "mtp_bridge.ps1"
CHUNK = 1024 * 1024
PARALLEL_FILES = 4
APP_TLS = threading.local()
MTP_TIMEOUT = 7200
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
BAD_NAME_CHARS = set('<>:"/\\|?*')
MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass


class UserError(Exception):
    """Ошибка, текст которой можно показать пользователю."""


# --------------------------------------------------------------------------
# Общее состояние
# --------------------------------------------------------------------------

STATE_LOCK = threading.Lock()
FTP_CREDS = {"value": None}

JOBS = {}
JOBS_LOCK = threading.Lock()

APP_APK = BASE_DIR / "faylik.apk"
PAIRS_FILE = Path(os.environ.get("FAYLIK_PAIRS_FILE") or (BASE_DIR / "faylik-pairs.json"))
APP_LOCK = threading.Lock()
APP_STATE = {
    "phone": None, "pair": None, "pairs": [],
    "auto": True, "auto_state": {"busy": False, "last": 0.0},
}
PAIR_TTL = 900
AUTO_DELAY = 3.0

SHARE_LOCK = threading.Lock()
SHARE_STATE = {"enabled": False, "code": "", "token": "", "fails": {}}
NET_LOCK = threading.Lock()
NET_STATE = {"pc": None, "saved": []}
WEB_HTML = BASE_DIR / "android" / "app" / "assets" / "web.html"


def lan_addresses():
    found = []

    def add(ip):
        if ip and not ip.startswith(("127.", "169.254.", "0.")) and ip not in found:
            found.append(ip)

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("10.255.255.255", 1))
            add(sock.getsockname()[0])
        finally:
            sock.close()
    except OSError:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass

    def rank(ip):
        if ip.startswith("192.168."):
            return 0
        if ip.startswith("10."):
            return 1
        if ip.startswith("172."):
            return 2
        return 3

    primary = found[:1]
    rest = sorted(found[1:], key=rank)
    return primary + rest


_PAIR_PAGE_STYLE = (
    ":root{color-scheme:light dark}*{box-sizing:border-box}"
    "body{margin:0;padding:20px 16px;background:#f4f2ed;color:#1b1a17;"
    "font:16px/1.5 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}"
    "main{max-width:520px;margin:0 auto;background:#fff;border:1px solid #e4e0d7;border-radius:14px;padding:20px}"
    "h1{font-size:21px;margin:0 0 4px}.sub{color:#77736a;font-size:13px;margin:0 0 16px}"
    ".btn{display:block;text-align:center;background:#2563eb;color:#fff;text-decoration:none;"
    "font-weight:600;padding:14px;border-radius:12px;margin:16px 0}"
    "ol{padding-left:20px;margin:12px 0}li{margin-bottom:8px}.mut{color:#77736a;font-size:13px}"
    "@media (prefers-color-scheme:dark){body{background:#15161a;color:#ecebe7}"
    "main{background:#1e2026;border-color:#2c2f37}.sub,.mut{color:#98968f}}"
)

PAIR_PAGE_VALID = (
    "<!doctype html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
    "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
    "<title>faylik — подключение</title><style>" + _PAIR_PAGE_STYLE + "</style></head><body><main>"
    "<h1>faylik</h1><p class=\"sub\">Доступ к памяти телефона с компьютера</p>"
    "<p>Чтобы компьютер увидел папки телефона, установите приложение:</p>"
    "<a class=\"btn\" href=\"/app.apk\">Скачать faylik (APK)</a>"
    "<ol><li>Откройте скачанный файл и разрешите установку, если телефон спросит.</li>"
    "<li>Откройте приложение <b>faylik</b> и разрешите доступ к памяти.</li>"
    "<li>Нажмите в приложении «Сканировать QR на компьютере» и сфотографируйте QR‑код на экране компьютера.</li></ol>"
    "<p class=\"mut\">Приложение уже установлено? Просто отсканируйте QR‑код на экране компьютера в приложении "
    "или нажмите «Назад» и отсканируйте его заново.</p>"
    "</main></body></html>"
)

PAIR_PAGE_EXPIRED = (
    "<!doctype html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
    "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
    "<title>faylik — код устарел</title><style>" + _PAIR_PAGE_STYLE + "</style></head><body><main>"
    "<h1>faylik</h1><p class=\"sub\">Доступ к памяти телефона с компьютера</p>"
    "<p>Срок действия этого QR‑кода истёк или он уже использован.</p>"
    "<p>Нажмите «Новый QR‑код» на странице проводника на компьютере и отсканируйте его снова.</p>"
    "</main></body></html>"
)


def get_ftp_creds():
    with STATE_LOCK:
        creds = FTP_CREDS["value"]
    if not creds:
        raise UserError("Сначала подключитесь к FTP‑серверу телефона")
    return creds


# --------------------------------------------------------------------------
# Локальная файловая система компьютера
# --------------------------------------------------------------------------

def validate_name(name):
    name = str(name or "").strip()
    if not name:
        raise UserError("Введите имя")
    if name in (".", "..") or any(ch in BAD_NAME_CHARS for ch in name) or any(ord(ch) < 32 for ch in name):
        raise UserError("Недопустимое имя: нельзя использовать \\ / : * ? \" < > |")
    if name.endswith("."):
        raise UserError("Имя не может заканчиваться точкой")
    return name


def validate_remote_name(name):
    name = str(name or "").strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name or any(ord(ch) < 32 for ch in name):
        raise UserError("Недопустимое имя для телефона")
    return name


def clean_local_name(raw):
    """Безопасное имя файла для сохранения на компьютер."""
    name = str(raw).replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch >= " " and ch != "\x7f")
    name = re.sub(r'[<>:"|?*]', "_", name).strip().rstrip(". ")
    if not name or name in (".", ".."):
        name = "file"
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.split(".")[0].upper() in RESERVED_NAMES:
        stem = "_" + stem
    tail = (len(ext) + 1) if dot else 0
    if len(stem) + tail > 160:
        stem = stem[: max(1, 160 - tail)]
    return f"{stem}.{ext}" if dot else stem


def list_drives():
    drives = []
    if os.name == "nt":
        try:
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for i in range(26):
                if mask & (1 << i):
                    drives.append(chr(ord("A") + i) + ":\\")
        except Exception:
            drives = []
        if not drives:
            for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
                root = letter + ":\\"
                if os.path.exists(root):
                    drives.append(root)
    else:
        drives.append("/")
    return drives


def drive_label(root):
    if os.name == "nt":
        letter = root.rstrip("\\")
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(261)
            ok = ctypes.windll.kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(root), buf, 261, None, None, None, None, 0
            )
            if ok and buf.value:
                return f"{buf.value} ({letter})"
        except Exception:
            pass
        return f"Диск {letter}"
    return root


def local_crumbs(path):
    parts = []
    cur = Path(path)
    while True:
        name = cur.name
        if not name:
            name = str(cur).rstrip("\\") or str(cur)
        parts.append({"name": name, "path": str(cur)})
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    parts.reverse()
    return [
        {"name": "Главная", "path": "@home"},
        {"name": "Компьютер", "path": "@drives"},
    ] + parts


def local_list(path):
    if path in ("", "@home"):
        entries = []

        def add(name, target):
            entries.append({"name": name, "path": target, "is_dir": True, "size": 0, "mtime": 0})

        add("Этот компьютер", "@drives")
        home = Path.home()
        add("Домашняя папка", str(home))
        for label, sub in (
            ("Рабочий стол", "Desktop"),
            ("Загрузки", "Downloads"),
            ("Документы", "Documents"),
            ("Изображения", "Pictures"),
            ("Видео", "Videos"),
        ):
            candidate = home / sub
            if candidate.is_dir():
                add(label, str(candidate))
        return {
            "ok": True, "path": "@home", "parent": None, "writable": False,
            "crumbs": [{"name": "Главная", "path": "@home"}], "entries": entries,
        }

    if path == "@drives":
        entries = []
        for root in list_drives():
            item = {"name": drive_label(root), "path": root, "is_dir": True, "size": 0, "mtime": 0}
            try:
                usage = shutil.disk_usage(root)
                item["total"] = int(usage.total)
                item["free"] = int(usage.free)
            except OSError:
                pass
            entries.append(item)
        return {
            "ok": True, "path": "@drives", "parent": "@home", "writable": False,
            "crumbs": [
                {"name": "Главная", "path": "@home"},
                {"name": "Этот компьютер", "path": "@drives"},
            ],
            "entries": entries,
        }

    try:
        p = Path(path)
    except (TypeError, ValueError):
        raise UserError("Некорректный путь")
    if not p.is_absolute():
        raise UserError("Некорректный путь")
    if not p.exists():
        raise UserError("Папка не найдена")
    if not p.is_dir():
        raise UserError("Это не папка")
    entries = []
    try:
        with os.scandir(p) as it:
            for entry in it:
                try:
                    st = entry.stat()
                    is_dir = entry.is_dir()
                except OSError:
                    continue
                entries.append({
                    "name": entry.name,
                    "path": str(Path(entry.path)),
                    "is_dir": is_dir,
                    "size": 0 if is_dir else st.st_size,
                    "mtime": int(st.st_mtime),
                })
    except PermissionError:
        raise UserError("Нет доступа к папке")
    except OSError as exc:
        raise UserError(f"Не удалось прочитать папку: {exc}")
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].casefold()))
    parent = p.parent
    parent_path = str(parent) if parent != p else "@drives"
    return {
        "ok": True, "path": str(p), "parent": parent_path, "writable": True,
        "crumbs": local_crumbs(p), "entries": entries,
    }


def local_mkdir(path, name):
    base = Path(str(path or ""))
    if not base.is_absolute() or not base.is_dir():
        raise UserError("Папка недоступна")
    name = validate_name(name)
    target = base / name
    if target.exists():
        raise UserError("Уже существует")
    try:
        target.mkdir()
    except OSError as exc:
        raise UserError(f"Не удалось создать папку: {exc}")
    return {"ok": True, "path": str(target)}


def local_rename(path, new_name):
    p = Path(str(path or ""))
    if not p.is_absolute() or not p.exists():
        raise UserError("Не найдено")
    if p.parent == p:
        raise UserError("Нельзя переименовать корень диска")
    new_name = validate_name(new_name)
    target = p.with_name(new_name)
    if target == p:
        return {"ok": True, "path": str(p)}
    if target.exists():
        raise UserError("Уже существует")
    try:
        p.rename(target)
    except OSError as exc:
        raise UserError(f"Не удалось переименовать: {exc}")
    return {"ok": True, "path": str(target)}


def _recycle_bin_delete(paths):
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    buf = "\0".join(paths) + "\0\0"
    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = 3  # FO_DELETE
    op.pFrom = buf
    op.pTo = None
    # FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOCONFIRMMKDIR | FOF_NOERRORUI
    op.fFlags = 0x0004 | 0x0010 | 0x0040 | 0x0200 | 0x0400
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    shell32.SHFileOperationW.restype = ctypes.c_int
    res = shell32.SHFileOperationW(ctypes.byref(op))
    if res != 0:
        raise OSError(f"код {res}")
    if op.fAnyOperationsAborted:
        raise OSError("операция прервана")


def local_delete(paths):
    if not isinstance(paths, list) or not paths:
        raise UserError("Ничего не выбрано")
    targets = []
    for raw in paths:
        p = Path(str(raw or ""))
        if not p.is_absolute():
            raise UserError("Некорректный путь")
        if p.parent == p:
            raise UserError("Нельзя удалить корень диска")
        if not p.exists():
            continue
        targets.append(str(p))
    if not targets:
        return {"ok": True, "deleted": 0, "recycled": True}
    if os.name == "nt":
        try:
            _recycle_bin_delete(targets)
        except Exception as exc:
            raise UserError(f"Не удалось удалить: {exc}")
        return {"ok": True, "deleted": len(targets), "recycled": True}
    for target in targets:
        pp = Path(target)
        try:
            if pp.is_dir() and not pp.is_symlink():
                shutil.rmtree(pp)
            else:
                pp.unlink()
        except OSError as exc:
            raise UserError(f"Не удалось удалить «{pp.name}»: {exc}")
    return {"ok": True, "deleted": len(targets), "recycled": False}


def unique_local_name(directory, name):
    if not (directory / name).exists():
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    for i in range(1, 1000):
        cand = f"{stem} ({i}).{ext}" if dot else f"{stem} ({i})"
        if not (directory / cand).exists():
            return cand
    suffix = secrets.token_hex(3)
    return f"{stem} ({suffix}).{ext}" if dot else f"{stem} ({suffix})"


def unique_local_name_tracked(directory, name, taken):
    key = str(directory)
    used = taken.setdefault(key, set())

    def busy(candidate):
        return candidate.casefold() in used or (directory / candidate).exists()

    if not busy(name):
        used.add(name.casefold())
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    for i in range(1, 1000):
        cand = f"{stem} ({i}).{ext}" if dot else f"{stem} ({i})"
        if not busy(cand):
            used.add(cand.casefold())
            return cand
    suffix = secrets.token_hex(3)
    cand = f"{stem} ({suffix}).{ext}" if dot else f"{stem} ({suffix})"
    used.add(cand.casefold())
    return cand


def expand_local_items(paths):
    out = []
    for raw in paths:
        p = Path(str(raw or ""))
        if not p.is_absolute():
            raise UserError("Некорректный путь")
        if p.is_dir():
            for root, dirs, files in os.walk(p):
                dirs.sort()
                files.sort()
                rel_root = Path(root).relative_to(p)
                for fname in files:
                    out.append((Path(root) / fname, (p.name, *rel_root.parts, fname)))
        elif p.is_file():
            out.append((p, (p.name,)))
        else:
            raise UserError(f"Не найдено: {p.name}")
    return out


def local_open(path):
    p = Path(str(path or ""))
    if not p.is_absolute() or not p.exists():
        raise UserError("Не найдено")
    if p.parent == p:
        raise UserError("Некорректный путь")
    try:
        if os.name == "nt":
            os.startfile(str(p))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
    except Exception as exc:
        raise UserError(f"Не удалось открыть: {exc}")
    return {"ok": True}


def local_reveal(path):
    p = Path(str(path or ""))
    if not p.is_absolute() or not p.exists():
        raise UserError("Не найдено")
    if p.parent == p:
        raise UserError("Корень диска открывается в Проводнике отдельной кнопкой")
    try:
        if os.name == "nt":
            subprocess.Popen(f'explorer /select,"{p}"')
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p.parent)])
    except Exception as exc:
        raise UserError(f"Не удалось показать в проводнике: {exc}")
    return {"ok": True}


def _norm_conflict(value):
    v = str(value or "").strip().lower()
    if v in ("ask", "replace", "copy", "skip"):
        return v
    return "copy"


def _same_local_path(a, b):
    try:
        return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))
    except OSError:
        return False


def local_transfer_start(data):
    op = str(data.get("op") or "")
    if op not in ("copy", "move"):
        raise UserError("Неизвестная операция")
    dest = Path(str(data.get("dest") or ""))
    if not dest.is_absolute() or not dest.is_dir():
        raise UserError("Сначала откройте папку на компьютере, куда вставить")
    items = data.get("items") or []
    if not isinstance(items, list) or not items:
        raise UserError("Ничего не выбрано")
    entries = []
    for raw in items:
        p = Path(str(raw or ""))
        if not p.is_absolute() or not p.exists():
            raise UserError("Файл не найден на компьютере")
        if p.parent == p:
            raise UserError("Нельзя перенести корень диска")
        target = dest / p.name
        conflict = False
        if target.exists() and not _same_local_path(p, target):
            conflict = True
        entries.append((str(p), p.name, conflict))
    conflicts = []
    for _, name, conflict in entries:
        if conflict and name not in conflicts:
            conflicts.append(name)
    mode = _norm_conflict(data.get("on_conflict"))
    if mode == "ask" and conflicts:
        return {"ok": True, "need_conflict": True, "conflicts": conflicts}
    skipped = 0
    if conflicts and mode == "skip":
        bad = set(conflicts)
        kept = [e for e in entries if not (e[2] and e[1] in bad)]
        skipped = len(entries) - len(kept)
        paths = [e[0] for e in kept]
        if not paths:
            return {"ok": True, "skipped": skipped}
    else:
        paths = [e[0] for e in entries]
        if conflicts and mode == "replace":
            targets = []
            for name in conflicts:
                t = dest / name
                if t.exists():
                    if t.is_dir():
                        for e in entries:
                            if e[1] == name and e[2]:
                                sp = Path(e[0])
                                if sp.exists() and not sp.is_dir():
                                    raise UserError(f"Не удалось заменить «{name}»: на компьютере уже есть папка с таким именем")
                    targets.append(str(t))
            if targets:
                local_delete(targets)
    job = new_job("local_" + op, len(paths))
    run_job(job, local_transfer_job, op, paths, str(dest))
    result = {"ok": True, "job": job["id"]}
    if skipped:
        result["skipped"] = skipped
    return result


def _local_copy_one(job, abort, src_path, target_path, size):
    src = Path(src_path)
    target = Path(target_path)
    if abort.is_set():
        raise UserError("Отменено")
    job_update(job, current=target.name)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(src, "rb") as fin, open(target, "wb") as fout:
            while True:
                if abort.is_set():
                    raise UserError("Отменено")
                chunk = fin.read(CHUNK)
                if not chunk:
                    break
                fout.write(chunk)
                job_add(job, bytes_done=len(chunk))
        try:
            shutil.copystat(src, target)
        except OSError:
            pass
    except UserError:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except OSError as exc:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise UserError(f"Не удалось скопировать «{src.name}»: {exc}")
    job_add(job, done=1)


def local_transfer_job(job, op, paths, dest_dir):
    dest = Path(dest_dir)
    if not dest.is_absolute() or not dest.is_dir():
        raise UserError("Папка назначения на компьютере недоступна")
    if op == "move":
        for raw in paths:
            src = Path(raw)
            if not src.exists():
                raise UserError(f"Не найдено: {src.name}")
            try:
                dest_c = dest.resolve()
                src_c = src.resolve()
            except OSError as exc:
                raise UserError(f"Не удалось обработать путь: {exc}")
            if src.is_dir() and (dest_c == src_c or src_c in dest_c.parents):
                raise UserError(f"Нельзя переместить папку «{src.name}» внутрь себя")
            if src.parent == dest:
                job_add(job, done=1)
                continue
            name = unique_local_name(dest, src.name)
            target = dest / name
            job_update(job, current=src.name)
            try:
                shutil.move(str(src), str(target))
            except OSError as exc:
                raise UserError(f"Не удалось переместить «{src.name}»: {exc}")
            job_add(job, done=1)
        return

    plan = []
    taken = {}
    for raw in paths:
        src = Path(raw)
        if not src.exists():
            raise UserError(f"Не найдено: {src.name}")
        try:
            dest_c = dest.resolve()
            src_c = src.resolve()
        except OSError as exc:
            raise UserError(f"Не удалось обработать путь: {exc}")
        if src.is_dir() and (dest_c == src_c or src_c in dest_c.parents):
            raise UserError(f"Нельзя скопировать папку «{src.name}» внутрь себя")
        name = unique_local_name_tracked(dest, src.name, taken)
        top = dest / name
        if src.is_file():
            plan.append((src, top))
        else:
            plan.append((None, top))
            for root, dirs, files in os.walk(src):
                dirs.sort()
                files.sort()
                rel_root = Path(root).relative_to(src)
                rel_dir = top / rel_root if rel_root != Path(".") else top
                if rel_root != Path("."):
                    plan.append((None, rel_dir))
                for d in dirs:
                    plan.append((None, rel_dir / d))
                for fname in files:
                    plan.append((Path(root) / fname, rel_dir / fname))
    for src_file, target in plan:
        if src_file is None:
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise UserError(f"Не удалось создать папку «{target.name}»: {exc}")
    tasks = []
    total_bytes = 0
    for src_file, target in plan:
        if src_file is None:
            continue
        try:
            size = src_file.stat().st_size
        except OSError:
            size = 0
        tasks.append((str(src_file), str(target), size))
        total_bytes += size
    job_update(job, total=len(tasks), bytes_total=total_bytes, bytes_done=0, current="")
    _parallel_files(job, tasks, _local_copy_one)


# --------------------------------------------------------------------------
# FTP-клиент (Wi‑Fi, FTP-сервер на телефоне)
# --------------------------------------------------------------------------

def _ftp_err(exc):
    text = str(exc).strip()
    return text if text else exc.__class__.__name__


def _ftp_check_path(path):
    if any(ch in path for ch in "\r\n\0"):
        raise UserError("Недопустимый путь")


def ftp_norm(path):
    path = str(path or "/").replace("\\", "/")
    if not path.startswith("/"):
        path = "/" + path
    p = posixpath.normpath(path)
    while p.startswith("//"):
        p = p[1:]
    if not p.startswith("/"):
        p = "/" + p
    if p != "/" and p.endswith("/"):
        p = p.rstrip("/") or "/"
    return p


class FtpSession:
    def __init__(self, creds):
        self.creds = creds
        self.ftp = None

    def __enter__(self):
        host = str(self.creds.get("host") or "").strip()
        if not host:
            raise UserError("Укажите адрес FTP‑сервера телефона")
        try:
            port = int(self.creds.get("port") or 2121)
        except (TypeError, ValueError):
            raise UserError("Некорректный порт FTP")
        user = str(self.creds.get("user") or "anonymous")
        password = str(self.creds.get("pass") or "")
        ftp = ftplib.FTP(timeout=15, encoding="utf-8")
        try:
            ftp.connect(host, port, timeout=15)
            ftp.login(user, password)
            try:
                ftp.set_pasv(True)
            except Exception:
                pass
        except ftplib.all_errors as exc:
            try:
                ftp.close()
            except Exception:
                pass
            raise UserError(f"Не удалось подключиться к FTP {host}:{port}: {_ftp_err(exc)}")
        self.ftp = ftp
        return ftp

    def __exit__(self, *exc):
        if self.ftp is not None:
            try:
                self.ftp.quit()
            except Exception:
                try:
                    self.ftp.close()
                except Exception:
                    pass
        return False


def parse_mlsd_time(value):
    if not value:
        return 0
    digits = re.sub(r"\D", "", str(value))[:14]
    if len(digits) < 14:
        return 0
    try:
        return int(calendar.timegm(time.strptime(digits, "%Y%m%d%H%M%S")))
    except ValueError:
        return 0


def parse_list_line(line):
    m = re.match(
        r"^([\-ld])([rwxstST\-]{9})\S*\s+\d+\s+\S+\s+\S+\s+(\d+)\s+([A-Za-z]{3})\s+(\d{1,2})\s+(\d{1,2}:\d{2}|\d{4})\s+(.+)$",
        line,
    )
    if m:
        is_dir = m.group(1) == "d"
        size = int(m.group(3))
        mon = MONTHS.get(m.group(4).lower(), 1)
        day = int(m.group(5))
        stamp = m.group(6)
        name = m.group(7)
        ts = 0
        try:
            if ":" in stamp:
                hh, mm = (int(x) for x in stamp.split(":"))
                now = time.localtime()
                ts = time.mktime((now.tm_year, mon, day, hh, mm, 0, 0, 0, -1))
                if ts > time.time() + 3600:
                    ts = time.mktime((now.tm_year - 1, mon, day, hh, mm, 0, 0, 0, -1))
            else:
                ts = time.mktime((int(stamp), mon, day, 0, 0, 0, 0, 0, -1))
        except (ValueError, OverflowError):
            ts = 0
        return {"name": name, "is_dir": is_dir, "size": 0 if is_dir else size, "mtime": int(ts)}

    m = re.match(
        r"^(\d{2})-(\d{2})-(\d{2,4})\s+(\d{1,2}):(\d{2})\s*(AM|PM)\s+(<DIR>|\d+)\s+(.+)$",
        line,
        re.IGNORECASE,
    )
    if m:
        mo, da, yr = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if yr < 100:
            yr += 2000
        hh, mm = int(m.group(4)) % 12, int(m.group(5))
        if m.group(6).upper() == "PM":
            hh += 12
        is_dir = m.group(7).upper() == "<DIR>"
        size = 0 if is_dir else int(m.group(7))
        try:
            ts = time.mktime((yr, mo, da, hh, mm, 0, 0, 0, -1))
        except (ValueError, OverflowError):
            ts = 0
        return {"name": m.group(8), "is_dir": is_dir, "size": size, "mtime": int(ts)}
    return None


def ftp_list_fallback(ftp, path):
    lines = []
    try:
        ftp.retrlines("LIST " + ("" if path == "/" else path), lines.append)
    except ftplib.all_errors as exc:
        raise UserError(f"Не удалось прочитать папку на телефоне: {_ftp_err(exc)}")
    entries = []
    for line in lines:
        info = parse_list_line(line)
        if not info or info["name"] in (".", ".."):
            continue
        info["path"] = posixpath.join(path, info["name"]) if path != "/" else "/" + info["name"]
        entries.append(info)
    if not entries and lines:
        for line in lines:
            name = line.strip()
            if name and name not in (".", ".."):
                entries.append({
                    "name": name,
                    "path": (path.rstrip("/") + "/" + name) if path != "/" else "/" + name,
                    "is_dir": False, "size": 0, "mtime": 0,
                })
    return entries


def ftp_list(ftp, path):
    path = ftp_norm(path)
    _ftp_check_path(path)
    entries = []
    try:
        for name, facts in ftp.mlsd(path):
            if name in (".", ".."):
                continue
            typ = str(facts.get("type") or "").lower()
            if typ in ("cdir", "pdir"):
                continue
            is_dir = typ == "dir"
            try:
                size = int(facts.get("size") or 0)
            except ValueError:
                size = 0
            entries.append({
                "name": name,
                "path": posixpath.join(path, name) if path != "/" else "/" + name,
                "is_dir": is_dir,
                "size": 0 if is_dir else size,
                "mtime": parse_mlsd_time(facts.get("modify")),
            })
    except (ftplib.error_perm, ftplib.error_proto, ftplib.error_temp):
        entries = ftp_list_fallback(ftp, path)
    except ftplib.all_errors as exc:
        raise UserError(f"Не удалось прочитать папку на телефоне: {_ftp_err(exc)}")
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].casefold()))
    return entries


def ftp_is_dir(ftp, path):
    try:
        ftp.cwd(path)
    except (ftplib.error_perm, ftplib.error_temp):
        return False
    except ftplib.all_errors:
        return False
    try:
        ftp.cwd("/")
    except Exception:
        pass
    return True


def ftp_unique_name(ftp, dir_path, name):
    try:
        existing = {e["name"].casefold() for e in ftp_list(ftp, dir_path)}
    except UserError:
        existing = set()
    if name.casefold() not in existing:
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    for i in range(1, 1000):
        cand = f"{stem} ({i}).{ext}" if dot else f"{stem} ({i})"
        if cand.casefold() not in existing:
            return cand
    suffix = secrets.token_hex(3)
    return f"{stem} ({suffix}).{ext}" if dot else f"{stem} ({suffix})"


def ftp_delete_one(ftp, path):
    path = ftp_norm(path)
    _ftp_check_path(path)
    if path == "/":
        raise UserError("Нельзя удалить корневую папку телефона")
    if ftp_is_dir(ftp, path):
        for e in ftp_list(ftp, path):
            ftp_delete_one(ftp, e["path"])
        try:
            ftp.rmd(path)
        except ftplib.all_errors as exc:
            raise UserError(f"Не удалось удалить папку «{posixpath.basename(path)}»: {_ftp_err(exc)}")
    else:
        try:
            ftp.delete(path)
        except ftplib.all_errors as exc:
            raise UserError(f"Не удалось удалить «{posixpath.basename(path)}»: {_ftp_err(exc)}")


def ftp_connect(data):
    host = str(data.get("host") or "").strip()
    if not host:
        raise UserError("Укажите адрес FTP‑сервера телефона")
    try:
        port = int(data.get("port") or 2121)
    except (TypeError, ValueError):
        raise UserError("Некорректный порт")
    if not (1 <= port <= 65535):
        raise UserError("Некорректный порт")
    creds = {
        "host": host,
        "port": port,
        "user": str(data.get("user") or ""),
        "pass": str(data.get("pass") or ""),
    }
    with FtpSession(creds) as ftp:
        entries = ftp_list(ftp, "/")
    with STATE_LOCK:
        FTP_CREDS["value"] = creds
    return {"ok": True, "path": "/", "entries": entries}


def ftp_collect(ftp, items):
    dirs = []
    files = []

    def walk(path, rel):
        for e in ftp_list(ftp, path):
            if e["is_dir"]:
                dirs.append(rel + (e["name"],))
                walk(e["path"], rel + (e["name"],))
            else:
                files.append((e["path"], rel + (e["name"],), e["size"]))

    for it in items:
        name = validate_remote_name(it.get("name") or "")
        path = ftp_norm(it.get("path") or "")
        _ftp_check_path(path)
        if path == "/":
            raise UserError("Нельзя скачать корневую папку телефона")
        if it.get("is_dir"):
            dirs.append((name,))
            walk(path, (name,))
        else:
            files.append((path, (name,), int(it.get("size") or 0)))
    return dirs, files


# --------------------------------------------------------------------------
# MTP-мост через проводник Windows
# --------------------------------------------------------------------------

PS_B64_PREFIX = "FAYLIK_JSON_B64:"
MTP_ERRORS = [
    ("Folder is not available", "Папка на телефоне недоступна"),
    ("Already exists on phone", "На телефоне уже есть файл или папка с таким именем"),
    ("Already exists on computer", "На компьютере уже есть файл или папка с таким именем"),
    ("Not found on phone", "На телефоне не найдено"),
    ("Copy from phone failed", "Не удалось скопировать с телефона: телефон отключён или передача прервалась"),
    ("Copy to phone failed", "Не удалось скопировать на телефон: телефон отключён или передача прервалась"),
    ("Local folder is not available", "Папка на компьютере недоступна"),
    ("Local file not found", "Файл на компьютере не найден"),
    ("Cannot read local item", "Не удалось прочитать файл на компьютере"),
    ("Delete failed", "Не удалось удалить"),
]


def _mtp_error_text(message):
    for en, ru in MTP_ERRORS:
        if en in message:
            rest = message.split(":", 1)[1].strip() if ":" in message else ""
            return ru + (f": {rest}" if rest else "")
    return message


def _mtp_command():
    if os.name == "nt":
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(PS_SCRIPT)]
    return ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(PS_SCRIPT)]


def _mtp_start(action, **params):
    payload = {"action": action}
    payload.update(params)
    fd, req_path = tempfile.mkstemp(prefix="faylik-mtp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
    except Exception:
        try:
            os.unlink(req_path)
        except OSError:
            pass
        raise
    try:
        proc = subprocess.Popen(
            _mtp_command() + [req_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError:
        try:
            os.unlink(req_path)
        except OSError:
            pass
        raise UserError("Не найден PowerShell — доступ по USB (MTP) недоступен")
    return proc, req_path


def _mtp_finish(proc, req_path, timeout=60):
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise UserError("PowerShell не ответил вовремя")
    finally:
        try:
            os.unlink(req_path)
        except OSError:
            pass
    text = out.decode("utf-8", errors="replace")
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith(PS_B64_PREFIX):
            try:
                return json.loads(base64.b64decode(line[len(PS_B64_PREFIX):]).decode("utf-8"))
            except Exception:
                break
    err_text = err.decode("utf-8", errors="replace").strip()
    detail = err_text.splitlines()[0][:300] if err_text else "нет ответа от PowerShell"
    raise UserError(f"Ошибка MTP‑моста: {detail}")


def _mtp_result(proc, req_path, timeout=60):
    result = _mtp_finish(proc, req_path, timeout)
    if not result.get("ok"):
        raise UserError(_mtp_error_text(str(result.get("error") or "Неизвестная ошибка MTP")))
    return result


def mtp_call(action, timeout=60, **params):
    proc, req_path = _mtp_start(action, **params)
    return _mtp_result(proc, req_path, timeout)


def mtp_devices():
    result = mtp_call("devices", timeout=60)
    devices = []
    for d in result.get("devices") or []:
        roots = [
            {"name": str(r.get("name") or ""), "path": str(r.get("path") or "")}
            for r in (d.get("roots") or []) if r.get("path")
        ]
        if roots:
            devices.append({"name": str(d.get("name") or "Телефон"), "roots": roots})
    return {"ok": True, "devices": devices}


# --------------------------------------------------------------------------
# Приложение faylik на телефоне (HTTP + QR-привязка)
# --------------------------------------------------------------------------

def _pairs_doc():
    try:
        data = json.loads(PAIRS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_pairs_doc(doc):
    try:
        tmp = PAIRS_FILE.with_name(PAIRS_FILE.name + ".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, PAIRS_FILE)
    except OSError:
        pass


def _load_pairs():
    try:
        data = _pairs_doc()
        raw = data.get("pairs") if isinstance(data, dict) else []
        pairs = []
        for p in raw or []:
            if isinstance(p, dict) and p.get("token") and p.get("url"):
                try:
                    last = float(p.get("last") or 0)
                except (TypeError, ValueError):
                    last = 0
                pairs.append({
                    "token": str(p.get("token")),
                    "name": str(p.get("name") or "Телефон")[:60],
                    "url": str(p.get("url")),
                    "last": last,
                })
        pairs.sort(key=lambda x: x.get("last", 0), reverse=True)
        return pairs[:10]
    except Exception:
        return []


def _save_pairs(pairs):
    doc = _pairs_doc()
    doc["pairs"] = pairs
    _save_pairs_doc(doc)


def _store_pair(phone):
    with APP_LOCK:
        pairs = [p for p in APP_STATE["pairs"]
                 if p.get("token") != phone["token"] and p.get("url") != phone["url"]]
        pairs.insert(0, {
            "token": phone["token"], "name": phone["name"],
            "url": phone["url"], "last": time.time(),
        })
        APP_STATE["pairs"] = pairs[:10]
        _save_pairs(APP_STATE["pairs"])


def _pair_public_id(token):
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()[:12]


def saved_pairs_public():
    with APP_LOCK:
        pairs = list(APP_STATE["pairs"])
        phone = APP_STATE["phone"]
    current_token = phone["token"] if phone else None
    out = []
    for p in pairs:
        parts = urllib.parse.urlsplit(p["url"])
        out.append({
            "id": _pair_public_id(p["token"]),
            "name": p["name"],
            "host": parts.hostname or p["url"],
            "url": p["url"],
            "last": p.get("last", 0),
            "current": p["token"] == current_token,
        })
    return out


def make_pair_code(server):
    code = secrets.token_hex(3)
    with APP_LOCK:
        APP_STATE["pair"] = {"code": code, "created": time.time()}
        phone = APP_STATE["phone"]
    urls = [f"{base}/pair/{code}" for base in server.base_urls]
    return {"ok": True, "code": code, "urls": urls, "paired": phone is not None}


def app_status():
    with APP_LOCK:
        phone = APP_STATE["phone"]
        auto = bool(APP_STATE["auto"])
        busy = bool(APP_STATE["auto_state"]["busy"])
    pairs = saved_pairs_public()
    if not phone:
        return {"ok": True, "paired": False, "pairs": pairs, "connecting": busy, "auto": auto}
    return {
        "ok": True, "paired": True, "name": phone["name"],
        "host": urllib.parse.urlsplit(phone["url"]).hostname,
        "pairs": pairs, "connecting": False, "auto": True,
    }


def app_disconnect():
    with APP_LOCK:
        APP_STATE["phone"] = None
        APP_STATE["pair"] = None
        APP_STATE["auto"] = False
    return {"ok": True}


def register_phone(data, server):
    code = str(data.get("code") or "").strip()
    url = str(data.get("url") or "").strip()
    token = str(data.get("token") or "").strip()
    name = str(data.get("name") or "Телефон").strip()[:60] or "Телефон"
    if not code or not token or len(token) > 200:
        raise UserError("Некорректные данные подключения")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or not parts.hostname or not parts.port:
        raise UserError("Некорректный адрес телефона")
    base = f"http://{parts.hostname}:{parts.port}"
    with APP_LOCK:
        pair = APP_STATE["pair"]
        if not pair or not hmac.compare_digest(pair["code"], code) or time.time() - pair["created"] > PAIR_TTL:
            raise UserError("QR-код устарел. Нажмите «Новый QR-код» на компьютере и отсканируйте его снова.")
        phone = {"url": base, "token": token, "name": name, "paired_at": time.time()}
        APP_STATE["phone"] = phone
        APP_STATE["pair"] = None
        APP_STATE["auto"] = True
    _store_pair(phone)
    return {"ok": True, "pc": server.base_urls[0] if server.base_urls else ""}


def _find_pair(pair_id=None):
    with APP_LOCK:
        pairs = sorted(APP_STATE["pairs"], key=lambda p: p.get("last", 0), reverse=True)
    if pair_id:
        for p in pairs:
            if _pair_public_id(p["token"]) == str(pair_id):
                return p
        raise UserError("Сохранённое подключение не найдено")
    if not pairs:
        raise UserError("Нет сохранённых подключений")
    return pairs[0]


def _probe_pair(pair, timeout=4):
    conn = _app_connect(pair, timeout)
    target = "/api/info?" + urllib.parse.urlencode([("token", pair["token"])])
    try:
        conn.request("GET", target)
        resp = conn.getresponse()
        data = resp.read()
    except (OSError, http.client.HTTPException):
        raise UserError(
            "телефон не отвечает. Убедитесь, что приложение faylik запущено и сервер в нём включён, "
            "а телефон в той же сети Wi‑Fi."
        )
    finally:
        conn.close()
    try:
        obj = json.loads(data.decode("utf-8"))
    except Exception:
        raise UserError("телефон вернул непонятный ответ.")
    if not obj.get("ok"):
        if resp.status == 403:
            raise UserError("сохранённое подключение устарело — отсканируйте новый QR‑код.")
        raise UserError(str(obj.get("error") or "телефон отклонил подключение"))
    return str(obj.get("name") or pair.get("name") or "Телефон").strip()[:60] or "Телефон"


def _activate_pair(pair, name=None, only_if_free=False, ignore_code=False):
    phone = {
        "url": pair["url"],
        "token": pair["token"],
        "name": (name or pair.get("name") or "Телефон")[:60],
        "paired_at": time.time(),
    }
    with APP_LOCK:
        if only_if_free:
            active = APP_STATE["pair"]
            if APP_STATE["phone"] or not APP_STATE["auto"] or \
                    (not ignore_code and active and time.time() - active["created"] <= PAIR_TTL):
                return None
        APP_STATE["phone"] = phone
        APP_STATE["pair"] = None
        APP_STATE["auto"] = True
    _store_pair(phone)
    return phone


def connect_saved(pair_id=None, timeout=4):
    pair = _find_pair(pair_id)
    label = pair.get("name") or "Телефон"
    try:
        name = _probe_pair(pair, timeout)
    except UserError as exc:
        raise UserError(f"«{label}»: {exc}")
    _activate_pair(pair, name)
    return app_status()


def forget_pair(pair_id):
    pid = str(pair_id or "").strip()
    if not pid:
        raise UserError("Не выбрано сохранённое подключение")
    with APP_LOCK:
        before = APP_STATE["pairs"]
        pairs = [p for p in before if _pair_public_id(p["token"]) != pid]
        if len(pairs) == len(before):
            raise UserError("Сохранённое подключение не найдено")
        APP_STATE["pairs"] = pairs
        phone = APP_STATE["phone"]
        if phone and _pair_public_id(phone["token"]) == pid:
            APP_STATE["phone"] = None
            APP_STATE["pair"] = None
        _save_pairs(pairs)
    return app_status()


def _kick_autoconnect(force=False):
    now = time.time()
    with APP_LOCK:
        if APP_STATE["phone"] or not APP_STATE["auto"] or not APP_STATE["pairs"]:
            return False
        pair = APP_STATE["pair"]
        if not force and pair and now - pair["created"] <= PAIR_TTL:
            return False
        state = APP_STATE["auto_state"]
        if state["busy"] or (not force and now - state["last"] < AUTO_DELAY):
            return False
        state["busy"] = True
        state["last"] = now
        target = dict(sorted(APP_STATE["pairs"], key=lambda p: p.get("last", 0), reverse=True)[0])
    threading.Thread(target=_autoconnect_worker, args=(target, force), daemon=True).start()
    return True


def _autoconnect_worker(pair, force=False):
    try:
        name = _probe_pair(pair, timeout=2)
        _activate_pair(pair, name, only_if_free=True, ignore_code=force)
    except Exception:
        pass
    finally:
        with APP_LOCK:
            APP_STATE["auto_state"]["busy"] = False


def phone_hello(data, server):
    token = str(data.get("token") or "").strip()
    url = str(data.get("url") or "").strip()
    name = str(data.get("name") or "Телефон").strip()[:60] or "Телефон"
    if not token or len(token) > 200:
        raise UserError("Некорректные данные подключения")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or not parts.hostname or not parts.port:
        raise UserError("Некорректный адрес телефона")
    base = f"http://{parts.hostname}:{parts.port}"
    pair = None
    phone = None
    with APP_LOCK:
        phone = APP_STATE["phone"]
        if phone and phone["token"] == token:
            phone["url"] = base
            phone["name"] = name
        known = phone is not None and phone["token"] == token
        for p in APP_STATE["pairs"]:
            if p["token"] == token:
                p["url"] = base
                p["name"] = name
                p["last"] = time.time()
                pair = dict(p)
                known = True
                break
        if not known:
            raise UserError("Телефон не привязан к этому компьютеру. Отсканируйте QR‑код на компьютере.")
        if pair:
            APP_STATE["pairs"].sort(key=lambda p: p.get("last", 0), reverse=True)
            _save_pairs(APP_STATE["pairs"])
    if pair and phone is None:
        _kick_autoconnect(force=True)
    return {"ok": True, "pc": server.base_urls[0] if server.base_urls else ""}


def app_phone():
    with APP_LOCK:
        phone = APP_STATE["phone"]
    if not phone:
        raise UserError("Телефон не подключён. Откройте вкладку «Приложение» и отсканируйте QR‑код приложением faylik на телефоне.")
    return phone


def _app_error_text(exc):
    text = str(exc).strip()
    return text if text else exc.__class__.__name__


def _app_set_nodelay(sock):
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


def _app_connect(phone, timeout=20):
    parts = urllib.parse.urlsplit(phone["url"])
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    try:
        conn.connect()
        if conn.sock is not None:
            _app_set_nodelay(conn.sock)
            try:
                conn.sock.settimeout(timeout)
            except OSError:
                pass
    except (OSError, http.client.HTTPException):
        try:
            conn.close()
        except Exception:
            pass
    return conn


def _app_conn_key(phone):
    return phone["url"] + "|" + phone["token"]


def _app_tls_conns():
    cache = getattr(APP_TLS, "conns", None)
    if cache is None:
        cache = {}
        APP_TLS.conns = cache
    return cache


def _app_drop_conn(phone):
    cache = _app_tls_conns()
    conn = cache.pop(_app_conn_key(phone), None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def _app_conn(phone, timeout=120):
    """Соединение с телефоном из кэша потока (keep-alive); при необходимости подключается."""
    cache = _app_tls_conns()
    key = _app_conn_key(phone)
    conn = cache.get(key)
    if conn is not None:
        conn.timeout = timeout
        if conn.sock is not None:
            try:
                conn.sock.settimeout(timeout)
                _app_set_nodelay(conn.sock)
            except OSError:
                _app_drop_conn(phone)
                conn = None
        else:
            try:
                conn.close()
            except Exception:
                pass
            cache.pop(key, None)
            conn = None
    if conn is None:
        parts = urllib.parse.urlsplit(phone["url"])
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
        cache[key] = conn
    if conn.sock is None:
        try:
            conn.connect()
            if conn.sock is not None:
                _app_set_nodelay(conn.sock)
                try:
                    conn.sock.settimeout(timeout)
                except OSError:
                    pass
        except (OSError, http.client.HTTPException):
            cache.pop(key, None)
            try:
                conn.close()
            except Exception:
                pass
            raise
    return conn


def _app_real_dir(path):
    path = str(path or "").strip()
    if not path or path.startswith("@"):
        raise UserError("Откройте папку внутри памяти телефона (например, «Внутренняя память»)")
    return posixpath.normpath(path)


def _is_net_phone(phone):
    return bool(phone and phone.get("kind") == "net")


def _device_place(phone):
    return "на компьютере" if _is_net_phone(phone) else "на телефоне"


def _device_noun(phone):
    return "Компьютер" if _is_net_phone(phone) else "Телефон"


def _remote_real_dir(phone, path):
    if _is_net_phone(phone):
        p = str(path or "").strip()
        if not p or p.startswith("@"):
            raise UserError("Откройте папку на другом компьютере (диск или «Домашнюю папку»)")
        return p
    return _app_real_dir(path)


def _join_remote(phone, base, name):
    if _is_net_phone(phone):
        b = str(base)
        if (len(b) >= 2 and b[1] == ":") or "\\" in b:
            return b.rstrip("\\/") + "\\" + name
        return b.rstrip("/") + "/" + name
    return posixpath.join(base, name)


def app_json(phone, method, endpoint, params=None, timeout=25):
    items = list(params or [])
    items.append(("token", phone["token"]))
    target = endpoint + "?" + urllib.parse.urlencode(items)
    data = None
    attempt = 0
    while True:
        had = False
        try:
            cache = _app_tls_conns()
            key = _app_conn_key(phone)
            cached = cache.get(key)
            had = cached is not None and cached.sock is not None
            conn = _app_conn(phone, timeout)
            conn.request(method, target)
            resp = conn.getresponse()
            data = resp.read()
            if resp.will_close:
                _app_drop_conn(phone)
            break
        except (OSError, http.client.HTTPException) as exc:
            _app_drop_conn(phone)
            if attempt == 0 and had:
                attempt += 1
                continue
            if _is_net_phone(phone):
                raise UserError(
                    f"Компьютер не отвечает ({_app_error_text(exc)}). Проверьте, что на том компьютере "
                    "запущен проводник faylik с включённым доступом и устройства в одной сети."
                )
            raise UserError(
                f"Телефон не отвечает ({_app_error_text(exc)}). Проверьте, что приложение faylik открыто "
                "и телефон в той же сети Wi‑Fi."
            )
    try:
        obj = json.loads(data.decode("utf-8"))
    except Exception:
        raise UserError(f"{_device_noun(phone)} вернул непонятный ответ")
    if not obj.get("ok"):
        raise UserError(str(obj.get("error") or "Ошибка на телефоне"))
    return obj


def app_list(path, phone=None):
    phone = phone or app_phone()
    data = app_json(phone, "GET", "/api/list", [("path", path)])
    entries = []
    for e in data.get("entries") or []:
        item = {
            "name": str(e.get("name") or ""),
            "path": str(e.get("path") or ""),
            "is_dir": bool(e.get("is_dir")),
            "size": int(e.get("size") or 0),
            "mtime": int(e.get("mtime") or 0),
        }
        if isinstance(e.get("total"), (int, float)) and isinstance(e.get("free"), (int, float)):
            item["total"] = int(e.get("total") or 0)
            item["free"] = int(e.get("free") or 0)
        entries.append(item)
    entries = [e for e in entries if e["name"] and e["path"]]
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].casefold()))
    result = {"ok": True, "path": data.get("path") or path, "entries": entries}
    if isinstance(data.get("total"), (int, float)) and isinstance(data.get("free"), (int, float)):
        result["total"] = int(data.get("total") or 0)
        result["free"] = int(data.get("free") or 0)
    return result


def app_mkdir(path, name, phone=None):
    name = validate_remote_name(name)
    phone = phone or app_phone()
    target = _remote_real_dir(phone, path)
    data = app_json(phone, "POST", "/api/mkdir", [("path", target), ("name", name)])
    return {"ok": True, "path": data.get("path") or ""}


def app_rename(path, new_name, phone=None):
    new_name = validate_remote_name(new_name)
    phone = phone or app_phone()
    target = _remote_real_dir(phone, path)
    app_json(phone, "POST", "/api/rename", [("path", target), ("new_name", new_name)])
    return {"ok": True}


def app_delete(dir_path, names, phone=None):
    if not isinstance(names, list) or not names:
        raise UserError("Ничего не выбрано")
    phone = phone or app_phone()
    base = _remote_real_dir(phone, dir_path)
    params = []
    for name in names:
        name = validate_remote_name(name)
        params.append(("path", _join_remote(phone, base, name)))
    app_json(phone, "POST", "/api/delete", params, timeout=120)
    return {"ok": True}


def app_collect(phone, items):
    dirs = []
    files = []

    def walk(path, rel):
        data = app_json(phone, "GET", "/api/list", [("path", path)])
        for e in data.get("entries") or []:
            name = str(e.get("name") or "")
            epath = str(e.get("path") or "")
            if not name or not epath:
                continue
            if e.get("is_dir"):
                dirs.append(rel + (name,))
                walk(epath, rel + (name,))
            else:
                files.append((epath, rel + (name,), int(e.get("size") or 0)))

    for it in items:
        name = validate_remote_name(it.get("name") or "")
        path = str(it.get("path") or "")
        if not path or path.startswith("@"):
            raise UserError("Нельзя скачать корень памяти телефона — откройте нужную папку")
        if it.get("is_dir"):
            dirs.append((name,))
            walk(path, (name,))
        else:
            files.append((path, (name,), int(it.get("size") or 0)))
    return dirs, files


def _app_upload_conflicts(phone, dest, files):
    cache = {}
    out = []
    seen = set()
    for src, rel in files:
        remote_dir = dest
        for part in rel[:-1]:
            remote_dir = _join_remote(phone, remote_dir, part)
        info = cache.get(remote_dir)
        if info is None:
            info = {}
            try:
                data = app_json(phone, "GET", "/api/list", [("path", remote_dir)])
                for e in data.get("entries") or []:
                    nm = str(e.get("name") or "")
                    if nm:
                        info[nm] = bool(e.get("is_dir"))
            except UserError:
                info = {}
            cache[remote_dir] = info
        if rel[-1] in info:
            key = (remote_dir, rel[-1])
            if key in seen:
                continue
            seen.add(key)
            out.append({"dir": remote_dir, "name": rel[-1],
                        "is_dir": info[rel[-1]], "display": "/".join(rel)})
    return out


def _app_upload_one(job, abort, phone, src_path, remote_dir, name, size):
    if abort.is_set():
        raise UserError("Отменено")
    src = Path(src_path)
    target = "/api/upload?" + urllib.parse.urlencode([
        ("token", phone["token"]), ("path", remote_dir), ("name", name),
    ])
    job_update(job, current=name)
    attempt = 0
    while True:
        if abort.is_set():
            raise UserError("Отменено")
        sent = 0
        try:
            conn = _app_conn(phone, 120)
            conn.putrequest("POST", target)
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(size))
            conn.endheaders()
            with open(src, "rb") as fh:
                while True:
                    if abort.is_set():
                        raise UserError("Отменено")
                    chunk = fh.read(CHUNK)
                    if not chunk:
                        break
                    conn.send(chunk)
                    sent += len(chunk)
                    job_add(job, bytes_done=len(chunk))
            resp = conn.getresponse()
            data = resp.read()
        except UserError:
            _app_drop_conn(phone)
            if sent:
                job_add(job, bytes_done=-sent)
            raise
        except (OSError, http.client.HTTPException) as exc:
            _app_drop_conn(phone)
            if sent:
                job_add(job, bytes_done=-sent)
            if attempt == 0 and not abort.is_set():
                attempt += 1
                continue
            raise UserError(f"Не удалось отправить «{name}»: {_app_error_text(exc)}")
        _app_drop_conn(phone)
        try:
            obj = json.loads(data.decode("utf-8"))
        except Exception:
            raise UserError(f"{_device_noun(phone)} вернул непонятный ответ при отправке «{name}»")
        if not obj.get("ok"):
            raise UserError(str(obj.get("error") or f"Не удалось отправить «{name}»"))
        job_add(job, done=1)
        return


def app_upload_job(job, phone, files, dest_dir):
    dest = _remote_real_dir(phone, dest_dir)
    made = set()
    tasks = []
    total_bytes = 0
    for src, rel in files:
        try:
            size = src.stat().st_size
        except OSError as exc:
            raise UserError(f"Не удалось прочитать «{rel[-1]}»: {exc}")
        remote_dir = dest
        for part in rel[:-1]:
            remote_dir = _join_remote(phone, remote_dir, part)
            if remote_dir not in made:
                parent_dir, base_name = _phone_split(remote_dir)
                try:
                    app_json(phone, "POST", "/api/mkdir", [
                        ("path", parent_dir),
                        ("name", base_name),
                    ])
                except UserError as exc:
                    if "Уже существует" not in str(exc):
                        raise UserError(f"Не удалось создать папку «{part}» {_device_place(phone)}: {exc}")
                made.add(remote_dir)
        tasks.append((str(src), remote_dir, rel[-1], size))
        total_bytes += size
    job_update(job, total=len(tasks), bytes_total=total_bytes, bytes_done=0, current="")
    _parallel_files(job, tasks, lambda job_, abort, src_path, remote_dir, name, size: _app_upload_one(
        job_, abort, phone, src_path, remote_dir, name, size))


def _app_download_one(job, abort, phone, remote, final_path, size):
    if abort.is_set():
        raise UserError("Отменено")
    final = Path(final_path)
    local_dir = final.parent
    name = final.name
    target = "/api/file?" + urllib.parse.urlencode([
        ("token", phone["token"]), ("path", remote),
    ])
    job_update(job, current=name)
    tmp = local_dir / f".{uuid.uuid4().hex}.part"
    attempt = 0
    while True:
        if abort.is_set():
            raise UserError("Отменено")
        received = 0
        try:
            conn = _app_conn(phone, 120)
            conn.request("GET", target)
            resp = conn.getresponse()
            if resp.status != 200:
                body = resp.read()
                try:
                    msg = json.loads(body.decode("utf-8")).get("error") or f"ошибка {resp.status}"
                except Exception:
                    msg = f"ошибка {resp.status}"
                if resp.will_close:
                    _app_drop_conn(phone)
                raise UserError(f"Не удалось скачать «{name}»: {msg}")
            try:
                with open(tmp, "wb") as fh:
                    while True:
                        if abort.is_set():
                            raise UserError("Отменено")
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        fh.write(chunk)
                        received += len(chunk)
                        job_add(job, bytes_done=len(chunk))
                os.replace(tmp, final)
            except UserError:
                raise
            except (OSError, http.client.HTTPException) as exc:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise UserError(f"Не удалось сохранить «{name}»: {_app_error_text(exc)}")
            if resp.will_close:
                _app_drop_conn(phone)
            job_add(job, done=1)
            return
        except UserError:
            _app_drop_conn(phone)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            if received:
                job_add(job, bytes_done=-received)
            raise
        except (OSError, http.client.HTTPException) as exc:
            _app_drop_conn(phone)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            if received:
                job_add(job, bytes_done=-received)
            if attempt == 0 and not abort.is_set():
                attempt += 1
                continue
            raise UserError(f"Не удалось скачать «{name}»: {_app_error_text(exc)}")


def app_download_job(job, phone, items, dest_dir, dirs=None, files=None, on_conflict="copy"):
    dest = Path(dest_dir)
    if not dest.is_absolute() or not dest.is_dir():
        raise UserError("Папка назначения на компьютере недоступна")
    if dirs is None or files is None:
        dirs, files = app_collect(phone, items)
    job_update(job, total=len(files))
    for rel in dirs:
        local_parts = [clean_local_name(p) for p in rel]
        try:
            dest.joinpath(*local_parts).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise UserError(f"Не удалось создать папку на компьютере: {exc}")
    taken = {}
    mode = _norm_conflict(on_conflict)
    tasks = []
    total_bytes = 0
    for remote, rel, size in files:
        name = clean_local_name(rel[-1])
        local_parts = [clean_local_name(p) for p in rel[:-1]]
        local_dir = dest.joinpath(*local_parts) if local_parts else dest
        try:
            local_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise UserError(f"Не удалось создать папку на компьютере: {exc}")
        if mode == "replace":
            final = local_dir / name
            if final.exists() and final.is_dir():
                raise UserError(f"Не удалось заменить «{name}»: на компьютере уже есть папка с таким именем")
        else:
            final = local_dir / unique_local_name_tracked(local_dir, name, taken)
        tasks.append((remote, str(final), int(size or 0)))
        total_bytes += int(size or 0)
    job_update(job, bytes_total=total_bytes, bytes_done=0, current="")
    _parallel_files(job, tasks, lambda job_, abort, remote, final_path, size: _app_download_one(
        job_, abort, phone, remote, final_path, size))


def _phone_split(path):
    clean = str(path or "").strip().rstrip("/\\")
    idx = max(clean.rfind("/"), clean.rfind("\\"))
    if idx < 0:
        return "", clean
    parent = clean[:idx]
    if not parent and clean.startswith("/"):
        parent = "/"
    if len(parent) == 2 and parent[1] == ":":
        parent += "\\"
    return parent, clean[idx + 1:]


def _app_path_is_dir(phone, path):
    parent, base = _phone_split(path)
    if not base or not parent:
        return None
    try:
        data = app_json(phone, "GET", "/api/list", [("path", parent)])
    except UserError:
        return None
    for e in data.get("entries") or []:
        if str(e.get("name") or "") == base:
            return bool(e.get("is_dir"))
    return None


def app_transfer(op, items, dest_dir, on_conflict="copy", phone=None):
    if op not in ("copy", "move"):
        raise UserError("Неизвестная операция")
    phone = phone or app_phone()
    dest = _remote_real_dir(phone, dest_dir)
    if not isinstance(items, list) or not items:
        raise UserError("Ничего не выбрано")
    paths = []
    for raw in items:
        p = str(raw or "").strip()
        if not p or p.startswith("@"):
            raise UserError(f"Некорректный путь {_device_place(phone)}")
        paths.append(p)
    mode = _norm_conflict(on_conflict)
    try:
        listing = app_json(phone, "GET", "/api/list", [("path", dest)])
        existing = {}
        for e in listing.get("entries") or []:
            nm = str(e.get("name") or "")
            if nm:
                existing[nm] = bool(e.get("is_dir"))
    except UserError:
        existing = {}
    conflicts = []
    conflict_dirs = {}
    for p in paths:
        parent, base = _phone_split(p)
        if not base or parent == dest:
            continue
        if base in existing and base not in conflict_dirs:
            conflict_dirs[base] = existing[base]
            conflicts.append(base)
    skipped = 0
    if mode == "ask" and conflicts:
        return {"ok": True, "need_conflict": True, "conflicts": conflicts}
    if conflicts and mode == "skip":
        kept = []
        for p in paths:
            parent, base = _phone_split(p)
            if parent != dest and base in conflict_dirs:
                continue
            kept.append(p)
        skipped = len(paths) - len(kept)
        paths = kept
    elif conflicts and mode == "replace":
        dir_names = set(n for n, is_dir in conflict_dirs.items() if is_dir)
        if dir_names:
            by_base = {}
            for p in paths:
                parent, base = _phone_split(p)
                if base in dir_names and base not in by_base:
                    by_base[base] = p
            for name, p in by_base.items():
                if _app_path_is_dir(phone, p) is False:
                    raise UserError(f"Не удалось заменить «{name}»: {_device_place(phone)} уже есть папка с таким именем")
        del_params = [("path", _join_remote(phone, dest, name)) for name in conflicts]
        if del_params:
            app_json(phone, "POST", "/api/delete", del_params, timeout=120)
    processed = 0
    if paths:
        params = [("dest_dir", dest)]
        for p in paths:
            params.append(("path", p))
        data = app_json(phone, "POST", "/api/" + op, params, timeout=300)
        processed = int(data.get("processed") or 0)
    result = {"ok": True, "processed": processed}
    if skipped:
        result["skipped"] = skipped
    return result


def delete_phone_sources(backend, items, source_dir=""):
    if backend in ("app", "net"):
        phone = net_phone() if backend == "net" else app_phone()
        params = []
        for it in items:
            path = str(it.get("path") or "")
            if path and not path.startswith("@"):
                params.append(("path", path))
        if params:
            app_json(phone, "POST", "/api/delete", params, timeout=300)
        return
    if backend == "ftp":
        creds = get_ftp_creds()
        with FtpSession(creds) as ftp:
            for it in items:
                path = str(it.get("path") or "")
                if path:
                    ftp_delete_one(ftp, path)
        return
    if backend == "mtp":
        names = [str(it.get("name") or "") for it in items if it.get("name")]
        if names and source_dir:
            mtp_call("delete", timeout=300, dir=str(source_dir), names=names)
        return
    raise UserError("Неизвестный способ подключения")


# --------------------------------------------------------------------------
# Единые операции с телефоном
# --------------------------------------------------------------------------

def phone_size(backend, path):
    path = str(path or "").strip()
    if backend in ("app", "net"):
        phone = net_phone() if backend == "net" else app_phone()
        target = _remote_real_dir(phone, path)
        data = app_json(phone, "GET", "/api/size", [("path", target)], timeout=300)
        return {
            "ok": True,
            "size": int(data.get("size") or 0),
            "files": int(data.get("files") or 0),
            "dirs": int(data.get("dirs") or 0),
        }
    if backend == "ftp":
        creds = get_ftp_creds()
        root = ftp_norm(path or "/")
        total = {"size": 0, "files": 0, "dirs": 0}
        with FtpSession(creds) as ftp:
            stack = [root]
            while stack:
                cur = stack.pop()
                try:
                    entries = ftp_list(ftp, cur)
                except UserError:
                    if cur == root:
                        raise
                    continue
                for e in entries:
                    if e.get("is_dir"):
                        total["dirs"] += 1
                        stack.append(ftp_norm(posixpath.join(cur, str(e.get("name") or ""))))
                    else:
                        total["files"] += 1
                        total["size"] += int(e.get("size") or 0)
        return {"ok": True, "size": total["size"], "files": total["files"], "dirs": total["dirs"]}
    if backend == "mtp":
        raise UserError("Подсчёт размера недоступен для USB (MTP)")
    raise UserError("Неизвестный способ подключения")


def phone_list(backend, path):
    if backend == "ftp":
        creds = get_ftp_creds()
        with FtpSession(creds) as ftp:
            path = ftp_norm(path)
            entries = ftp_list(ftp, path)
        return {"ok": True, "path": path, "entries": entries}
    if backend == "mtp":
        path = str(path or "").strip()
        if not path or path.startswith("@"):
            raise UserError("Сначала выберите память телефона")
        result = mtp_call("list", timeout=90, path=path)
        entries = []
        for e in result.get("entries") or []:
            entries.append({
                "name": str(e.get("name") or ""),
                "path": str(e.get("path") or ""),
                "is_dir": bool(e.get("is_dir")),
                "size": int(e.get("size") or 0),
                "mtime": int(e.get("mtime") or 0),
            })
        entries = [e for e in entries if e["name"] and e["path"]]
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].casefold()))
        return {"ok": True, "path": path, "entries": entries}
    if backend == "app":
        return app_list(str(path or "@root"))
    if backend == "net":
        return app_list(str(path or "@root"), net_phone())
    raise UserError("Неизвестный способ подключения")


def phone_mkdir(backend, path, name):
    name = validate_remote_name(name)
    if backend == "ftp":
        creds = get_ftp_creds()
        target = posixpath.join(ftp_norm(path), name)
        _ftp_check_path(target)
        with FtpSession(creds) as ftp:
            try:
                ftp.mkd(target)
            except ftplib.all_errors as exc:
                msg = _ftp_err(exc)
                if "exist" in msg.lower() or "550" in msg:
                    raise UserError("Уже существует")
                raise UserError(f"Не удалось создать папку: {msg}")
        return {"ok": True, "path": target}
    if backend == "mtp":
        mtp_call("mkdir", timeout=90, path=str(path), name=name)
        return {"ok": True}
    if backend == "app":
        return app_mkdir(path, name)
    if backend == "net":
        return app_mkdir(path, name, net_phone())
    raise UserError("Неизвестный способ подключения")


def phone_rename(backend, path, new_name):
    new_name = validate_remote_name(new_name)
    if backend == "ftp":
        creds = get_ftp_creds()
        path = ftp_norm(path)
        if path == "/":
            raise UserError("Нельзя переименовать корневую папку")
        target = posixpath.join(posixpath.dirname(path), new_name)
        if target == path:
            return {"ok": True, "path": path}
        _ftp_check_path(target)
        with FtpSession(creds) as ftp:
            try:
                ftp.rename(path, target)
            except ftplib.all_errors as exc:
                msg = _ftp_err(exc)
                if "exist" in msg.lower():
                    raise UserError("Уже существует")
                raise UserError(f"Не удалось переименовать: {msg}")
        return {"ok": True, "path": target}
    if backend == "mtp":
        raise UserError("Переименование по USB (MTP) недоступно — переименуйте на телефоне или работайте через Wi‑Fi (FTP)")
    if backend == "app":
        return app_rename(path, new_name)
    if backend == "net":
        return app_rename(path, new_name, net_phone())
    raise UserError("Неизвестный способ подключения")


def phone_delete(backend, dir_path, names):
    if not isinstance(names, list) or not names:
        raise UserError("Ничего не выбрано")
    names = [str(n) for n in names]
    if backend == "ftp":
        creds = get_ftp_creds()
        base = ftp_norm(dir_path)
        with FtpSession(creds) as ftp:
            for name in names:
                validate_remote_name(name)
                ftp_delete_one(ftp, posixpath.join(base, name))
        return {"ok": True}
    if backend == "mtp":
        mtp_call("delete", timeout=300, dir=str(dir_path), names=names)
        return {"ok": True}
    if backend == "app":
        return app_delete(dir_path, names)
    if backend == "net":
        return app_delete(dir_path, names, net_phone())
    raise UserError("Неизвестный способ подключения")


# --------------------------------------------------------------------------
# Общий доступ к компьютеру (веб‑режим для других устройств и вкладка «Другой ПК»)
# --------------------------------------------------------------------------

def computer_name():
    try:
        name = socket.gethostname().strip()
    except OSError:
        name = ""
    return name or "Компьютер"


def share_public_urls(server):
    urls = []
    for base in getattr(server, "base_urls", []) or []:
        if "127.0.0.1" in base or "localhost" in base:
            continue
        urls.append(base.rstrip("/") + "/w")
    return urls


def _load_share_token():
    tok = _pairs_doc().get("share_token")
    return str(tok) if isinstance(tok, str) and tok else ""


def _save_share_token(token):
    doc = _pairs_doc()
    doc["share_token"] = token
    _save_pairs_doc(doc)


def share_status(server):
    with SHARE_LOCK:
        enabled = bool(SHARE_STATE["enabled"])
        code = SHARE_STATE["code"] if enabled else ""
    return {
        "ok": True,
        "enabled": enabled,
        "code": code,
        "urls": share_public_urls(server),
        "name": computer_name(),
        "port": server.server_address[1],
    }


def share_start(server):
    new_token = ""
    with SHARE_LOCK:
        if not SHARE_STATE["enabled"]:
            SHARE_STATE["enabled"] = True
            SHARE_STATE["code"] = f"{secrets.randbelow(1000000):06d}"
            if not SHARE_STATE["token"]:
                SHARE_STATE["token"] = secrets.token_urlsafe(18)
                new_token = SHARE_STATE["token"]
            SHARE_STATE["fails"] = {}
    if new_token:
        _save_share_token(new_token)
    return share_status(server)


def share_stop(server):
    with SHARE_LOCK:
        SHARE_STATE["enabled"] = False
        SHARE_STATE["code"] = ""
        SHARE_STATE["fails"] = {}
    return share_status(server)


def share_auth(code, ip):
    now = time.time()
    with SHARE_LOCK:
        if not SHARE_STATE["enabled"]:
            return 404, {"ok": False, "error": "Доступ к компьютеру выключен"}
        rec = SHARE_STATE["fails"].get(ip)
        if rec and rec.get("until", 0.0) > now:
            wait = int(rec["until"] - now) + 1
            return 429, {"ok": False, "error": f"Слишком много попыток. Подождите {wait} с."}
        given = str(code or "").strip()
        expected = SHARE_STATE["code"]
        if not expected or not hmac.compare_digest(expected.encode("utf-8"), given.encode("utf-8")):
            if not rec or now - rec.get("since", now) > 600:
                rec = {"count": 0, "until": 0.0, "since": now}
            rec["count"] = int(rec.get("count", 0)) + 1
            if rec["count"] >= 5:
                rec["until"] = now + 60.0
                rec["count"] = 0
            SHARE_STATE["fails"][ip] = rec
            return 403, {"ok": False, "error": "Неверный код доступа"}
        SHARE_STATE["fails"].pop(ip, None)
        return 200, {"ok": True, "token": SHARE_STATE["token"], "name": computer_name()}


def _is_share_temp(name):
    return name.startswith(".") and name.endswith(".part")


def _share_norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def _share_within(child, root):
    c = _share_norm(child)
    r = _share_norm(root)
    if c == r:
        return True
    if not r.endswith(os.sep):
        r += os.sep
    return c.startswith(r)


def _share_roots():
    roots = []
    for d in list_drives():
        try:
            roots.append(Path(d).resolve())
        except OSError:
            continue
    try:
        home = Path.home().resolve()
    except OSError:
        home = None
    if home is not None and home.is_dir():
        roots.append(home)
    return roots


def _share_is_allowed(path):
    try:
        p = Path(path)
    except (TypeError, ValueError):
        return False
    for root in _share_roots():
        if _share_within(p, root):
            return True
    return False


def _share_is_root(path):
    try:
        p = Path(path)
    except (TypeError, ValueError):
        return False
    norm = _share_norm(p)
    for root in _share_roots():
        if norm == _share_norm(root):
            return True
    return False


def _share_resolve(raw):
    raw = str(raw or "").strip()
    if not raw:
        raise UserError("Не указан путь")
    try:
        p = Path(raw).resolve()
    except (OSError, ValueError):
        raise UserError("Некорректный путь")
    if not _share_is_allowed(p):
        raise UserError("Путь вне общего доступа")
    return p


def _share_clean_name(raw):
    s = str(raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    s = "".join(ch for ch in s if ch >= " " and ch != "\x7f")
    s = "".join("_" if ch in '<>:"|?*' else ch for ch in s).strip().rstrip(". ")
    if not s or s in (".", ".."):
        raise UserError("Недопустимое имя")
    stem, dot, ext = s.rpartition(".")
    if not dot:
        stem, ext = s, ""
    if stem.split(".")[0].upper() in RESERVED_NAMES:
        stem = "_" + stem
    return f"{stem}.{ext}" if dot else stem


def _share_disk_info(path):
    try:
        usage = shutil.disk_usage(str(path))
        return int(usage.total), int(usage.free)
    except OSError:
        return None


def share_root_entries():
    entries = []
    for root in list_drives():
        item = {"name": drive_label(root), "path": root, "is_dir": True, "size": 0, "mtime": 0}
        info = _share_disk_info(root)
        if info:
            item["total"], item["free"] = info
        entries.append(item)
    try:
        home = Path.home()
        home_ok = home.is_dir()
    except OSError:
        home_ok = False
    if home_ok:
        item = {"name": "Домашняя папка", "path": str(home), "is_dir": True, "size": 0, "mtime": 0}
        info = _share_disk_info(str(home))
        if info:
            item["total"], item["free"] = info
        entries.append(item)
    return entries


def share_list(raw_path):
    p = str(raw_path or "").strip()
    if not p or p == "@root":
        return {"ok": True, "path": "@root", "entries": share_root_entries()}
    path = _share_resolve(p)
    if not path.is_dir():
        raise UserError("Это не папка")
    entries = []
    try:
        with os.scandir(path) as it:
            for entry in it:
                if _is_share_temp(entry.name):
                    continue
                try:
                    st = entry.stat()
                    is_dir = entry.is_dir()
                except OSError:
                    continue
                entries.append({
                    "name": entry.name,
                    "path": str(Path(entry.path)),
                    "is_dir": is_dir,
                    "size": 0 if is_dir else int(st.st_size),
                    "mtime": int(st.st_mtime),
                })
    except PermissionError:
        raise UserError("Нет доступа к папке")
    except OSError as exc:
        raise UserError(f"Не удалось прочитать папку: {exc}")
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].casefold()))
    result = {"ok": True, "path": str(path), "entries": entries}
    info = _share_disk_info(path)
    if info:
        result["total"], result["free"] = info
    return result


def share_size(raw_path):
    path = _share_resolve(raw_path)
    if path.is_file():
        return {"ok": True, "size": path.stat().st_size, "files": 1, "dirs": 0}
    if not path.is_dir():
        raise UserError("Не найдено")
    size = 0
    files = 0
    dirs = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if _is_share_temp(entry.name):
                        continue
                    try:
                        if entry.is_dir():
                            dirs += 1
                            stack.append(Path(entry.path))
                        elif entry.is_file():
                            files += 1
                            size += entry.stat().st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return {"ok": True, "size": size, "files": files, "dirs": dirs}


def share_mkdir(raw_path, raw_name):
    name = _share_clean_name(raw_name)
    parent = _share_resolve(raw_path)
    if not parent.is_dir():
        raise UserError("Папка недоступна")
    target = parent / name
    if target.exists():
        raise UserError("Уже существует")
    try:
        target.mkdir()
    except OSError:
        raise UserError("Не удалось создать папку")
    return {"ok": True, "path": str(target)}


def share_rename(raw_path, raw_name):
    src = _share_resolve(raw_path)
    if not src.exists():
        raise UserError("Не найдено")
    if _share_is_root(src):
        raise UserError("Нельзя переименовать корень диска")
    name = _share_clean_name(raw_name)
    target = src.parent / name
    if _share_norm(target) == _share_norm(src):
        return {"ok": True}
    if target.exists():
        raise UserError("Уже существует")
    try:
        src.rename(target)
    except OSError:
        raise UserError("Не удалось переименовать")
    return {"ok": True}


def share_delete(paths):
    if not isinstance(paths, list) or not paths:
        raise UserError("Ничего не выбрано")
    deleted = 0
    for raw in paths:
        f = _share_resolve(raw)
        if _share_is_root(f):
            raise UserError("Нельзя удалить корень диска")
        if not f.exists():
            continue
        try:
            if f.is_dir():
                shutil.rmtree(f)
            else:
                f.unlink()
        except (OSError, shutil.Error):
            raise UserError(f"Не удалось удалить: {f.name}")
        deleted += 1
    return {"ok": True, "deleted": deleted}


def share_transfer(op, paths, dest_raw):
    if op not in ("move", "copy"):
        raise UserError("Неизвестная операция")
    if not isinstance(paths, list) or not paths:
        raise UserError("Ничего не выбрано")
    if not str(dest_raw or "").strip():
        raise UserError("Не указана папка назначения")
    dest_dir = _share_resolve(dest_raw)
    if not dest_dir.is_dir():
        raise UserError("Папка назначения недоступна")
    dest_norm = _share_norm(dest_dir)
    processed = 0
    for raw in paths:
        src = _share_resolve(raw)
        if not src.exists():
            raise UserError(f"Не найдено: {src.name}")
        if _share_is_root(src):
            raise UserError("Нельзя перенести корень диска")
        if _share_norm(src.parent) == dest_norm:
            continue
        if src.is_dir() and _share_within(dest_dir, src):
            raise UserError(f"Нельзя скопировать папку внутрь себя: {src.name}")
        target = dest_dir / unique_local_name(dest_dir, src.name)
        try:
            if op == "move":
                shutil.move(str(src), str(target))
            elif src.is_dir():
                shutil.copytree(src, target)
            else:
                shutil.copy2(src, target)
        except (OSError, shutil.Error):
            raise UserError(f"Не удалось {'переместить' if op == 'move' else 'скопировать'}: {src.name}")
        processed += 1
    return {"ok": True, "processed": processed}


def _share_unique_zip_base(used, name):
    candidate = name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    i = 1
    while candidate.casefold() in used:
        candidate = f"{stem} ({i}).{ext}" if dot else f"{stem} ({i})"
        i += 1
    used.add(candidate.casefold())
    return candidate


def _share_zip_add(zf, path, arcname):
    try:
        rp = path.resolve()
    except OSError:
        return
    if not _share_is_allowed(rp):
        return
    if path.is_dir():
        try:
            zf.write(str(path), arcname)
        except OSError:
            return
        try:
            kids = sorted((k for k in path.iterdir() if not _is_share_temp(k.name)),
                          key=lambda k: k.name.casefold())
        except OSError:
            kids = []
        for kid in kids:
            _share_zip_add(zf, kid, arcname.rstrip("/") + "/" + kid.name)
    elif path.is_file():
        try:
            zf.write(str(path), arcname)
        except OSError:
            pass


NET_SAVED_MAX = 10


def _load_net_saved():
    raw = _pairs_doc().get("net_pcs") or []
    saved = []
    for p in raw:
        if not isinstance(p, dict) or not p.get("url"):
            continue
        try:
            last = float(p.get("last") or 0)
        except (TypeError, ValueError):
            last = 0
        saved.append({
            "url": str(p.get("url")),
            "name": str(p.get("name") or "")[:60],
            "last": last,
            "token": str(p.get("token") or ""),
        })
    saved.sort(key=lambda x: x.get("last", 0), reverse=True)
    return saved[:NET_SAVED_MAX]


def _save_net_saved(saved):
    doc = _pairs_doc()
    doc["net_pcs"] = saved
    _save_pairs_doc(doc)


def net_saved_public():
    with NET_LOCK:
        cur = NET_STATE["pc"]
        cur_url = cur.get("url") if cur else ""
        return [{"url": p["url"], "name": p.get("name") or "", "last": p.get("last", 0),
                 "has_token": bool(p.get("token")), "current": bool(cur_url and p["url"] == cur_url)}
                for p in NET_STATE["saved"]]


def _net_remember(base, name, token=None):
    with NET_LOCK:
        prev = next((p for p in NET_STATE["saved"] if p.get("url") == base), None)
        if token is None:
            token = (prev.get("token") or "") if prev else ""
        saved = [p for p in NET_STATE["saved"] if p.get("url") != base]
        saved.insert(0, {"url": base, "name": name, "last": time.time(), "token": token})
        NET_STATE["saved"] = saved[:NET_SAVED_MAX]
        snapshot = [dict(p) for p in NET_STATE["saved"]]
    _save_net_saved(snapshot)


def net_forget(raw_url):
    base, _, _ = _net_url(raw_url)
    with NET_LOCK:
        before = list(NET_STATE["saved"])
        saved = [p for p in before if p.get("url") != base]
        if len(saved) != len(before):
            NET_STATE["saved"] = saved
            snapshot = list(saved)
        else:
            snapshot = None
    if snapshot is not None:
        _save_net_saved(snapshot)
    return {"ok": True, "saved": net_saved_public()}


def net_phone():
    with NET_LOCK:
        pc = NET_STATE["pc"]
    if not pc:
        raise UserError("Другой компьютер не подключён. Откройте вкладку «Другой ПК» и укажите адрес и код доступа.")
    return pc


def net_status():
    with NET_LOCK:
        pc = NET_STATE["pc"]
    saved = net_saved_public()
    if not pc:
        return {"ok": True, "connected": False, "saved": saved}
    parts = urllib.parse.urlsplit(pc["url"])
    return {
        "ok": True,
        "connected": True,
        "name": pc.get("name") or "",
        "host": parts.hostname or "",
        "port": parts.port or 8770,
        "url": pc["url"],
        "saved": saved,
    }


def net_disconnect():
    with NET_LOCK:
        old = NET_STATE["pc"]
        NET_STATE["pc"] = None
    if old:
        _app_drop_conn(old)
    return {"ok": True}


def _net_url(raw):
    s = str(raw or "").strip()
    if not s:
        raise UserError("Укажите адрес другого компьютера (например, http://192.168.1.10:8770/w)")
    if "://" not in s:
        s = "http://" + s
    try:
        parts = urllib.parse.urlsplit(s)
        host = parts.hostname
        port = parts.port or 8770
    except ValueError:
        raise UserError("Некорректный адрес компьютера")
    if parts.scheme not in ("http", "https") or not host or not (0 < port < 65536):
        raise UserError("Некорректный адрес компьютера")
    host_part = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{host_part}:{port}", host, port


def net_connect(raw_url, raw_code):
    base, host, port = _net_url(raw_url)
    code = str(raw_code or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        raise UserError("Код доступа — 6 цифр с экрана проводника на другом компьютере")
    parts = urllib.parse.urlsplit(base)
    conn = None
    try:
        cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = cls(parts.hostname, parts.port, timeout=15)
        conn.request("POST", "/api/web/auth?" + urllib.parse.urlencode([("code", code)]))
        resp = conn.getresponse()
        status = resp.status
        body = resp.read()
    except (OSError, http.client.HTTPException) as exc:
        raise UserError(f"Не удалось подключиться к {host}:{port}: {_app_error_text(exc)}")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    try:
        obj = json.loads(body.decode("utf-8"))
    except Exception:
        raise UserError("Другой компьютер вернул непонятный ответ")
    if not obj.get("ok"):
        raise UserError(str(obj.get("error") or f"Ошибка подключения ({status})"))
    token = str(obj.get("token") or "")
    if not token:
        raise UserError("Другой компьютер не выдал токен доступа")
    name = str(obj.get("name") or host)
    pc = {"url": base, "token": token, "name": name, "kind": "net"}
    with NET_LOCK:
        old = NET_STATE["pc"]
        NET_STATE["pc"] = pc
    if old:
        _app_drop_conn(old)
    _net_remember(base, name, token)
    return {"ok": True, "name": name, "host": host, "port": port, "url": base,
            "saved": net_saved_public()}


def net_connect_saved(raw_url):
    base, host, port = _net_url(raw_url)
    with NET_LOCK:
        entry = next((p for p in NET_STATE["saved"] if p.get("url") == base), None)
        entry = dict(entry) if entry else None
    if not entry:
        raise UserError("Компьютер не найден в сохранённых. Введите адрес и код доступа.")
    token = str(entry.get("token") or "")
    if not token:
        raise UserError("Для этого компьютера доступ ещё не сохранялся. Введите 6‑значный код с экрана другого ПК.")
    parts = urllib.parse.urlsplit(base)
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = None
    try:
        conn = cls(parts.hostname, parts.port, timeout=10)
        conn.request("GET", "/api/info", headers={"X-Token": token})
        resp = conn.getresponse()
        status = resp.status
        body = resp.read()
    except (OSError, http.client.HTTPException) as exc:
        raise UserError(f"Не удалось подключиться к {host}:{port}: {_app_error_text(exc)}")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    try:
        obj = json.loads(body.decode("utf-8"))
    except Exception:
        raise UserError("Другой компьютер вернул непонятный ответ")
    if status != 200 or not obj.get("ok"):
        why = str(obj.get("error") or f"Ошибка подключения ({status})")
        if status == 403:
            raise UserError(f"Сохранённый доступ не сработал: {why}. Включите «Поделиться» на том ПК или введите новый код.")
        raise UserError(why)
    name = str(obj.get("name") or entry.get("name") or host)
    pc = {"url": base, "token": token, "name": name, "kind": "net"}
    with NET_LOCK:
        old = NET_STATE["pc"]
        NET_STATE["pc"] = pc
    if old:
        _app_drop_conn(old)
    _net_remember(base, name, token)
    return {"ok": True, "name": name, "host": host, "port": port, "url": base,
            "saved": net_saved_public()}


# --------------------------------------------------------------------------
# Задания на копирование
# --------------------------------------------------------------------------

def new_job(kind, total):
    job = {
        "id": uuid.uuid4().hex[:12], "kind": kind, "state": "running",
        "total": int(total), "done": 0, "current": "",
        "bytes_done": 0, "bytes_total": 0,
        "error": "", "created": time.time(), "finished": 0.0,
    }
    with JOBS_LOCK:
        now = time.time()
        for jid in [k for k, v in JOBS.items() if v["state"] != "running" and now - v["finished"] > 900]:
            JOBS.pop(jid, None)
        JOBS[job["id"]] = job
    return job


def job_update(job, **fields):
    with JOBS_LOCK:
        for key, value in fields.items():
            job[key] = value


def job_add(job, done=0, bytes_done=0):
    with JOBS_LOCK:
        if done:
            job["done"] = job.get("done", 0) + done
        if bytes_done:
            job["bytes_done"] = job.get("bytes_done", 0) + bytes_done


def _parallel_files(job, tasks, worker):
    if not tasks:
        return
    abort = threading.Event()
    first_error = []

    def run(args):
        if abort.is_set():
            return
        try:
            worker(job, abort, *args)
        except BaseException as exc:
            if not abort.is_set():
                abort.set()
                first_error.append(exc)
            raise

    workers = min(PARALLEL_FILES, len(tasks))
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    futures = [executor.submit(run, task) for task in tasks]
    try:
        for fut in concurrent.futures.as_completed(futures):
            try:
                fut.result()
            except BaseException:
                pass
    finally:
        executor.shutdown(wait=True)
    if first_error:
        err = first_error[0]
        if isinstance(err, UserError):
            raise err
        raise UserError(f"Ошибка: {err}")


def run_job(job, func, *args, cleanup=None):
    def wrapper():
        try:
            func(job, *args)
            if cleanup is not None:
                try:
                    cleanup()
                except UserError as exc:
                    job_update(job, state="error", error=f"Скопировано, но не удалось удалить исходное: {exc}")
                    return
                except Exception as exc:
                    job_update(job, state="error", error=f"Скопировано, но не удалось удалить исходное: {exc}")
                    return
            if job["state"] == "running":
                job_update(job, state="done")
        except UserError as exc:
            job_update(job, state="error", error=str(exc))
        except Exception as exc:
            job_update(job, state="error", error=f"Ошибка: {exc}")
        finally:
            job_update(job, finished=time.time())
    threading.Thread(target=wrapper, daemon=True).start()


def ftp_upload_job(job, creds, files, dest_dir):
    dest_dir = ftp_norm(dest_dir)
    _ftp_check_path(dest_dir)
    with FtpSession(creds) as ftp:
        made = set()
        for src, rel in files:
            job["current"] = rel[-1]
            try:
                size = src.stat().st_size
            except OSError as exc:
                raise UserError(f"Не удалось прочитать «{rel[-1]}»: {exc}")
            job["bytes_total"] = size
            job["bytes_done"] = 0
            remote_dir = dest_dir
            for part in rel[:-1]:
                remote_dir = posixpath.join(remote_dir, part)
                if remote_dir not in made:
                    try:
                        ftp.mkd(remote_dir)
                    except ftplib.all_errors:
                        pass
                    made.add(remote_dir)
            remote_path = posixpath.join(remote_dir, ftp_unique_name(ftp, remote_dir, rel[-1]))
            _ftp_check_path(remote_path)
            wrote = [0]

            def cb(block, job=job, wrote=wrote):
                wrote[0] += len(block)
                job["bytes_done"] = wrote[0]

            try:
                with open(src, "rb") as fh:
                    ftp.storbinary("STOR " + remote_path, fh, blocksize=CHUNK, callback=cb)
            except ftplib.all_errors as exc:
                raise UserError(f"Не удалось отправить «{rel[-1]}»: {_ftp_err(exc)}")
            except OSError as exc:
                raise UserError(f"Не удалось прочитать «{rel[-1]}»: {exc}")
            job["done"] += 1


def ftp_download_job(job, creds, items, dest_dir):
    dest = Path(dest_dir)
    if not dest.is_absolute() or not dest.is_dir():
        raise UserError("Папка назначения на компьютере недоступна")
    with FtpSession(creds) as ftp:
        dirs, files = ftp_collect(ftp, items)
        job["total"] = len(files)
        for rel in dirs:
            target = dest.joinpath(*rel)
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise UserError(f"Не удалось создать папку «{target.name}»: {exc}")
        for remote, rel, size in files:
            name = rel[-1]
            job["current"] = name
            job["bytes_total"] = int(size or 0)
            job["bytes_done"] = 0
            local_dir = dest.joinpath(*rel[:-1])
            try:
                local_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise UserError(f"Не удалось создать папку: {exc}")
            final = local_dir / unique_local_name(local_dir, name)
            tmp = local_dir / f".{uuid.uuid4().hex}.part"
            _ftp_check_path(remote)
            wrote = [0]

            try:
                with open(tmp, "wb") as fh:
                    def cb(block, job=job, wrote=wrote, fh=fh):
                        fh.write(block)
                        wrote[0] += len(block)
                        job["bytes_done"] = wrote[0]

                    ftp.retrbinary("RETR " + remote, cb, blocksize=CHUNK)
                os.replace(tmp, final)
            except ftplib.all_errors as exc:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise UserError(f"Не удалось скачать «{name}»: {_ftp_err(exc)}")
            except OSError as exc:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise UserError(f"Не удалось сохранить «{name}»: {exc}")
            job["done"] += 1


def mtp_download_job(job, source_dir, items, dest_dir):
    dest = Path(dest_dir)
    if not dest.is_absolute() or not dest.is_dir():
        raise UserError("Папка назначения на компьютере недоступна")
    existing = {p.name.casefold() for p in dest.iterdir()}
    for it in items:
        original = str(it.get("name") or "")
        name = clean_local_name(original)
        if name.casefold() in existing:
            raise UserError(f"На компьютере уже есть «{name}»")
        job["current"] = name
        is_dir = bool(it.get("is_dir"))
        size = 0 if is_dir else int(it.get("size") or 0)
        job["bytes_done"] = 0
        job["bytes_total"] = size
        dest_path = dest / name
        proc, req_path = _mtp_start(
            "download", src_dir=str(source_dir), name=original,
            dst_dir=str(dest), dest_name=name, timeout=MTP_TIMEOUT,
        )
        started = time.time()
        try:
            while proc.poll() is None:
                if time.time() - started > MTP_TIMEOUT + 120:
                    proc.kill()
                    raise UserError(f"Не удалось скачать «{name}»: таймаут")
                if not is_dir:
                    try:
                        if dest_path.exists():
                            cur = dest_path.stat().st_size
                            job["bytes_done"] = min(cur, size) if size else cur
                    except OSError:
                        pass
                time.sleep(0.3)
            _mtp_result(proc, req_path, timeout=30)
        except Exception:
            if proc.poll() is None:
                proc.kill()
            try:
                os.unlink(req_path)
            except OSError:
                pass
            raise
        existing.add(name.casefold())
        job["done"] += 1


def mtp_upload_job(job, local_paths, dest_dir):
    for raw in local_paths:
        src = Path(raw)
        if not src.exists():
            raise UserError(f"Не найдено на компьютере: {src.name}")
        name = src.name
        job["current"] = name
        job["bytes_done"] = 0
        job["bytes_total"] = 0
        proc, req_path = _mtp_start(
            "upload", local_path=str(src), dest_dir=str(dest_dir),
            dest_name=name, timeout=MTP_TIMEOUT,
        )
        started = time.time()
        try:
            while proc.poll() is None:
                if time.time() - started > MTP_TIMEOUT + 120:
                    proc.kill()
                    raise UserError(f"Не удалось отправить «{name}»: таймаут")
                time.sleep(0.3)
            _mtp_result(proc, req_path, timeout=30)
        except Exception:
            if proc.poll() is None:
                proc.kill()
            try:
                os.unlink(req_path)
            except OSError:
                pass
            raise
        job["done"] += 1


def start_transfer(data):
    op = str(data.get("op") or "")
    backend = str(data.get("backend") or "")
    items = data.get("items") or []
    dest = str(data.get("dest") or "")
    cut = bool(data.get("cut"))
    if not isinstance(items, list) or not items:
        raise UserError("Ничего не выбрано")
    if backend not in ("ftp", "mtp", "app", "net"):
        raise UserError("Неизвестный способ подключения")

    if op == "to_phone":
        local_paths = [str(x) for x in items]
        cleanup_local = (lambda p=local_paths: local_delete(p)) if cut else None
        if backend == "ftp":
            creds = get_ftp_creds()
            files = expand_local_items(local_paths)
            if not files:
                raise UserError("Нет файлов для копирования")
            job = new_job("to_phone", len(files))
            run_job(job, ftp_upload_job, creds, files, dest, cleanup=cleanup_local)
        elif backend in ("app", "net"):
            phone = net_phone() if backend == "net" else app_phone()
            dest = _remote_real_dir(phone, dest)
            files = expand_local_items(local_paths)
            if not files:
                raise UserError("Нет файлов для копирования")
            mode = _norm_conflict(data.get("on_conflict"))
            conflicts = _app_upload_conflicts(phone, dest, files)
            skipped = 0
            if mode == "ask" and conflicts:
                return {"ok": True, "need_conflict": True,
                        "conflicts": [c["display"] for c in conflicts]}
            if conflicts:
                if mode == "skip":
                    bad = set((c["dir"], c["name"]) for c in conflicts)
                    bad_srcs = []
                    kept = []
                    for src, rel in files:
                        remote_dir = dest
                        for part in rel[:-1]:
                            remote_dir = _join_remote(phone, remote_dir, part)
                        if (remote_dir, rel[-1]) in bad:
                            bad_srcs.append(src)
                            continue
                        kept.append((src, rel))
                    skipped = len(files) - len(kept)
                    files = kept
                    if cut and bad_srcs:
                        bad_top = set()
                        for sp in bad_srcs:
                            for lp in local_paths:
                                lpp = Path(lp)
                                if sp == lpp or lpp in sp.parents:
                                    bad_top.add(lp)
                        cleanup_paths = [lp for lp in local_paths if lp not in bad_top]
                        cleanup_local = (lambda p=cleanup_paths: local_delete(p)) if cleanup_paths else None
                elif mode == "replace":
                    params = []
                    for c in conflicts:
                        if c.get("is_dir"):
                            raise UserError(f"Не удалось заменить «{c['display']}»: {_device_place(phone)} уже есть папка с таким именем")
                        params.append(("path", _join_remote(phone, c["dir"], c["name"])))
                    if params:
                        app_json(phone, "POST", "/api/delete", params, timeout=120)
            job = new_job("to_phone", len(files))
            run_job(job, app_upload_job, phone, files, dest, cleanup=cleanup_local)
            result = {"ok": True, "job": job["id"]}
            if skipped:
                result["skipped"] = skipped
            return result
        else:
            paths = []
            for x in items:
                p = Path(str(x))
                if not p.is_absolute() or not p.exists():
                    raise UserError("Файл не найден на компьютере")
                paths.append(str(p))
            job = new_job("to_phone", len(paths))
            run_job(job, mtp_upload_job, paths, dest, cleanup=cleanup_local)
        return {"ok": True, "job": job["id"]}

    if op == "to_pc":
        destp = Path(dest)
        if not destp.is_absolute() or not destp.is_dir():
            raise UserError("Сначала откройте папку на компьютере, куда копировать")
        if not all(isinstance(it, dict) for it in items):
            raise UserError("Некорректный список файлов")
        if backend == "ftp":
            creds = get_ftp_creds()
            cleanup = (lambda its=items: delete_phone_sources("ftp", its, "")) if cut else None
            job = new_job("to_pc", 0)
            run_job(job, ftp_download_job, creds, items, str(destp), cleanup=cleanup)
        elif backend in ("app", "net"):
            phone = net_phone() if backend == "net" else app_phone()
            for it in items:
                if str(it.get("path") or "").startswith("@"):
                    root_msg = ("Откройте папку на другом компьютере — корень скачать нельзя"
                                if backend == "net" else
                                "Откройте папку внутри памяти телефона — корень скачать нельзя")
                    raise UserError(root_msg)
            mode = _norm_conflict(data.get("on_conflict"))
            dirs, files = app_collect(phone, items)
            taken_local = {}
            conflicts = []
            for remote, rel, size in files:
                local_dir = destp
                for part in rel[:-1]:
                    local_dir = local_dir / clean_local_name(part)
                name = clean_local_name(rel[-1])
                used = taken_local.setdefault(str(local_dir), set())
                if (local_dir / name).exists() or name.casefold() in used:
                    conflicts.append("/".join(rel))
                used.add(name.casefold())
            skipped = 0
            if mode == "ask" and conflicts:
                return {"ok": True, "need_conflict": True, "conflicts": conflicts}
            if mode == "skip" and conflicts:
                bad = set(conflicts)
                kept = [f for f in files if "/".join(f[1]) not in bad]
                skipped = len(files) - len(kept)
                files = kept
            cleanup = None
            if cut and not skipped:
                cleanup = lambda its=items, b=backend: delete_phone_sources(b, its, "")
            job = new_job("to_pc", 0)
            run_job(job, app_download_job, phone, items, str(destp), dirs, files, mode, cleanup=cleanup)
            result = {"ok": True, "job": job["id"]}
            if skipped:
                result["skipped"] = skipped
            return result
        else:
            source_dir = str(data.get("source_dir") or "")
            if not source_dir:
                raise UserError("Не указана папка на телефоне")
            cleanup = (lambda its=items, sd=source_dir: delete_phone_sources("mtp", its, sd)) if cut else None
            job = new_job("to_pc", len(items))
            run_job(job, mtp_download_job, source_dir, items, str(destp), cleanup=cleanup)
        return {"ok": True, "job": job["id"]}

    raise UserError("Неизвестная операция")


# --------------------------------------------------------------------------
# HTTP-сервер
# --------------------------------------------------------------------------

class ExplorerServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, handler, token):
        self.token = token
        self.lan_hosts = []
        self.base_urls = []
        super().__init__(address, handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "faylik-explorer"
    sys_version = ""
    timeout = 120

    def log_message(self, fmt, *args):
        pass

    def setup(self):
        try:
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        super().setup()

    def _send(self, status, body=b"", ctype="text/plain; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True

    def _json(self, obj, status=200):
        self._send(status, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _host_ok(self):
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").strip().lower()
        name, sep, hport = host.rpartition(":")
        if not sep or hport != str(port):
            return False
        if name in ("127.0.0.1", "localhost"):
            return True
        return name in getattr(self.server, "lan_hosts", [])

    def _token_ok(self):
        token = self.headers.get("X-Token") or ""
        return hmac.compare_digest(token, self.server.token)

    def _is_local(self):
        host = self.client_address[0]
        return host in ("127.0.0.1", "::1") or host.startswith("::ffff:127.")

    def _share_enabled(self):
        with SHARE_LOCK:
            return bool(SHARE_STATE["enabled"])

    def _share_token_ok(self, query):
        given = (query.get("token") or [None])[0]
        if given is None:
            given = self.headers.get("X-Token")
        if not given:
            return False
        with SHARE_LOCK:
            if not SHARE_STATE["enabled"]:
                return False
            token = SHARE_STATE["token"]
        return hmac.compare_digest(str(given), token)

    def _share_deny(self):
        msg = "Нет доступа" if self._share_enabled() else "Доступ к компьютеру выключен"
        return self._json({"ok": False, "error": msg}, 403)

    def _share_page(self):
        if not self._share_enabled():
            return self._send(404, "Доступ к компьютеру выключен")
        if not WEB_HTML.is_file():
            return self._send(500, "Не найден файл веб‑страницы")
        return self._send(200, WEB_HTML.read_text(encoding="utf-8"), "text/html; charset=utf-8")

    def _share_file(self, raw_path):
        f = _share_resolve(raw_path)
        if not f.is_file():
            raise UserError("Файл не найден")
        size = f.stat().st_size
        name = f.name
        try:
            fh = open(f, "rb")
        except OSError:
            raise UserError("Не удалось открыть файл")
        ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name) or "file"
        enc = urllib.parse.quote(name, safe="")
        disposition = "attachment; filename=\"" + ascii_name + "\"; filename*=UTF-8''" + enc
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", disposition)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            with fh:
                while True:
                    chunk = fh.read(CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def _share_zip(self, query):
        paths = query.get("path") or []
        if not paths:
            raise UserError("Ничего не выбрано")
        items = []
        for raw in paths:
            f = _share_resolve(raw)
            if not f.exists():
                raise UserError(f"Не найдено: {f.name}")
            items.append(f)
        zip_name = str((query.get("name") or [""])[0]).strip()
        if not zip_name:
            if len(items) == 1:
                one = items[0]
                if one.is_dir():
                    zip_name = one.name + ".zip"
                else:
                    stem = one.name[:-4] if one.name.lower().endswith(".zip") else one.name
                    zip_name = stem + ".zip"
            else:
                zip_name = "faylik-files.zip"
        else:
            zip_name = _share_clean_name(zip_name)
            if not zip_name.lower().endswith(".zip"):
                zip_name += ".zip"
        ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in zip_name) or "file.zip"
        enc = urllib.parse.quote(zip_name, safe="")
        disposition = "attachment; filename=\"" + ascii_name + "\"; filename*=UTF-8''" + enc
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", disposition)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            zf = zipfile.ZipFile(self.wfile, "w", zipfile.ZIP_DEFLATED)
            used = set()
            for f in items:
                _share_zip_add(zf, f, _share_unique_zip_base(used, f.name))
            zf.close()
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _share_upload(self, query):
        raw_path = (query.get("path") or [""])[0]
        raw_name = (query.get("name") or [""])[0]
        overwrite = str((query.get("overwrite") or [""])[0]).lower() in ("1", "true")
        cl = self.headers.get("Content-Length")
        if cl is None:
            raise UserError("Не передан размер файла")
        try:
            length = int(cl)
        except ValueError:
            raise UserError("Некорректный размер файла")
        if length < 0:
            raise UserError("Некорректный размер файла")
        dirp = _share_resolve(raw_path)
        if not dirp.is_dir():
            raise UserError("Папка недоступна")
        name = _share_clean_name(raw_name)
        target = dirp / name
        if overwrite and target.is_dir():
            raise UserError("На компьютере уже есть папка с таким именем: " + name)
        tmp = dirp / f".{uuid.uuid4().hex}.part"
        received = 0
        ok = False
        try:
            with open(tmp, "wb") as fh:
                while received < length:
                    chunk = self.rfile.read(min(CHUNK, length - received))
                    if not chunk:
                        break
                    fh.write(chunk)
                    received += len(chunk)
            if received != length:
                raise UserError("Передача прервалась, файл не сохранён")
            if overwrite:
                final = target
            else:
                final = dirp / unique_local_name(dirp, name)
            os.replace(tmp, final)
            ok = True
            return {"ok": True, "name": final.name, "size": length}
        except OSError:
            raise UserError("Не удалось сохранить файл")
        finally:
            if not ok:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _share_get(self, raw):
        query = urllib.parse.parse_qs(raw.query)
        path = raw.path
        if path == "/api/info":
            if not self._share_token_ok(query):
                return self._share_deny()
            return self._json({"ok": True, "name": computer_name(), "root": "@root", "version": 1})
        if not self._share_token_ok(query):
            return self._share_deny()
        try:
            if path == "/api/list":
                return self._json(share_list((query.get("path") or ["@root"])[0]))
            if path == "/api/size":
                return self._json(share_size((query.get("path") or [""])[0]))
            if path == "/api/file":
                return self._share_file((query.get("path") or [""])[0])
            if path == "/api/zip":
                return self._share_zip(query)
        except UserError as exc:
            return self._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            return self._json({"ok": False, "error": f"Внутренняя ошибка: {exc}"}, 500)
        return self._json({"ok": False, "error": "Неизвестный запрос"}, 404)

    def _share_post(self, raw):
        query = urllib.parse.parse_qs(raw.query)
        path = raw.path
        if path == "/api/web/auth":
            status, obj = share_auth((query.get("code") or [""])[0], self.client_address[0])
            return self._json(obj, status)
        if not self._share_token_ok(query):
            return self._share_deny()
        try:
            if path == "/api/mkdir":
                return self._json(share_mkdir((query.get("path") or [""])[0], (query.get("name") or [""])[0]))
            if path == "/api/rename":
                return self._json(share_rename((query.get("path") or [""])[0], (query.get("new_name") or [""])[0]))
            if path == "/api/delete":
                return self._json(share_delete(query.get("path") or []))
            if path == "/api/move":
                return self._json(share_transfer("move", query.get("path") or [], (query.get("dest_dir") or [""])[0]))
            if path == "/api/copy":
                return self._json(share_transfer("copy", query.get("path") or [], (query.get("dest_dir") or [""])[0]))
            if path == "/api/upload":
                return self._json(self._share_upload(query))
        except UserError as exc:
            if path == "/api/upload":
                self.close_connection = True
            return self._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            if path == "/api/upload":
                self.close_connection = True
            return self._json({"ok": False, "error": f"Внутренняя ошибка: {exc}"}, 500)
        return self._json({"ok": False, "error": "Неизвестный запрос"}, 404)

    def do_GET(self):
        raw = urllib.parse.urlsplit(self.path)
        if not self._host_ok():
            return self._send(403, "Доступ запрещён")
        path = raw.path
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if path == "/app.apk":
            return self._send_apk()
        if path.startswith("/pair/"):
            return self._pair_page(urllib.parse.unquote(path[len("/pair/"):]).strip("/"))
        if path in ("/w", "/w/"):
            return self._share_page()
        if path in ("/api/info", "/api/list", "/api/size", "/api/file", "/api/zip"):
            return self._share_get(raw)
        if not self._is_local():
            return self._send(404, "Не найдено")
        if path in ("/", "/index.html"):
            page = (STATIC_DIR / "explorer.html").read_text(encoding="utf-8")
            page = page.replace("/*__TOKEN__*/null", json.dumps(self.server.token))
            return self._send(200, page, "text/html; charset=utf-8")
        if path == "/static/qrcode.js":
            return self._send(200, (STATIC_DIR / "qrcode.js").read_bytes(),
                              "application/javascript; charset=utf-8")
        return self._send(404, "Не найдено")

    def _send_apk(self):
        if not APP_APK.is_file():
            return self._send(404, "Файл faylik.apk не найден рядом с explorer.py")
        body = APP_APK.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.android.package-archive")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", 'attachment; filename="faylik.apk"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def _pair_page(self, code):
        with APP_LOCK:
            pair = APP_STATE["pair"]
            valid = bool(pair) and bool(code) and hmac.compare_digest(pair["code"], code) \
                and time.time() - pair["created"] <= PAIR_TTL
        self._send(200, PAIR_PAGE_VALID if valid else PAIR_PAGE_EXPIRED, "text/html; charset=utf-8")

    def _read_json(self, limit=2 * 1024 * 1024):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > limit:
            self.close_connection = True
            raise UserError("Слишком большой запрос")
        body = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except Exception:
            raise UserError("Некорректный JSON")
        if not isinstance(data, dict):
            raise UserError("Некорректный запрос")
        return data

    def _pair_register(self):
        if (self.headers.get("X-Faylik") or "") != "pair":
            self.close_connection = True
            return self._json({"ok": False, "error": "Нет доступа"}, 403)
        try:
            data = self._read_json(limit=64 * 1024)
            result = register_phone(data, self.server)
        except UserError as exc:
            return self._json({"ok": False, "error": str(exc)}, 400)
        self._json(result)

    def _app_hello(self):
        if (self.headers.get("X-Faylik") or "") != "hello":
            self.close_connection = True
            return self._json({"ok": False, "error": "Нет доступа"}, 403)
        try:
            data = self._read_json(limit=64 * 1024)
            result = phone_hello(data, self.server)
        except UserError as exc:
            return self._json({"ok": False, "error": str(exc)}, 400)
        self._json(result)

    def do_POST(self):
        raw = urllib.parse.urlsplit(self.path)
        if not self._host_ok():
            self.close_connection = True
            return self._send(403, "Доступ запрещён")
        if raw.path == "/api/pair":
            return self._pair_register()
        if raw.path == "/api/app/hello":
            return self._app_hello()
        if raw.path in ("/api/web/auth", "/api/mkdir", "/api/rename", "/api/delete",
                        "/api/move", "/api/copy", "/api/upload"):
            return self._share_post(raw)
        if not self._is_local():
            self.close_connection = True
            return self._json({"ok": False, "error": "Нет доступа"}, 403)
        if not raw.path.startswith("/api/"):
            self.close_connection = True
            return self._send(404, "Не найдено")
        if not self._token_ok():
            self.close_connection = True
            return self._json({"ok": False, "error": "Нет доступа. Обновите страницу проводника."}, 403)
        try:
            data = self._read_json()
        except UserError as exc:
            return self._json({"ok": False, "error": str(exc)}, 400)
        try:
            result = self._dispatch(raw.path, data)
        except UserError as exc:
            result = {"ok": False, "error": str(exc)}
        except Exception as exc:
            result = {"ok": False, "error": f"Внутренняя ошибка: {exc}"}
        self._json(result)

    def _dispatch(self, path, data):
        if path == "/api/local/list":
            return local_list(str(data.get("path") or "@home"))
        if path == "/api/local/mkdir":
            return local_mkdir(str(data.get("path") or ""), data.get("name"))
        if path == "/api/local/rename":
            return local_rename(str(data.get("path") or ""), data.get("new_name"))
        if path == "/api/local/delete":
            return local_delete(data.get("paths"))
        if path == "/api/local/transfer":
            return local_transfer_start(data)
        if path == "/api/local/open":
            return local_open(data.get("path"))
        if path == "/api/local/reveal":
            return local_reveal(data.get("path"))
        if path == "/api/session":
            backend = str(data.get("backend") or "")
            if backend == "ftp":
                return ftp_connect(data)
            with STATE_LOCK:
                FTP_CREDS["value"] = None
            return {"ok": True}
        if path == "/api/ftp/disconnect":
            with STATE_LOCK:
                FTP_CREDS["value"] = None
            return {"ok": True}
        if path == "/api/mtp/devices":
            return mtp_devices()
        if path == "/api/app/paircode":
            return make_pair_code(self.server)
        if path == "/api/app/status":
            return app_status()
        if path == "/api/app/disconnect":
            return app_disconnect()
        if path == "/api/app/pairs":
            return {"ok": True, "pairs": saved_pairs_public()}
        if path == "/api/app/connect":
            return connect_saved(str(data.get("id") or "").strip() or None)
        if path == "/api/app/reconnect":
            return connect_saved(None)
        if path == "/api/app/forget":
            return forget_pair(data.get("id"))
        if path == "/api/app/paste":
            backend = str(data.get("backend") or "app")
            phone = net_phone() if backend == "net" else None
            return app_transfer(str(data.get("op") or ""), data.get("items") or [], str(data.get("dest") or ""),
                                str(data.get("on_conflict") or "copy"), phone=phone)
        if path == "/api/share/status":
            return share_status(self.server)
        if path == "/api/share/start":
            return share_start(self.server)
        if path == "/api/share/stop":
            return share_stop(self.server)
        if path == "/api/net/status":
            return net_status()
        if path == "/api/net/connect":
            return net_connect(str(data.get("url") or ""), str(data.get("code") or ""))
        if path == "/api/net/connect_saved":
            return net_connect_saved(str(data.get("url") or ""))
        if path == "/api/net/disconnect":
            return net_disconnect()
        if path == "/api/net/saved":
            return {"ok": True, "saved": net_saved_public()}
        if path == "/api/net/forget":
            return net_forget(str(data.get("url") or ""))
        if path == "/api/phone/list":
            return phone_list(str(data.get("backend") or ""), str(data.get("path") or "/"))
        if path == "/api/phone/size":
            return phone_size(str(data.get("backend") or ""), str(data.get("path") or ""))
        if path == "/api/phone/mkdir":
            return phone_mkdir(str(data.get("backend") or ""), str(data.get("path") or "/"), data.get("name"))
        if path == "/api/phone/rename":
            return phone_rename(str(data.get("backend") or ""), str(data.get("path") or ""), data.get("new_name"))
        if path == "/api/phone/delete":
            return phone_delete(str(data.get("backend") or ""), str(data.get("path") or ""), data.get("names"))
        if path == "/api/transfer":
            return start_transfer(data)
        if path == "/api/job":
            jid = str(data.get("id") or "")
            with JOBS_LOCK:
                job = JOBS.get(jid)
                return {"ok": True, "job": dict(job) if job else None}
        raise UserError("Неизвестный запрос")


def main(argv=None):
    parser = argparse.ArgumentParser(description="faylik проводник — файлы компьютера и память телефона")
    parser.add_argument("--port", type=int, default=8770, help="порт (по умолчанию 8770)")
    parser.add_argument("--no-open", action="store_true", help="не открывать браузер автоматически")
    args = parser.parse_args(argv)

    for required in ("explorer.html", "qrcode.js"):
        if not (STATIC_DIR / required).is_file():
            print(f"Не найден файл интерфейса: {STATIC_DIR / required}")
            return 1
    if not PS_SCRIPT.is_file():
        print(f"Не найден {PS_SCRIPT}")
        return 1
    if not WEB_HTML.is_file():
        print(f"Не найден файл веб‑режима: {WEB_HTML}")
        return 1

    with APP_LOCK:
        APP_STATE["pairs"] = _load_pairs()
    with NET_LOCK:
        NET_STATE["saved"] = _load_net_saved()
    with SHARE_LOCK:
        SHARE_STATE["token"] = _load_share_token() or SHARE_STATE["token"]
    token = secrets.token_urlsafe(18)
    server = None
    for candidate in range(args.port, args.port + 20):
        try:
            server = ExplorerServer(("0.0.0.0", candidate), Handler, token)
            break
        except OSError:
            continue
    if server is None:
        print(f"Не удалось занять порт {args.port}–{args.port + 19}. Укажите другой: --port 9000")
        return 1
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    hosts = [h for h in lan_addresses() if h and h != "127.0.0.1"]
    server.lan_hosts = hosts
    server.base_urls = [f"http://{h}:{port}" for h in hosts] or [f"http://127.0.0.1:{port}"]

    print()
    print("  faylik проводник — файлы компьютера и память телефона")
    print(f"  Страница на компьютере (только с этого ПК): {url}")
    print("  Правая панель:")
    print("    Приложение  — QR‑код и приложение faylik на телефоне (рекомендуется);")
    print("    Wi‑Fi (FTP) — FTP‑сервер на телефоне и адрес с экрана телефона;")
    print("    USB (MTP)   — телефон кабелем в режиме «Передача файлов».")
    if not APP_APK.is_file():
        print("  Внимание: рядом нет faylik.apk — телефон не сможет скачать приложение со страницы QR‑кода.")
    with APP_LOCK:
        saved = len(APP_STATE["pairs"])
    if saved:
        print(f"  Сохранённых подключений: {saved} — пробую подключиться к последнему автоматически.")
    print("  Телефон и компьютер должны быть в одной сети Wi‑Fi.")
    print("  При первом запуске разрешите Python доступ к сети для частных сетей (нужно для телефона).")
    print("  Остановить: Ctrl+C")
    print()
    sys.stdout.flush()

    _kick_autoconnect()
    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n  Остановлено.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
