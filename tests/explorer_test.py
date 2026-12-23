import http.client
import inspect
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))

try:
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler
    from pyftpdlib.servers import FTPServer
except ImportError:
    raise SystemExit("Для FTP-теста установите pyftpdlib: pip install pyftpdlib")

import explorer as ex

TMP = Path(tempfile.mkdtemp(prefix="faylik-explorer-test-"))
PORT = 18770
FTP_PORT = 12121

results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)[:400]) if (extra and not cond) else ""))


# ---------------------------------------------------------------- FTP server
phone_root = TMP / "phone"
(phone_root / "DCIM" / "Camera").mkdir(parents=True)
(phone_root / "DCIM" / "Camera" / "IMG_0001.jpg").write_bytes(os.urandom(5000))
(phone_root / "Download").mkdir()
(phone_root / "root note.txt").write_bytes("hello from phone".encode())
(phone_root / "Пустой файл.txt").write_bytes(b"")
img_bytes = (phone_root / "DCIM" / "Camera" / "IMG_0001.jpg").read_bytes()

authorizer = DummyAuthorizer()
authorizer.add_user("user", "pass", str(phone_root), perm="elradfmwMT")
handler = FTPHandler
handler.authorizer = authorizer
handler.banner = ""
ftp_server = FTPServer(("127.0.0.1", FTP_PORT), handler)
ftp_thread = threading.Thread(target=lambda: ftp_server.serve_forever(timeout=0.2), daemon=True)
ftp_thread.start()

expl_env = dict(os.environ)
expl_env["FAYLIK_PAIRS_FILE"] = str(TMP / ("pairs-explorer-test-%d.json" % os.getpid()))
proc = subprocess.Popen(
    [sys.executable, str(APP / "explorer.py"), "--port", str(PORT), "--no-open"],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=expl_env,
)
proc2 = None


def get_at(port, path, host_header=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    headers = {}
    if host_header:
        headers["Host"] = host_header
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


def get(path, host_header=None):
    return get_at(PORT, path, host_header)


TOKEN = None


def api(path, payload=None, token=None, host=None, timeout=60):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    headers = {"Content-Type": "application/json", "X-Token": TOKEN if token is None else token}
    if host:
        headers["Host"] = host
    body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode("utf-8")
    conn.request("POST", path, body=body, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    try:
        obj = json.loads(data)
    except Exception:
        obj = {"raw": data.decode("utf-8", errors="replace")}
    return resp.status, obj


def wait_job(job_id, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st, obj = api("/api/job", {"id": job_id})
        job = obj.get("job")
        if job and job["state"] != "running":
            return job
        time.sleep(0.15)
    raise RuntimeError("job timeout")


try:
    deadline = time.time() + 15
    page = ""
    while time.time() < deadline:
        try:
            st, data = get("/")
            if st == 200:
                page = data.decode("utf-8")
                break
        except OSError:
            time.sleep(0.2)
    check("сервер explorer запустился", bool(page))
    m = re.search(r'var TOKEN = "([^"]+)";', page)
    check("токен найден в странице", bool(m))
    TOKEN = m.group(1) if m else ""
    check("плейсхолдер токена заменён", "/*__TOKEN__*/null" not in page)

    # --- защита
    st, _ = get("/", host_header="evil.example:18770")
    check("чужой Host -> 403 на странице", st == 403, st)
    st, obj = api("/api/local/list", {"path": "@home"}, token="wrong")
    check("неверный токен -> 403", st == 403 and obj.get("ok") is False, (st, obj))
    st, obj = api("/api/local/list", {"path": "@home"}, host="evil.example:18770")
    check("чужой Host -> 403 на API", st == 403, st)
    st, data = get("/favicon.ico")
    check("favicon -> 204", st == 204, st)

    # --- локальная ФС
    st, obj = api("/api/local/list", {"path": "@home"})
    names = [e["name"] for e in obj.get("entries", [])]
    check("local @home: ярлыки", st == 200 and "Этот компьютер" in names and "Домашняя папка" in names, names)
    check("local @home: не для записи", obj.get("writable") is False and obj.get("parent") is None, obj.get("writable"))
    st, obj = api("/api/local/list", {"path": "@drives"})
    check("local @drives: диски", st == 200 and len(obj.get("entries", [])) >= 1 and obj.get("parent") == "@home", obj.get("entries"))

    pc = TMP / "pc"
    (pc / "Папка").mkdir(parents=True)
    (pc / "Папка" / "a.txt").write_text("A", encoding="utf-8")
    (pc / "b.txt").write_text("B" * 2048, encoding="utf-8")
    (pc / "z.bin").write_bytes(os.urandom(100))
    st, obj = api("/api/local/list", {"path": str(pc)})
    entries = obj.get("entries", [])
    enames = [e["name"] for e in entries]
    check("local list: содержимое и сортировка", st == 200 and enames[0] == "Папка" and "b.txt" in enames and "z.bin" in enames, enames)
    b_entry = next((e for e in entries if e["name"] == "b.txt"), {})
    check("local list: размер файла", b_entry.get("size") == 2048 and b_entry.get("is_dir") is False, b_entry)
    check("local list: crumbs и parent", obj.get("crumbs", [{}])[-1].get("name") == "pc" and obj.get("parent") == str(TMP), (obj.get("parent"), obj.get("crumbs")))
    check("local list: writable", obj.get("writable") is True)

    st, obj = api("/api/local/mkdir", {"path": str(pc), "name": "Новая папка"})
    check("local mkdir", obj.get("ok") is True and (pc / "Новая папка").is_dir(), obj)
    st, obj = api("/api/local/mkdir", {"path": str(pc), "name": "Новая папка"})
    check("local mkdir дубликат -> ошибка", obj.get("ok") is False and "Уже существует" in obj.get("error", ""), obj)
    st, obj = api("/api/local/mkdir", {"path": str(pc), "name": "плохое/имя"})
    check("local mkdir недопустимое имя -> ошибка", obj.get("ok") is False, obj)

    st, obj = api("/api/local/rename", {"path": str(pc / "b.txt"), "new_name": "b2.txt"})
    check("local rename", obj.get("ok") is True and not (pc / "b.txt").exists() and (pc / "b2.txt").is_file(), obj)
    (pc / "existing.txt").write_text("E", encoding="utf-8")
    st, obj = api("/api/local/rename", {"path": str(pc / "b2.txt"), "new_name": "existing.txt"})
    check("local rename в существующее -> ошибка", obj.get("ok") is False and (pc / "b2.txt").is_file(), obj)
    (pc / "existing.txt").unlink()
    st, obj = api("/api/local/rename", {"path": "D:\\", "new_name": "X"})
    check("local rename корня -> ошибка", obj.get("ok") is False, obj)

    st, obj = api("/api/local/delete", {"paths": [str(pc / "b2.txt")]})
    check("local delete -> корзина", obj.get("ok") is True and obj.get("recycled") is True and not (pc / "b2.txt").exists(), obj)
    st, obj = api("/api/local/delete", {"paths": ["D:\\"]})
    check("local delete корня -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/local/delete", {"paths": []})
    check("local delete пусто -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/local/list", {"path": str(TMP / "no-such-dir")})
    check("local list несуществующей -> ошибка", obj.get("ok") is False and "не найдена" in obj.get("error", "").lower(), obj)

    # --- FTP: подключение
    st, obj = api("/api/session", {"backend": "ftp", "host": "127.0.0.1", "port": FTP_PORT, "user": "user", "pass": "wrong"})
    check("FTP неверный пароль -> ошибка", obj.get("ok") is False and "Не удалось подключиться" in obj.get("error", ""), obj)
    st, obj = api("/api/session", {"backend": "ftp", "host": "127.0.0.1", "port": 12129, "user": "user", "pass": "pass"})
    check("FTP закрытый порт -> ошибка", obj.get("ok") is False, obj)

    st, obj = api("/api/session", {"backend": "ftp", "host": "127.0.0.1", "port": FTP_PORT, "user": "user", "pass": "pass"})
    enames = [e["name"] for e in obj.get("entries", [])]
    check("FTP подключение и листинг корня", obj.get("ok") is True and {"DCIM", "Download", "root note.txt", "Пустой файл.txt"} <= set(enames), enames)
    dcm = next((e for e in obj.get("entries", []) if e["name"] == "DCIM"), {})
    check("FTP листинг: папка DCIM", dcm.get("is_dir") is True and dcm.get("path") == "/DCIM", dcm)

    st, obj = api("/api/phone/list", {"backend": "ftp", "path": "/DCIM/"})
    check("FTP листинг /DCIM/ (нормализация пути)", obj.get("ok") is True and obj.get("path") == "/DCIM" and [e["name"] for e in obj["entries"]] == ["Camera"], obj)
    st, obj = api("/api/phone/list", {"backend": "ftp", "path": "/DCIM/Camera"})
    cam = obj["entries"][0] if obj.get("entries") else {}
    check("FTP листинг файла с размером", cam.get("name") == "IMG_0001.jpg" and cam.get("size") == 5000 and cam.get("is_dir") is False, cam)
    check("FTP листинг: mtime есть", isinstance(cam.get("mtime"), int), cam)

    st, obj = api("/api/phone/mkdir", {"backend": "ftp", "path": "/", "name": "Новая папка"})
    check("FTP mkdir", obj.get("ok") is True and (phone_root / "Новая папка").is_dir(), obj)
    st, obj = api("/api/phone/mkdir", {"backend": "ftp", "path": "/", "name": "Новая папка"})
    check("FTP mkdir дубликат -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/phone/mkdir", {"backend": "ftp", "path": "/", "name": "a/b"})
    check("FTP mkdir слэш -> ошибка", obj.get("ok") is False and "Недопустимое имя" in obj.get("error", ""), obj)

    st, obj = api("/api/phone/rename", {"backend": "ftp", "path": "/Новая папка", "new_name": "Переименована"})
    check("FTP rename", obj.get("ok") is True and (phone_root / "Переименована").is_dir() and not (phone_root / "Новая папка").exists(), obj)
    st, obj = api("/api/phone/delete", {"backend": "ftp", "path": "/", "names": ["Переименована"]})
    check("FTP delete папки", obj.get("ok") is True and not (phone_root / "Переименована").exists(), obj)
    st, obj = api("/api/phone/delete", {"backend": "ftp", "path": "/", "names": [".."]})
    check("FTP delete '..' -> ошибка", obj.get("ok") is False, obj)

    # --- FTP: отправка на телефон (папка + файл + совпадение имён)
    src = TMP / "src"
    (src / "Отправка" / "фото" / "вложенная").mkdir(parents=True)
    (src / "Отправка" / "файл 1.txt").write_bytes(b"one")
    (src / "Отправка" / "фото" / "обои.jpg").write_bytes(os.urandom(300000))
    (src / "Отправка" / "фото" / "вложенная" / "deep.bin").write_bytes(os.urandom(70000))
    (src / "Отправка" / "дубль.txt").write_bytes(b"v1")
    (src / "single.txt").write_bytes(b"single-new")
    api("/api/phone/mkdir", {"backend": "ftp", "path": "/", "name": "Загрузки"})

    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "ftp", "items": [str(src / "Отправка"), str(src / "single.txt")], "dest": "/Загрузки"})
    check("transfer to_phone старт", obj.get("ok") is True and obj.get("job"), obj)
    job = wait_job(obj["job"])
    check("FTP to_phone job done", job["state"] == "done" and job["total"] == 5 and job["done"] == 5, job)
    dest_root = phone_root / "Загрузки"
    check("FTP to_phone: файл с пробелом", (dest_root / "Отправка" / "файл 1.txt").read_bytes() == b"one")
    check("FTP to_phone: большая картинка", (dest_root / "Отправка" / "фото" / "обои.jpg").read_bytes() == (src / "Отправка" / "фото" / "обои.jpg").read_bytes())
    check("FTP to_phone: вложенная папка", (dest_root / "Отправка" / "фото" / "вложенная" / "deep.bin").read_bytes() == (src / "Отправка" / "фото" / "вложенная" / "deep.bin").read_bytes())
    check("FTP to_phone: отдельный файл", (dest_root / "single.txt").read_bytes() == b"single-new")

    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "ftp", "items": [str(src / "single.txt")], "dest": "/Загрузки"})
    job = wait_job(obj["job"])
    check("FTP to_phone: дубликат -> (1)", job["state"] == "done" and (dest_root / "single (1).txt").read_bytes() == b"single-new", job)

    # --- FTP: скачивание на компьютер (папка + файлы + пустой файл)
    dl = pc / "Скачано"
    dl.mkdir()
    items = [
        {"name": "DCIM", "path": "/DCIM", "is_dir": True, "size": 0},
        {"name": "root note.txt", "path": "/root note.txt", "is_dir": False, "size": 15},
        {"name": "Пустой файл.txt", "path": "/Пустой файл.txt", "is_dir": False, "size": 0},
    ]
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "ftp", "items": items, "dest": str(dl)})
    check("transfer to_pc старт", obj.get("ok") is True and obj.get("job"), obj)
    job = wait_job(obj["job"])
    check("FTP to_pc job done", job["state"] == "done" and job["total"] == 3 and job["done"] == 3, job)
    check("FTP to_pc: папка DCIM", (dl / "DCIM" / "Camera" / "IMG_0001.jpg").read_bytes() == img_bytes)
    check("FTP to_pc: файл с пробелом", (dl / "root note.txt").read_bytes() == b"hello from phone")
    check("FTP to_pc: пустой файл", (dl / "Пустой файл.txt").is_file() and (dl / "Пустой файл.txt").stat().st_size == 0)
    check("FTP to_pc: .part не остались", not list(dl.rglob("*.part")))

    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "ftp", "items": [{"name": "root note.txt", "path": "/root note.txt", "is_dir": False, "size": 15}], "dest": str(dl)})
    job = wait_job(obj["job"])
    check("FTP to_pc: дубликат -> (1)", job["state"] == "done" and (dl / "root note (1).txt").read_bytes() == b"hello from phone", job)

    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "ftp", "items": [{"name": "root note.txt", "path": "/root note.txt", "is_dir": False, "size": 15}], "dest": str(dl / "нет-папки")})
    check("FTP to_pc: нет папки назначения -> ошибка", obj.get("ok") is False, obj)

    # --- FTP: рекурсивное удаление
    st, obj = api("/api/phone/delete", {"backend": "ftp", "path": "/", "names": ["DCIM"]})
    check("FTP delete папки рекурсивно", obj.get("ok") is True and not (phone_root / "DCIM").exists(), obj)
    st, obj = api("/api/phone/rename", {"backend": "ftp", "path": "/Загрузки/single.txt", "new_name": "single-renamed.txt"})
    check("FTP rename файла", obj.get("ok") is True and (dest_root / "single-renamed.txt").is_file(), obj)
    st, obj = api("/api/phone/delete", {"backend": "ftp", "path": "/", "names": ["Загрузки"]})
    check("FTP delete большой папки", obj.get("ok") is True and not dest_root.exists(), obj)

    # --- отключение FTP
    st, obj = api("/api/ftp/disconnect", {})
    check("FTP disconnect", obj.get("ok") is True, obj)
    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "ftp", "items": [str(src / "single.txt")], "dest": "/"})
    check("FTP transfer без сессии -> ошибка", obj.get("ok") is False and "подключитесь" in obj.get("error", "").lower(), obj)
    st, obj = api("/api/phone/list", {"backend": "ftp", "path": "/"})
    check("FTP list без сессии -> ошибка", obj.get("ok") is False, obj)

    # --- MTP без телефона
    st, obj = api("/api/mtp/devices", {}, timeout=90)
    check("MTP devices без телефона -> пустой список", obj.get("ok") is True and obj.get("devices") == [], obj)
    st, obj = api("/api/phone/list", {"backend": "mtp", "path": "::bad::"}, timeout=90)
    check("MTP list плохой путь -> понятная ошибка", obj.get("ok") is False and "недоступна" in obj.get("error", "").lower(), obj)
    st, obj = api("/api/phone/rename", {"backend": "mtp", "path": "x", "new_name": "y"})
    check("MTP rename -> ошибка про недоступность", obj.get("ok") is False and "MTP" in obj.get("error", ""), obj)
    st, obj = api("/api/phone/list", {"backend": "mtp", "path": "@mtp"})
    check("MTP list @mtp -> ошибка выбора памяти", obj.get("ok") is False, obj)
    st, obj = api("/api/phone/list", {"backend": "nope", "path": "/"})
    check("неизвестный backend -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/local/list", {"path": "@home"})
    st2, obj2 = api("/api/nope", {})
    check("неизвестный API -> ошибка", obj2.get("ok") is False, obj2)

    # --- общий доступ к компьютеру (веб‑режим /w и API как у телефона)
    st, obj = api("/api/share/status", {})
    check("share status до включения", obj.get("ok") is True and obj.get("enabled") is False and obj.get("code") == "", obj)
    st, data = get("/w")
    check("share /w выключен -> 404", st == 404, st)
    st, obj = api("/api/share/start", {})
    share_code = str(obj.get("code") or "")
    check("share start: код 6 цифр и адреса", obj.get("ok") is True and obj.get("enabled") is True
          and bool(re.fullmatch(r"\d{6}", share_code)) and isinstance(obj.get("urls"), list), obj)
    st, obj2 = api("/api/share/start", {})
    check("share start повторно: тот же код", obj2.get("code") == share_code, (share_code, obj2.get("code")))

    def share_req(method, path, params=None, body=None, token=None, headers=None, port=None):
        items = list(params or [])
        if token is not None:
            items.append(("token", token))
        q = urllib.parse.urlencode(items)
        conn = http.client.HTTPConnection("127.0.0.1", port or PORT, timeout=30)
        hdrs = dict(headers or {})
        if body is not None:
            hdrs["Content-Length"] = str(len(body))
        conn.request(method, path + ("?" + q if q else ""), body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        hd = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, hd, data

    def share_json(method, path, params=None, body=None, token=None, headers=None, port=None):
        st_, hd_, data_ = share_req(method, path, params, body, token, headers, port)
        try:
            return st_, json.loads(data_.decode("utf-8"))
        except Exception:
            return st_, {"raw": data_[:200]}

    st, _, data = share_req("POST", "/api/web/auth", [("code", "000000")])
    check("share auth неверный код -> 403", st == 403, st)
    st, _, data = share_req("POST", "/api/web/auth", [("code", share_code)])
    aobj = json.loads(data.decode("utf-8"))
    SHARE_TOKEN = str(aobj.get("token") or "")
    check("share auth верный код -> токен и имя", st == 200 and aobj.get("ok") is True and bool(SHARE_TOKEN) and bool(aobj.get("name")), aobj)
    st, hd, data = share_req("GET", "/w")
    check("share /w отдаёт HTML‑эксплорер", st == 200 and b'id="sel-bar"' in data and b"faylik" in data, st)
    st, obj = share_json("GET", "/api/info", token=SHARE_TOKEN)
    check("share info", obj.get("ok") is True and bool(obj.get("name")) and obj.get("root") == "@root", obj)
    st, obj = share_json("GET", "/api/list", [("path", "@root")], token="wrong")
    check("share list неверный токен -> 403", st == 403, st)
    st, obj = share_json("GET", "/api/list", [("path", "@root")], token=SHARE_TOKEN)
    rnames_share = [e.get("name") for e in obj.get("entries", [])]
    check("share list @root: диски и домашняя папка", obj.get("ok") is True and "Домашняя папка" in rnames_share
          and len(obj.get("entries", [])) >= 2
          and all(e.get("is_dir") is True for e in obj["entries"]), obj)

    share_dir = TMP / "share_ops"
    (share_dir / "Вложенная").mkdir(parents=True)
    (share_dir / "a.txt").write_text("A", encoding="utf-8")
    (share_dir / "Вложенная" / "b.bin").write_bytes(b"B" * 100)
    st, obj = share_json("GET", "/api/list", [("path", str(share_dir))], token=SHARE_TOKEN)
    snames = [e["name"] for e in obj.get("entries", [])]
    check("share list папки: содержимое и объём тома", obj.get("ok") is True and "a.txt" in snames and "Вложенная" in snames
          and isinstance(obj.get("total"), int) and obj.get("total", 0) > 0 and isinstance(obj.get("free"), int), obj)
    st, obj = share_json("GET", "/api/size", [("path", str(share_dir))], token=SHARE_TOKEN)
    check("share size папки", obj.get("ok") is True and obj.get("size") == 101 and obj.get("files") == 2 and obj.get("dirs") == 1, obj)
    st, obj = share_json("POST", "/api/mkdir", [("path", str(share_dir)), ("name", "Новая")], token=SHARE_TOKEN)
    check("share mkdir", obj.get("ok") is True and (share_dir / "Новая").is_dir(), obj)
    st, obj = share_json("POST", "/api/mkdir", [("path", str(share_dir)), ("name", "Новая")], token=SHARE_TOKEN)
    check("share mkdir дубликат -> ошибка", st == 400 and "Уже существует" in obj.get("error", ""), obj)
    up_body = b"hello from browser"
    st, hd, data = share_req("POST", "/api/upload", [("path", str(share_dir)), ("name", "загрузка.txt")], body=up_body, token=SHARE_TOKEN)
    uobj = json.loads(data.decode("utf-8"))
    check("share upload: файл и ответ", st == 200 and uobj.get("ok") is True and uobj.get("name") == "загрузка.txt"
          and (share_dir / "загрузка.txt").read_bytes() == up_body, uobj)
    st, hd, data = share_req("POST", "/api/upload", [("path", str(share_dir)), ("name", "загрузка.txt")], body=b"second", token=SHARE_TOKEN)
    uobj = json.loads(data.decode("utf-8"))
    check("share upload дубликат -> (1)", uobj.get("ok") is True and uobj.get("name") == "загрузка (1).txt"
          and (share_dir / "загрузка (1).txt").read_bytes() == b"second", uobj)
    st, hd, data = share_req("POST", "/api/upload", [("path", str(share_dir)), ("name", "загрузка.txt"), ("overwrite", "1")], body=b"new!", token=SHARE_TOKEN)
    uobj = json.loads(data.decode("utf-8"))
    check("share upload overwrite", uobj.get("ok") is True and uobj.get("name") == "загрузка.txt"
          and (share_dir / "загрузка.txt").read_bytes() == b"new!", uobj)
    st, hd, data = share_req("GET", "/api/file", [("path", str(share_dir / "a.txt"))], token=SHARE_TOKEN)
    check("share скачивание файла", st == 200 and data == b"A" and "attachment" in hd.get("content-disposition", ""), (st, hd))
    st, obj = share_json("POST", "/api/rename", [("path", str(share_dir / "a.txt")), ("new_name", "a2.txt")], token=SHARE_TOKEN)
    check("share rename", obj.get("ok") is True and (share_dir / "a2.txt").is_file() and not (share_dir / "a.txt").exists(), obj)
    st, obj = share_json("POST", "/api/copy", [("path", str(share_dir / "a2.txt")), ("dest_dir", str(share_dir / "Вложенная"))], token=SHARE_TOKEN)
    check("share copy", obj.get("ok") is True and obj.get("processed") == 1 and (share_dir / "Вложенная" / "a2.txt").read_text(encoding="utf-8") == "A", obj)
    st, obj = share_json("POST", "/api/move", [("path", str(share_dir / "Вложенная" / "a2.txt")), ("dest_dir", str(share_dir))], token=SHARE_TOKEN)
    check("share move дубликат -> (1)", obj.get("ok") is True and obj.get("processed") == 1
          and (share_dir / "a2 (1).txt").read_text(encoding="utf-8") == "A"
          and not (share_dir / "Вложенная" / "a2.txt").exists(), obj)
    st, obj = share_json("POST", "/api/copy", [("path", str(share_dir / "Вложенная")), ("dest_dir", str(share_dir / "Вложенная"))], token=SHARE_TOKEN)
    check("share copy папки внутрь себя -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, obj = share_json("POST", "/api/delete", [("path", str(share_dir / "загрузка (1).txt"))], token=SHARE_TOKEN)
    check("share delete", obj.get("ok") is True and not (share_dir / "загрузка (1).txt").exists(), obj)
    st, obj = share_json("POST", "/api/delete", [("path", "C:\\")], token=SHARE_TOKEN)
    check("share delete корня диска -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, hd, data = share_req("GET", "/api/zip", [("path", str(share_dir)), ("name", "архив.zip")], token=SHARE_TOKEN)
    check("share zip: ответ application/zip и Connection: close", st == 200 and hd.get("content-type") == "application/zip" and hd.get("connection", "").lower() == "close", (st, hd))
    zf = zipfile.ZipFile(io.BytesIO(data))
    znames = zf.namelist()
    check("share zip: файлы и папки", "share_ops/" in znames and "share_ops/a2.txt" in znames
          and "share_ops/Вложенная/b.bin" in znames and zf.read("share_ops/a2.txt") == b"A" and zf.read("share_ops/Вложенная/b.bin") == b"B" * 100, znames)
    st, obj = share_json("GET", "/api/zip", [("path", "\\\\faylik-no-such-host\\share\\x")], token=SHARE_TOKEN)
    check("share путь вне доступа -> ошибка", st == 400 and obj.get("ok") is False, obj)
    st, obj = api("/api/share/stop", {})
    check("share stop", obj.get("ok") is True and obj.get("enabled") is False, obj)
    st, data = get("/w")
    check("share /w после остановки -> 404", st == 404, st)
    st, obj = share_json("GET", "/api/list", [("path", "@root")], token=SHARE_TOKEN)
    check("share list после остановки -> 403", st == 403, obj)
    st, obj = api("/api/share/start", {})
    check("share повторный запуск: доступ включён", obj.get("ok") is True and obj.get("enabled") is True, obj)
    st, obj = share_json("GET", "/api/info", token=SHARE_TOKEN)
    check("share постоянный токен работает после повторного включения", st == 200 and obj.get("ok") is True, obj)
    share_file = TMP / ("pairs-explorer-test-%d.json" % os.getpid())
    try:
        sf = json.loads(share_file.read_text(encoding="utf-8"))
    except Exception:
        sf = {}
    check("share токен сохранён в файл", sf.get("share_token") == SHARE_TOKEN, sf.get("share_token"))
    st, obj = api("/api/share/stop", {})
    check("share снова остановлен", obj.get("ok") is True and obj.get("enabled") is False, obj)

    # --- вкладка «Другой ПК»: подключение к проводнику на втором компьютере
    PORT2 = 18771
    env2 = dict(os.environ)
    env2["FAYLIK_PAIRS_FILE"] = str(TMP / ("pairs-net-test-%d.json" % os.getpid()))
    proc2 = subprocess.Popen(
        [sys.executable, str(APP / "explorer.py"), "--port", str(PORT2), "--no-open"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env2,
    )
    page2 = ""
    deadline2 = time.time() + 15
    while time.time() < deadline2:
        try:
            st2, data2 = get_at(PORT2, "/")
            if st2 == 200:
                page2 = data2.decode("utf-8")
                break
        except OSError:
            time.sleep(0.2)
    m2 = re.search(r'var TOKEN = "([^"]+)";', page2)
    TOKEN2 = m2.group(1) if m2 else ""
    check("второй explorer запустился (другой ПК)", bool(TOKEN2))

    def api_at(port, path, payload=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        headers = {"Content-Type": "application/json", "X-Token": TOKEN2 if token is None else token}
        body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode("utf-8")
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(data)
        except Exception:
            return resp.status, {"raw": data[:200]}

    st, obj = api_at(PORT2, "/api/share/start", {})
    code2 = str(obj.get("code") or "")
    check("второй ПК: доступ включён", obj.get("ok") is True and obj.get("enabled") is True and bool(re.fullmatch(r"\d{6}", code2)), obj)
    st, obj = api("/api/net/status", {})
    check("net status до подключения", obj.get("ok") is True and obj.get("connected") is False and obj.get("saved") == [], obj)
    st, obj = api("/api/net/connect", {"url": "http://127.0.0.1:%d/w" % PORT2, "code": "000000"})
    check("net connect неверный код -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/net/connect", {"url": "127.0.0.1:%d" % PORT2, "code": code2})
    check("net connect: URL без схемы и /w", obj.get("ok") is True and bool(obj.get("name")) and obj.get("port") == PORT2, obj)
    net_url = "http://127.0.0.1:%d" % PORT2
    net_saved = obj.get("saved") or []
    check("net connect сохраняет компьютер в списке", len(net_saved) == 1 and net_saved[0].get("url") == net_url
          and bool(net_saved[0].get("name")) and net_saved[0].get("has_token") is True
          and "token" not in net_saved[0], net_saved)
    pairs_path = TMP / ("pairs-explorer-test-%d.json" % os.getpid())
    try:
        pf = json.loads(pairs_path.read_text(encoding="utf-8"))
    except Exception:
        pf = {}
    net_entry_file = ((pf.get("net_pcs") or [{}])[0] or {})
    check("net сохранённый компьютер записан в файл с токеном",
          net_entry_file.get("url") == net_url and bool(net_entry_file.get("token")), pf.get("net_pcs"))
    st, obj = api("/api/net/status", {})
    check("net status после подключения", obj.get("ok") is True and obj.get("connected") is True and obj.get("port") == PORT2
          and len(obj.get("saved") or []) == 1, obj)
    st, obj = api("/api/phone/list", {"backend": "net", "path": "@root"})
    net_roots = [e["name"] for e in obj.get("entries", [])]
    check("net list @root: диски и домашняя папка", obj.get("ok") is True and "Домашняя папка" in net_roots and len(net_roots) >= 2, net_roots)
    net_dir = TMP / "net_ops"
    net_dir.mkdir()
    (net_dir / "one.txt").write_text("one", encoding="utf-8")
    st, obj = api("/api/phone/list", {"backend": "net", "path": str(net_dir)})
    check("net list папки", obj.get("ok") is True and any(e["name"] == "one.txt" for e in obj.get("entries", [])), obj)
    st, obj = api("/api/phone/mkdir", {"backend": "net", "path": str(net_dir), "name": "С сетевого ПК"})
    check("net mkdir", obj.get("ok") is True and (net_dir / "С сетевого ПК").is_dir(), obj)
    (net_dir / "two.txt").write_text("two", encoding="utf-8")
    st, obj = api("/api/phone/rename", {"backend": "net", "path": str(net_dir / "two.txt"), "new_name": "two2.txt"})
    check("net rename", obj.get("ok") is True and (net_dir / "two2.txt").is_file(), obj)
    st, obj = api("/api/phone/size", {"backend": "net", "path": str(net_dir)})
    check("net size", obj.get("ok") is True and obj.get("files") == 2 and obj.get("size") == 6, obj)
    st, obj = api("/api/app/paste", {"backend": "net", "op": "copy", "items": [str(net_dir / "one.txt")], "dest": str(net_dir / "С сетевого ПК")})
    check("net paste copy", obj.get("ok") is True and obj.get("processed") == 1 and (net_dir / "С сетевого ПК" / "one.txt").read_text(encoding="utf-8") == "one", obj)
    send_src = TMP / "net_send"
    (send_src / "вложенная").mkdir(parents=True)
    (send_src / "файл.txt").write_bytes(b"net file")
    (send_src / "вложенная" / "deep.bin").write_bytes(os.urandom(2000))
    net_dest = net_dir / "Приём"
    net_dest.mkdir()
    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "net", "items": [str(send_src / "файл.txt"), str(send_src / "вложенная")], "dest": str(net_dest)})
    check("net transfer to_phone старт", obj.get("ok") is True and obj.get("job"), obj)
    job = wait_job(obj["job"])
    check("net transfer to_phone файлы на месте", job["state"] == "done" and (net_dest / "файл.txt").read_bytes() == b"net file"
          and (net_dest / "вложенная" / "deep.bin").is_file(), job)
    dl_net = TMP / "net_dl"
    dl_net.mkdir()
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "net", "items": [
        {"name": "файл.txt", "path": str(net_dest / "файл.txt"), "is_dir": False, "size": 8},
        {"name": "вложенная", "path": str(net_dest / "вложенная"), "is_dir": True, "size": 0},
    ], "dest": str(dl_net)})
    job = wait_job(obj["job"])
    check("net transfer to_pc файлы на месте", job["state"] == "done" and (dl_net / "файл.txt").read_bytes() == b"net file"
          and (dl_net / "вложенная" / "deep.bin").is_file(), job)
    st, obj = api("/api/phone/delete", {"backend": "net", "path": str(net_dir), "names": ["С сетевого ПК"]})
    check("net delete", obj.get("ok") is True and not (net_dir / "С сетевого ПК").exists(), obj)
    st, obj = api("/api/net/disconnect", {})
    check("net disconnect", obj.get("ok") is True, obj)
    st, obj = api("/api/net/status", {})
    saved = obj.get("saved") or []
    check("net сохранённый компьютер остаётся после отключения",
          obj.get("connected") is False and len(saved) == 1 and saved[0].get("url") == net_url, obj)
    st, obj = api("/api/net/saved", {})
    check("net saved endpoint", obj.get("ok") is True and len(obj.get("saved") or []) == 1, obj)
    st, obj = api("/api/net/connect_saved", {"url": net_url})
    check("net connect_saved без кода подключается по сохранённому токену",
          obj.get("ok") is True and obj.get("port") == PORT2 and bool(obj.get("name")), obj)
    st, obj = api("/api/phone/list", {"backend": "net", "path": "@root"})
    check("net connect_saved: список дисков работает",
          obj.get("ok") is True and any(e.get("name") == "Домашняя папка" for e in obj.get("entries", [])), obj)
    st, obj = api("/api/net/disconnect", {})
    check("net disconnect после connect_saved", obj.get("ok") is True, obj)
    st, obj = api("/api/net/forget", {"url": "127.0.0.1:%d" % PORT2})
    check("net forget удаляет сохранённый", obj.get("ok") is True and obj.get("saved") == [], obj)
    st, obj = api("/api/net/connect_saved", {"url": net_url})
    check("net connect_saved неизвестный компьютер -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/net/status", {})
    check("net forget сохраняется в состоянии", obj.get("saved") == [], obj)
    st, obj = api("/api/phone/list", {"backend": "net", "path": "@root"})
    check("net list после отключения -> ошибка", obj.get("ok") is False and "не подключён" in obj.get("error", "").lower(), obj)

    # --- юнит-тесты парсера листингов FTP и имён
    p = ex.parse_list_line("-rw-r--r--   1 user group     1234 Jan 15 10:30 my file.txt")
    check("parse LIST unix файл", p and p["name"] == "my file.txt" and p["size"] == 1234 and p["is_dir"] is False, p)
    p = ex.parse_list_line("drwxr-xr-x   2 user group     4096 Feb  3  2023 DCIM")
    check("parse LIST unix папка", p and p["name"] == "DCIM" and p["is_dir"] is True and p["size"] == 0, p)
    p = ex.parse_list_line("04-12-24  10:31AM       <DIR>          Folder Name")
    check("parse LIST DOS папка", p and p["name"] == "Folder Name" and p["is_dir"] is True, p)
    p = ex.parse_list_line("04-12-24  10:31AM             2048 file.bin")
    check("parse LIST DOS файл", p and p["name"] == "file.bin" and p["size"] == 2048 and p["is_dir"] is False, p)
    check("ftp_norm пути", ex.ftp_norm("") == "/" and ex.ftp_norm("/a/b/../c/") == "/a/c" and ex.ftp_norm("a/b") == "/a/b" and ex.ftp_norm("//x") == "/x", [ex.ftp_norm(""), ex.ftp_norm("/a/b/../c/"), ex.ftp_norm("a/b")])
    check("clean_local_name", ex.clean_local_name('a<b>:c?.txt') == "a_b__c_.txt" and ex.clean_local_name("../../evil.txt") == "evil.txt", ex.clean_local_name('a<b>:c?.txt'))
    check("clean_local_name зарезервированное", ex.clean_local_name("CON.txt") == "_CON.txt", ex.clean_local_name("CON.txt"))

    # --- JS-синтаксис страницы
    node = shutil.which("node")
    if node:
        scripts = re.findall(r"<script>([\s\S]*?)</script>", page)
        check("explorer.html: один inline-скрипт", len(scripts) == 1, len(scripts))
        js_file = TMP / "explorer.js"
        js_file.write_text(scripts[0], encoding="utf-8")
        res = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
        check("explorer.html: JS без синтаксических ошибок", res.returncode == 0, res.stderr[:800])
    else:
        check("node найден", False)

finally:
    proc.terminate()
    try:
        out, _ = proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
    if proc2 is not None:
        try:
            proc2.terminate()
            proc2.communicate(timeout=5)
        except Exception:
            try:
                proc2.kill()
            except Exception:
                pass
    try:
        ftp_server.close_all()
    except Exception:
        pass
    print("\n--- output сервера ---")
    print(out.decode("utf-8", errors="replace"))
    failed = [n for n, ok in results if not ok]
    print(f"\nИтого: {len(results) - len(failed)}/{len(results)} пройдено")
    if failed:
        print("ПРОВАЛЫ:", failed)
        sys.exit(1)
    shutil.rmtree(TMP, ignore_errors=True)
