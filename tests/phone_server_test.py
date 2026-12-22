import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
APP = REPO / "android" / "app" / "java" / "ru" / "faylik" / "app" / "PhoneServer.java"
TMP = Path(tempfile.mkdtemp(prefix="faylik-phone-test-"))
JAVA_OUT = TMP / "classes"
JAVA_OUT.mkdir()
PORT = 18950
TOKEN = "secret-token-123"

results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)[:400]) if (extra and not cond) else ""))


r = subprocess.run(["javac", "-encoding", "UTF-8", "--release", "8", "-d", str(JAVA_OUT), str(APP)],
                   capture_output=True, text=True)
check("PhoneServer.java компилируется отдельно (без Android)", r.returncode == 0, r.stderr[:600])
if r.returncode != 0:
    sys.exit(1)

vol1 = TMP / "internal"
vol2 = TMP / "sdcard"
(vol1 / "DCIM" / "Camera").mkdir(parents=True)
(vol1 / "папка с пробелом").mkdir()
(vol1 / "DCIM" / "Camera" / "IMG_0001.jpg").write_bytes(os.urandom(6000))
(vol1 / "Заметки.txt").write_bytes("привет с телефона".encode("utf-8"))
(vol1 / "папка с пробелом" / "файл.txt").write_bytes(b"nested")
vol2.mkdir()
(vol2 / "sd.txt").write_bytes(b"sd card file")

WEB_HTML_PATH = REPO / "android" / "app" / "assets" / "web.html"
WEB_CODE = "123456"
proc = subprocess.Popen(
    ["java", "-cp", str(JAVA_OUT), "ru.faylik.app.PhoneServer", str(PORT), TOKEN, "Realme 8", str(vol1), str(vol2),
     "--web", str(WEB_HTML_PATH), "--code", WEB_CODE],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
)


def req(method, path, body=None, headers=None, timeout=20):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def api(method, endpoint, params=None, body=None, headers=None, token=TOKEN):
    items = list(params or [])
    if token is not None:
        items.append(("token", token))
    q = urllib.parse.urlencode(items)
    st, hdr, data = req(method, endpoint + ("?" + q if q else ""), body=body, headers=headers)
    try:
        obj = json.loads(data.decode("utf-8"))
    except Exception:
        obj = {"raw": data[:200]}
    return st, obj


try:
    deadline = time.time() + 15
    ready = False
    while time.time() < deadline:
        try:
            st, obj = api("GET", "/api/info")
            if st == 200:
                ready = True
                break
        except OSError:
            time.sleep(0.2)
    check("PhoneServer запустился", ready)
    if not ready:
        raise SystemExit(1)

    st, obj = api("GET", "/api/info")
    check("info: имя устройства", obj.get("ok") is True and obj.get("name") == "Realme 8" and obj.get("root") == "@root", obj)
    st, obj = api("GET", "/api/info", token="wrong")
    check("неверный токен -> 403", st == 403 and obj.get("ok") is False, (st, obj))
    st, obj = api("GET", "/api/info", token=None)
    check("без токена -> 403", st == 403, st)

    st, obj = api("GET", "/api/list", [("path", "@root")])
    roots = obj.get("entries", [])
    check("list @root: два тома", st == 200 and len(roots) == 2 and roots[0]["name"] == "Внутренняя память"
          and roots[0]["path"] == str(vol1.resolve()) and roots[1]["name"] == "Карта памяти (sdcard)"
          and roots[1]["path"] == str(vol2.resolve()), roots)

    st, obj = api("GET", "/api/list", [("path", str(vol1))])
    names = [e["name"] for e in obj.get("entries", [])]
    check("list: папки сверху, сортировка", st == 200 and names[:2] == ["DCIM", "папка с пробелом"] and "Заметки.txt" in names, names)
    note = next((e for e in obj.get("entries", []) if e["name"] == "Заметки.txt"), {})
    check("list: размер и флаг файла", note.get("size") == len("привет с телефона".encode("utf-8")) and note.get("is_dir") is False and note.get("mtime", 0) > 0, note)
    check("list: путь элемента абсолютный", note.get("path") == str(vol1.resolve() / "Заметки.txt"), note.get("path"))

    st, obj = api("GET", "/api/list", [("path", "@root")])
    roots_space = obj.get("entries", [])
    check("list @root: занято/свободно у томов", st == 200 and len(roots_space) == 2
          and all(isinstance(v.get("total"), int) and v.get("total", 0) > 0
                  and isinstance(v.get("free"), int) and 0 <= v.get("free", -1) <= v.get("total", 0)
                  for v in roots_space), roots_space)
    st, obj = api("GET", "/api/list", [("path", str(vol1))])
    check("list папки: свободное место тома в ответе", st == 200
          and isinstance(obj.get("total"), int) and obj.get("total", 0) > 0
          and isinstance(obj.get("free"), int) and 0 <= obj.get("free", -1) <= obj.get("total", 0), obj)

    exp_files = [p for p in vol1.rglob("*") if p.is_file()]
    exp_dirs = [p for p in vol1.rglob("*") if p.is_dir()]
    st, obj = api("GET", "/api/size", [("path", str(vol1))])
    check("size папки: сумма, файлы, папки", st == 200 and obj.get("ok") is True
          and obj.get("size") == sum(p.stat().st_size for p in exp_files)
          and obj.get("files") == len(exp_files) and obj.get("dirs") == len(exp_dirs), obj)
    st, obj = api("GET", "/api/size", [("path", str(vol1 / "Заметки.txt"))])
    check("size файла", st == 200 and obj.get("size") == (vol1 / "Заметки.txt").stat().st_size and obj.get("files") == 1, obj)
    temp_part = vol1 / ".temp.part"
    temp_part.write_bytes(b"1234567890")
    st, obj = api("GET", "/api/size", [("path", str(vol1))])
    check("size: временные .part не считаются", obj.get("size") == sum(p.stat().st_size for p in exp_files)
          and obj.get("files") == len(exp_files), obj)
    temp_part.unlink()
    st, obj = api("GET", "/api/size", [("path", str(TMP / "nope"))])
    check("size вне памяти -> ошибка", st == 400 and obj.get("ok") is False, obj)

    st, obj = api("GET", "/api/list", [("path", str(TMP / "nope"))])
    check("list вне памяти -> ошибка", st == 400 and obj.get("ok") is False and "вне памяти" in obj.get("error", ""), obj)

    st, obj = api("POST", "/api/mkdir", [("path", str(vol1)), ("name", "Новая папка")])
    check("mkdir", obj.get("ok") is True and (vol1 / "Новая папка").is_dir(), obj)
    st, obj = api("POST", "/api/mkdir", [("path", str(vol1)), ("name", "Новая папка")])
    check("mkdir дубликат -> ошибка", st == 400 and "Уже существует" in obj.get("error", ""), obj)
    st, obj = api("POST", "/api/mkdir", [("path", str(vol1)), ("name", "../../evil dir")])
    check("mkdir: имя чистится от пути", obj.get("ok") is True and (vol1 / "evil dir").is_dir() and not (TMP / "evil dir").exists(), obj)

    payload = os.urandom(1500000 + 17)
    cname = "Отчёт за декабрь (final).pdf"
    st, hdr, data = req("POST", "/api/upload?" + urllib.parse.urlencode([("token", TOKEN), ("path", str(vol1)), ("name", cname)]),
                        body=payload, headers={"Content-Length": str(len(payload)), "Content-Type": "application/octet-stream"})
    obj = json.loads(data.decode("utf-8"))
    check("upload: ответ и имя", st == 200 and obj.get("name") == cname and obj.get("size") == len(payload), obj)
    check("upload: байты совпадают", (vol1 / cname).is_file() and (vol1 / cname).read_bytes() == payload)

    st, obj = api("POST", "/api/upload", [("path", str(vol1)), ("name", cname)], body=b"second",
                  headers={"Content-Length": "6"})
    check("upload: дубликат -> (1)", obj.get("ok") is True and obj.get("name") == "Отчёт за декабрь (final) (1).pdf", obj)

    st, obj = api("POST", "/api/upload", [("path", str(vol1)), ("name", "overwrite.txt"), ("overwrite", "1")],
                  body=b"first version", headers={"Content-Length": "13"})
    check("upload overwrite=1: новый файл создаётся", obj.get("ok") is True and obj.get("name") == "overwrite.txt"
          and (vol1 / "overwrite.txt").read_bytes() == b"first version", obj)
    st, obj = api("POST", "/api/upload", [("path", str(vol1)), ("name", "overwrite.txt"), ("overwrite", "1")],
                  body=b"second!", headers={"Content-Length": "7"})
    check("upload overwrite=1: файл перезаписан без (1)",
          obj.get("ok") is True and obj.get("name") == "overwrite.txt"
          and (vol1 / "overwrite.txt").read_bytes() == b"second!"
          and not (vol1 / "overwrite (1).txt").exists(), obj)
    st, obj = api("POST", "/api/upload", [("path", str(vol1)), ("name", "Новая папка"), ("overwrite", "1")],
                  body=b"x", headers={"Content-Length": "1"})
    check("upload overwrite=1 в папку -> ошибка",
          st == 400 and obj.get("ok") is False and "папка" in obj.get("error", "").lower()
          and not (vol1 / "Новая папка (1)").exists(), obj)
    st, obj = api("POST", "/api/upload", [("path", str(vol1)), ("name", "overwrite.txt"), ("overwrite", "0")],
                  body=b"third", headers={"Content-Length": "5"})
    check("upload overwrite=0: снова дубликат (1)", obj.get("ok") is True and obj.get("name") == "overwrite (1).txt"
          and (vol1 / "overwrite.txt").read_bytes() == b"second!", obj)

    st, obj = api("POST", "/api/upload", [("path", str(vol1 / "DCIM")), ("name", "пустой.txt")], body=b"",
                  headers={"Content-Length": "0"})
    check("upload: пустой файл", obj.get("ok") is True and (vol1 / "DCIM" / "пустой.txt").is_file() and (vol1 / "DCIM" / "пустой.txt").stat().st_size == 0, obj)

    import socket

    qs = urllib.parse.urlencode([("token", TOKEN), ("path", str(vol1)), ("name", "broken.bin")])
    sock = socket.create_connection(("127.0.0.1", PORT), timeout=15)
    sock.sendall(("POST /api/upload?" + qs + " HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/octet-stream\r\n"
                  "Content-Length: 10\r\nConnection: close\r\n\r\n").encode("ascii") + b"abc")
    sock.shutdown(socket.SHUT_WR)
    raw = b""
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        raw += chunk
    sock.close()
    head, _, raw_body = raw.partition(b"\r\n\r\n")
    try:
        obj = json.loads(raw_body.decode("utf-8"))
    except Exception:
        obj = {"raw": raw[:200]}
    check("upload: обрыв (меньше Content-Length) -> ошибка и без мусора",
          b" 400 " in head.split(b"\r\n")[0] and obj.get("ok") is False
          and not (vol1 / "broken.bin").exists() and not list(vol1.glob("*.part")), (head[:80], obj))

    st, hdr, data = req("GET", "/api/file?" + urllib.parse.urlencode([("token", TOKEN), ("path", str(vol1 / cname))]))
    check("download: байты и заголовки", st == 200 and data == payload and hdr.get("Content-Type") == "application/octet-stream", (st, len(data)))
    cd = hdr.get("Content-Disposition", "")
    check("download: Content-Disposition UTF-8", "filename*=UTF-8''" in cd and "attachment" in cd, cd)
    st, hdr, data = req("HEAD", "/api/file?" + urllib.parse.urlencode([("token", TOKEN), ("path", str(vol1 / cname))]))
    check("HEAD: размер без тела", st == 200 and hdr.get("Content-Length") == str(len(payload)) and data == b"", (st, hdr.get("Content-Length"), len(data)))
    st, obj = api("GET", "/api/file", [("path", str(vol1 / "нет-файла.bin"))])
    check("download несуществующего -> ошибка", st == 400 and obj.get("ok") is False, obj)

    st, obj = api("POST", "/api/rename", [("path", str(vol1 / "Заметки.txt")), ("new_name", "Заметки 2.txt")])
    check("rename файла", obj.get("ok") is True and (vol1 / "Заметки 2.txt").is_file() and not (vol1 / "Заметки.txt").exists(), obj)
    st, obj = api("POST", "/api/rename", [("path", str(vol1 / "Заметки 2.txt")), ("new_name", "Новая папка")])
    check("rename в существующее -> ошибка", st == 400 and "Уже существует" in obj.get("error", ""), obj)
    st, obj = api("POST", "/api/rename", [("path", str(vol1)), ("new_name", "X")])
    check("rename корня памяти -> ошибка", st == 400 and obj.get("ok") is False, obj)

    st, obj = api("POST", "/api/delete", [("path", str(vol1 / "DCIM")), ("path", str(vol1 / "evil dir"))])
    check("delete рекурсивно (несколько путей)", obj.get("ok") is True and obj.get("deleted") == 2 and not (vol1 / "DCIM").exists() and not (vol1 / "evil dir").exists(), obj)
    st, obj = api("POST", "/api/delete", [("path", str(vol1))])
    check("delete корня памяти -> ошибка", st == 400 and vol1.is_dir(), obj)
    st, obj = api("POST", "/api/delete", [("path", str(vol2 / "sd.txt"))])
    check("delete файла на карте памяти", obj.get("ok") is True and not (vol2 / "sd.txt").exists(), obj)

    # --- move / copy внутри памяти телефона
    (vol1 / "для переноса.txt").write_bytes(b"move-me")
    (vol1 / "Папка A").mkdir(exist_ok=True)
    (vol1 / "Папка A" / "внутри.txt").write_bytes(b"inside A")
    st, obj = api("POST", "/api/move", [("path", str(vol1 / "для переноса.txt")), ("dest_dir", str(vol1 / "Новая папка"))])
    check("move: файл в другую папку", obj.get("ok") is True and obj.get("processed") == 1
          and (vol1 / "Новая папка" / "для переноса.txt").read_bytes() == b"move-me"
          and not (vol1 / "для переноса.txt").exists(), obj)

    st, obj = api("POST", "/api/move", [("path", str(vol1 / "Новая папка" / "для переноса.txt")), ("dest_dir", str(vol1 / "Новая папка"))])
    check("move: в ту же папку — без изменений", obj.get("ok") is True and obj.get("processed") == 0, obj)

    st, obj = api("POST", "/api/copy", [("path", str(vol1 / "Новая папка" / "для переноса.txt")), ("dest_dir", str(vol1))])
    check("copy: файл и уникальное имя", obj.get("ok") is True and obj.get("processed") == 1
          and (vol1 / "для переноса.txt").read_bytes() == b"move-me"
          and (vol1 / "Новая папка" / "для переноса.txt").exists(), obj)
    st, obj = api("POST", "/api/copy", [("path", str(vol1 / "Новая папка" / "для переноса.txt")), ("dest_dir", str(vol1))])
    check("copy: дубликат -> (1)", obj.get("ok") is True and (vol1 / "для переноса (1).txt").read_bytes() == b"move-me", obj)

    st, obj = api("POST", "/api/copy", [("path", str(vol1 / "Папка A")), ("dest_dir", str(vol1 / "Новая папка"))])
    check("copy: папка рекурсивно", obj.get("ok") is True and (vol1 / "Новая папка" / "Папка A" / "внутри.txt").read_bytes() == b"inside A", obj)

    st, obj = api("POST", "/api/move", [("path", str(vol1 / "Папка A")), ("dest_dir", str(vol1 / "Папка A"))])
    check("copy/move: папка внутрь себя -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, obj = api("POST", "/api/copy", [("path", str(vol1 / "Папка A")), ("dest_dir", str(vol1 / "Папка A" / "Нет такой"))])
    check("copy: нет папки назначения -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, obj = api("POST", "/api/move", [("path", str(vol1)), ("dest_dir", str(vol1 / "Новая папка"))])
    check("move: корень тома -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, obj = api("POST", "/api/copy", [("path", str(vol2)), ("dest_dir", str(vol1))])
    check("copy/move: корень второго тома -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, obj = api("POST", "/api/copy", [("dest_dir", str(vol1))])
    check("copy: без путей -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, obj = api("POST", "/api/move", [("path", str(vol1 / "Папка A")), ("dest_dir", "@root")])
    check("move: в @root -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, obj = api("POST", "/api/move", [("path", str(vol1 / "Папка A")), ("dest_dir", str(vol1))], token="wrong")
    check("move: неверный токен -> 403", st == 403, st)

    st, obj = api("GET", "/api/unknown")
    check("неизвестный запрос -> 404", st == 404 and obj.get("ok") is False, (st, obj))

    # --- ZIP-архив по запросу
    zp = vol1 / "Zip папка"
    (zp / "вложенная").mkdir(parents=True)
    (zp / "a.txt").write_bytes(b"zip-a")
    b_bytes = os.urandom(2048)
    (zp / "вложенная" / "b.bin").write_bytes(b_bytes)
    (zp / ".tmp.part").write_bytes(b"skip-me")
    q = urllib.parse.urlencode([("token", TOKEN), ("path", str(zp)), ("name", "архив.zip")])
    st, hdr, data = req("GET", "/api/zip?" + q, timeout=30)
    check("zip: ответ application/zip и Connection: close", st == 200
          and hdr.get("Content-Type") == "application/zip"
          and hdr.get("Connection", "").lower() == "close", (st, hdr))
    cd = hdr.get("Content-Disposition", "")
    check("zip: имя файла в Content-Disposition", "attachment" in cd and "filename*=UTF-8''" in cd, cd)
    zf = zipfile.ZipFile(io.BytesIO(data))
    znames = zf.namelist()
    check("zip: папка со вложенными файлами и без .part",
          "Zip папка/a.txt" in znames and "Zip папка/вложенная/b.bin" in znames
          and "Zip папка/" in znames and not any(n.endswith(".part") for n in znames), znames)
    check("zip: содержимое совпадает", zf.read("Zip папка/a.txt") == b"zip-a"
          and zf.read("Zip папка/вложенная/b.bin") == b_bytes)
    q = urllib.parse.urlencode([("token", TOKEN), ("path", str(zp / "a.txt")),
                                ("path", str(zp / "вложенная")), ("name", "faylik-files.zip")])
    st, hdr, data = req("GET", "/api/zip?" + q, timeout=30)
    znames = zipfile.ZipFile(io.BytesIO(data)).namelist()
    check("zip: несколько путей", st == 200 and "a.txt" in znames and "вложенная/b.bin" in znames, znames)
    st, obj = api("GET", "/api/zip", [("path", str(TMP / "нет"))])
    check("zip: вне памяти -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, obj = api("GET", "/api/zip", [])
    check("zip: без путей -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, obj = api("POST", "/api/move", [("path", str(zp / "a.txt")), ("dest_dir", str(vol1 / "Zip папка" / "вложенная"))])
    check("move после zip: сервер работает", obj.get("ok") is True and (zp / "вложенная" / "a.txt").read_bytes() == b"zip-a", obj)

    # кириллица в URL-параметрах и пробелы
    (vol1 / "файл с пробелом.txt").write_bytes(b"space")
    st, obj = api("GET", "/api/list", [("path", str(vol1))])
    enames = [e["name"] for e in obj.get("entries", [])]
    check("list: кириллица и пробелы после операций", "файл с пробелом.txt" in enames and "Отчёт за декабрь (final).pdf" in enames and cname == "Отчёт за декабрь (final).pdf", enames)

    # --- веб-режим (страница отдаётся телефоном, вход по коду)
    web_src = WEB_HTML_PATH.read_bytes()
    st, hdr, data = req("GET", "/")
    text = data.decode("utf-8", errors="replace")
    check("web: GET / отдаёт страницу без токена", st == 200 and "faylik" in text and "Код доступа" in text
          and "login-view" in text and hdr.get("Content-Type", "").startswith("text/html"), (st, hdr.get("Content-Type")))
    check("web: в странице нет API-токена", TOKEN not in text)
    check("web: светлая и тёмная темы (медиазапрос + переключатель)",
          "prefers-color-scheme: dark" in text and 'data-theme="dark"' in text and 'id="theme-btn"' in text)
    check("web: автообновление списка (pollDir по таймеру)",
          "function pollDir()" in text and "setInterval(pollDir, AUTO_REFRESH_MS)" in text)
    check("web: сортировка, поиск, мультивыделение и прогресс",
          'id="sort-name"' in text and 'id="sort-size"' in text and 'id="sort-mtime"' in text
          and 'id="sort-type"' in text and 'id="filter"' in text and 'id="check-all"' in text
          and 'id="sel-bar"' in text and 'id="move-modal"' in text and 'id="upload-stats"' in text
          and "function currentView()" in text and "function downloadSelected()" in text
          and "function confirmMove()" in text and "function renderVolumeSpace" in text
          and "apiUrl('zip'" in text and "function measureFolderSize" in text)
    check("web: страница совпадает с ассетом", data == web_src, (len(data), len(web_src)))
    st, hdr, data = req("GET", "/index.html")
    check("web: /index.html тоже отдаёт страницу", st == 200 and data == web_src, st)
    st, _, data = req("GET", "/favicon.ico")
    check("web: favicon -> 204", st == 204, st)
    st, _, data = req("GET", "/api/list?path=@root")
    check("web: api без токена -> 403", st == 403, st)
    st, _, data = req("GET", "/api/list?path=@root&token=wrong")
    check("web: api с неверным токеном -> 403", st == 403, st)

    st, obj = api("POST", "/api/web/auth", [("code", "000000")], token=None)
    check("web auth: неверный код -> 403", st == 403 and obj.get("ok") is False, (st, obj))
    st, obj = api("POST", "/api/web/auth", [("code", WEB_CODE)], token=None)
    check("web auth: верный код -> выдаёт токен приложения", st == 200 and obj.get("ok") is True
          and obj.get("token") == TOKEN and obj.get("name") == "Realme 8", (st, obj))
    web_token = obj.get("token")
    st, obj = api("GET", "/api/list", [("path", "@root")], token=web_token)
    check("web: список томов по токену из входа", st == 200 and len(obj.get("entries") or []) == 2, obj)
    st, obj = api("POST", "/api/mkdir", [("path", str(vol1)), ("name", "Веб папка")], token=web_token)
    check("web: создание папки", obj.get("ok") is True and (vol1 / "Веб папка").is_dir(), obj)
    payload = os.urandom(20000)
    st, obj = api("POST", "/api/upload", [("path", str(vol1 / "Веб папка")), ("name", "с браузера.bin")],
                  body=payload, headers={"Content-Type": "application/octet-stream"}, token=web_token)
    check("web: загрузка файла из браузера", st == 200 and obj.get("ok") is True and obj.get("name") == "с браузера.bin"
          and (vol1 / "Веб папка" / "с браузера.bin").read_bytes() == payload, obj)
    q = urllib.parse.urlencode([("path", str(vol1 / "Веб папка" / "с браузера.bin")), ("token", web_token)])
    st, hdr, data = req("GET", "/api/file?" + q)
    check("web: скачивание файла", st == 200 and data == payload and "attachment" in hdr.get("Content-Disposition", ""), (st, len(data)))
    st, obj = api("POST", "/api/rename", [("path", str(vol1 / "Веб папка" / "с браузера.bin")), ("new_name", "переименован.bin")], token=web_token)
    check("web: переименование", st == 200 and obj.get("ok") is True and (vol1 / "Веб папка" / "переименован.bin").exists(), obj)
    st, obj = api("POST", "/api/delete", [("path", str(vol1 / "Веб папка" / "переименован.bin"))], token=web_token)
    check("web: удаление", st == 200 and obj.get("ok") is True and not (vol1 / "Веб папка" / "переименован.bin").exists(), obj)

    for _ in range(5):
        st, obj = api("POST", "/api/web/auth", [("code", "111111")], token=None)
    check("web auth: 5 неверных кодов -> 403", st == 403, (st, obj))
    st, obj = api("POST", "/api/web/auth", [("code", "222222")], token=None)
    check("web auth: после 5 ошибок -> 429 блокировка", st == 429 and "подождите" in obj.get("error", "").lower(), (st, obj))
    st, obj = api("POST", "/api/web/auth", [("code", WEB_CODE)], token=None)
    check("web auth: блокировка действует и на верный код", st == 429, (st, obj))

    # --- keep-alive, TCP_NODELAY и параллельные запросы
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    try:
        conn.request("GET", "/api/info?token=" + TOKEN)
        r1 = conn.getresponse()
        b1 = r1.read()
        hdr1 = dict(r1.getheaders())
        sock1 = conn.sock
        conn.request("GET", "/api/list?token=" + TOKEN + "&path=" + urllib.parse.quote("@root"))
        r2 = conn.getresponse()
        b2 = r2.read()
        hdr2 = dict(r2.getheaders())
        sock2 = conn.sock
    finally:
        conn.close()
    check("keep-alive: два запроса по одному соединению", r1.status == 200 and r2.status == 200
          and sock1 is not None and sock1 is sock2
          and hdr1.get("Connection", "").lower() == "keep-alive" and hdr2.get("Connection", "").lower() == "keep-alive"
          and json.loads(b2.decode("utf-8")).get("ok") is True,
          (r1.status, r2.status, sock1 is sock2, hdr1.get("Connection"), hdr2.get("Connection")))

    ka_payload = b"keep-close" * 100
    st, hdr, data = req("POST", "/api/upload?token=" + TOKEN + "&path=" + urllib.parse.quote(str(vol1)) + "&name=" + urllib.parse.quote("ka.bin"),
                        body=ka_payload, headers={"Content-Type": "application/octet-stream"})
    check("upload: ответ Connection: close и файл сохранён", st == 200 and hdr.get("Connection", "").lower() == "close"
          and (vol1 / "ka.bin").read_bytes() == ka_payload, (st, hdr.get("Connection")))

    big = os.urandom(300000)
    (vol1 / "parallel.bin").write_bytes(big)
    par_errs = []

    def par_fetch():
        try:
            qq = urllib.parse.urlencode([("token", TOKEN), ("path", str(vol1 / "parallel.bin"))])
            st2, h2, d2 = req("GET", "/api/file?" + qq, timeout=30)
            if st2 != 200 or d2 != big:
                par_errs.append(("bad", st2, len(d2)))
        except Exception as exc2:
            par_errs.append(str(exc2))

    threads = [threading.Thread(target=par_fetch) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("4 параллельных скачивания файла", not par_errs, par_errs)

finally:
    proc.terminate()
    try:
        out, _ = proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
    print("\n--- вывод PhoneServer ---")
    print(out.decode("utf-8", errors="replace")[:1500])
    failed = [n for n, ok in results if not ok]
    print(f"\nИтого: {len(results) - len(failed)}/{len(results)} пройдено")
    if failed:
        print("ПРОВАЛЫ:", failed)
        sys.exit(1)
    shutil.rmtree(TMP, ignore_errors=True)
