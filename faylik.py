#!/usr/bin/env python3
"""faylik — минималистичный обмен файлами между компьютером и телефоном по Wi-Fi.

Запуск: python faylik.py [папка] [--port 8765] [--no-open]
Только стандартная библиотека Python, без установки зависимостей.
"""

import argparse
import hmac
import html
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
CHUNK = 1024 * 1024

RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass


def lan_addresses():
    """Адреса компьютера в локальной сети, самый вероятный — первым."""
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


def clean_name(raw):
    """Безопасное имя файла без путей и запрещённых в Windows символов."""
    name = str(raw).replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch >= " " and ch != "\x7f")
    name = re.sub(r'[<>:"|?*]', "_", name).strip().rstrip(". ")
    if not name or name in (".", ".."):
        name = "file"

    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    root = stem.split(".")[0].upper()
    if root in RESERVED_NAMES:
        stem = "_" + stem

    limit = 160
    tail = (len(ext) + 1) if dot else 0
    if len(stem) + tail > limit:
        stem = stem[: max(1, limit - tail)]
    return f"{stem}.{ext}" if dot else stem


def target_path(folder, name):
    """Свободный путь в папке: при совпадении добавляет « (1)», « (2)»…"""
    candidate = folder / name
    if not candidate.exists():
        return candidate
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    for i in range(1, 1000):
        cand = folder / (f"{stem} ({i}).{ext}" if dot else f"{stem} ({i})")
        if not cand.exists():
            return cand
    suffix = secrets.token_hex(3)
    return folder / (f"{stem} ({suffix}).{ext}" if dot else f"{stem} ({suffix})")


def content_disposition(name):
    fallback = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name
    ) or "file"
    encoded = urllib.parse.quote(name, safe="")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


def is_temp_name(name):
    return name.startswith(".") and name.endswith(".part")


class ShareServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, handler, folder, token):
        self.folder = folder
        self.token = token
        self.urls = []
        self.lock = threading.Lock()
        super().__init__(address, handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "faylik"
    sys_version = ""
    timeout = 120

    # ---------------------------------------------------------------- utils

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body=b"", ctype="text/plain; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True

    def _json(self, obj, status=200):
        self._send(status, json.dumps(obj, ensure_ascii=False),
                   "application/json; charset=utf-8")

    def _not_found(self, message="Не найдено"):
        self.close_connection = True
        self._send(404, message)

    def _is_local(self):
        host = self.client_address[0]
        return host in ("127.0.0.1", "::1") or host.startswith("::ffff:127.")

    # --------------------------------------------------------------- routing

    def do_GET(self):
        self._route("GET")

    def do_HEAD(self):
        self._route("HEAD")

    def do_POST(self):
        self._route("POST")

    def _route(self, method):
        srv = self.server
        raw = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(raw.query)

        if raw.path.startswith("/s/"):
            token, _, rest = raw.path[3:].partition("/")
            if not hmac.compare_digest(urllib.parse.unquote(token), srv.token):
                return self._not_found()
            scope = "phone"
        else:
            if not self._is_local():
                return self._not_found()
            rest = raw.path.lstrip("/")
            scope = "local"

        if method == "POST":
            if rest == "api/upload":
                return self._upload(query)
            if rest == "api/open" and scope == "local":
                return self._open_folder()
            self.close_connection = True
            return self._send(404, "Не найдено")

        if rest == "":
            if scope == "local":
                return self._pc_page()
            return self._phone_page()
        if rest == "favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if rest == "static/qrcode.js":
            return self._send(200, (STATIC_DIR / "qrcode.js").read_bytes(),
                              "application/javascript; charset=utf-8")
        if rest == "api/list":
            return self._list()
        if rest == "api/info" and scope == "local":
            return self._json({"folder": str(srv.folder), "urls": srv.urls})
        if rest.startswith("f/"):
            return self._download(urllib.parse.unquote(rest[2:]))
        return self._not_found()

    # ---------------------------------------------------------------- pages

    def _pc_page(self):
        srv = self.server
        page = (STATIC_DIR / "pc.html").read_text(encoding="utf-8")
        page = page.replace("__FOLDER__", html.escape(str(srv.folder), quote=False))
        page = page.replace("/*__URLS__*/[]", json.dumps(srv.urls))
        self._send(200, page, "text/html; charset=utf-8")

    def _phone_page(self):
        srv = self.server
        page = (STATIC_DIR / "phone.html").read_text(encoding="utf-8")
        page = page.replace("/*__BASE__*/null",
                            json.dumps("/s/" + srv.token + "/"))
        self._send(200, page, "text/html; charset=utf-8")

    # ------------------------------------------------------------------ api

    def _list(self):
        folder = self.server.folder
        files = []
        try:
            entries = list(folder.iterdir())
        except OSError:
            entries = []
        for path in entries:
            if is_temp_name(path.name):
                continue
            try:
                if not path.is_file():
                    continue
                st = path.stat()
            except OSError:
                continue
            files.append({
                "name": path.name,
                "size": st.st_size,
                "mtime": int(st.st_mtime),
            })
        files.sort(key=lambda f: f["mtime"], reverse=True)
        self._json({"folder": folder.name, "files": files})

    def _download(self, name):
        folder = self.server.folder
        target = None
        try:
            for path in folder.iterdir():
                if path.name == name:
                    if path.is_file() and not is_temp_name(path.name):
                        target = path
                    break
        except OSError:
            pass
        if target is None:
            return self._not_found("Файл не найден")

        try:
            fh = open(target, "rb")
        except OSError:
            return self._not_found("Файл недоступен")
        with fh:
            size = os.fstat(fh.fileno()).st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", content_disposition(target.name))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command == "HEAD":
                return
            try:
                while True:
                    chunk = fh.read(CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True

    def _upload(self, query):
        srv = self.server
        raw_name = (query.get("name") or [""])[0]
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if length <= 0:
            self.close_connection = True
            return self._json(
                {"error": "Пустой файл или не передан размер (Content-Length)."}, 400
            )

        name = clean_name(raw_name or time.strftime("file-%Y%m%d-%H%M%S"))
        folder = srv.folder
        tmp = folder / f".{uuid.uuid4().hex}.part"
        remaining = length
        received = 0
        try:
            with open(tmp, "wb") as fh:
                while remaining > 0:
                    chunk = self.rfile.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    received += len(chunk)
                    remaining -= len(chunk)
        except OSError as exc:
            self.close_connection = True
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return self._json({"error": f"Не удалось сохранить файл: {exc}"}, 500)

        if received != length:
            self.close_connection = True
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return self._json({"error": "Передача прервалась, файл не сохранён."}, 400)

        with srv.lock:
            target = target_path(folder, name)
            try:
                os.replace(tmp, target)
            except OSError as exc:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                return self._json({"error": f"Не удалось сохранить файл: {exc}"}, 500)

        self._json({"ok": True, "name": target.name, "size": length})

    def _open_folder(self):
        folder = self.server.folder
        try:
            if os.name == "nt":
                os.startfile(str(folder))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as exc:
            self.close_connection = True
            return self._json({"error": str(exc)}, 500)
        self._json({"ok": True})


def main(argv=None):
    parser = argparse.ArgumentParser(description="faylik — обмен файлами с телефоном по Wi-Fi")
    parser.add_argument("folder", nargs="?",
                        help="папка синхронизации (по умолчанию Sync рядом со скриптом)")
    parser.add_argument("--port", type=int, default=8765, help="порт (по умолчанию 8765)")
    parser.add_argument("--no-open", action="store_true",
                        help="не открывать браузер на компьютере")
    args = parser.parse_args(argv)

    folder = Path(args.folder).expanduser() if args.folder else BASE_DIR / "Sync"
    folder = folder.resolve()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"Не удалось создать папку {folder}: {exc}")
        return 1
    if not folder.is_dir():
        print(f"Это не папка: {folder}")
        return 1

    for required in ("qrcode.js", "pc.html", "phone.html"):
        if not (STATIC_DIR / required).is_file():
            print(f"Не найден файл интерфейса: {STATIC_DIR / required}")
            return 1

    token = secrets.token_urlsafe(9)
    server = None
    for candidate in range(args.port, args.port + 20):
        try:
            server = ShareServer(("0.0.0.0", candidate), Handler, folder, token)
            break
        except OSError:
            continue
    if server is None:
        print(f"Не удалось занять порт {args.port}–{args.port + 19}. Укажите другой: --port 9000")
        return 1

    port = server.server_address[1]
    hosts = lan_addresses() or ["127.0.0.1"]
    server.urls = [f"http://{host}:{port}/s/{token}/" for host in hosts]
    local_url = f"http://127.0.0.1:{port}/"

    print()
    print("  faylik — файлы между компьютером и телефоном")
    print(f"  Папка: {folder}")
    print(f"  Страница на компьютере: {local_url}")
    print("  Адрес для телефона (QR-код — на странице):")
    for url in server.urls:
        print(f"    {url}")
    print()
    print("  Телефон и компьютер должны быть в одной сети Wi-Fi.")
    print("  Если телефон не открывает адрес — разрешите Python доступ")
    print("  в сеть для частных сетей в брандмауэре Windows.")
    print("  Остановить: Ctrl+C")
    print()
    sys.stdout.flush()

    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(local_url)).start()

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n  Остановлено.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
