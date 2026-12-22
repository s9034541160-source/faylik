import http.client
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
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


def get(path, host_header=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    headers = {}
    if host_header:
        headers["Host"] = host_header
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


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
