import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
JAVA_SRC = APP / "android" / "app" / "java" / "ru" / "faylik" / "app" / "PhoneServer.java"
sys.path.insert(0, str(APP))
import explorer as ex

TMP = Path(tempfile.mkdtemp(prefix="faylik-app-test-"))
PORT = 18775
PHONE_PORT = 18960
PHONE_TOKEN = "phonetoken42"
results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)[:400]) if (extra and not cond) else ""))


# ---------------------------------------------------------------- PhoneServer (Java)
classes = TMP / "java_classes"
classes.mkdir()
r = subprocess.run(["javac", "-encoding", "UTF-8", "--release", "8", "-d", str(classes), str(JAVA_SRC)],
                   capture_output=True, text=True)
check("PhoneServer.java компилируется", r.returncode == 0, r.stderr[:400])

vol1 = TMP / "phone_internal"
vol2 = TMP / "phone_sd"
(vol1 / "DCIM" / "Camera").mkdir(parents=True)
(vol1 / "DCIM" / "Camera" / "IMG_0001.jpg").write_bytes(os.urandom(5000))
(vol1 / "Download").mkdir()
(vol1 / "root note.txt").write_bytes("hello from phone".encode("utf-8"))
(vol1 / "Пустой файл.txt").write_bytes(b"")
vol2.mkdir()
(vol2 / "sd.txt").write_bytes(b"sd card")
img_bytes = (vol1 / "DCIM" / "Camera" / "IMG_0001.jpg").read_bytes()

phone_proc = subprocess.Popen(
    ["java", "-cp", str(classes), "ru.faylik.app.PhoneServer", str(PHONE_PORT), PHONE_TOKEN, "Realme 8",
     str(vol1), str(vol2)],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
)

PAIRS_FILE = TMP / "pairs.json"
BASE_ENV = dict(os.environ)
BASE_ENV["FAYLIK_PAIRS_FILE"] = str(PAIRS_FILE)

expl_proc = subprocess.Popen(
    [sys.executable, str(APP / "explorer.py"), "--port", str(PORT), "--no-open"],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=BASE_ENV,
)
expl_proc2 = None

TOKEN = None
LAN_IP = None


def req(method, host, port, path, body=None, headers=None, timeout=30):
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def api(path, payload=None, token=None, host=None, port=None):
    headers = {"Content-Type": "application/json", "X-Token": TOKEN if token is None else token}
    if host:
        headers["Host"] = host
    body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode("utf-8")
    st, hdr, data = req("POST", "127.0.0.1", port or PORT, path, body=body, headers=headers)
    try:
        obj = json.loads(data)
    except Exception:
        obj = {"raw": data[:200]}
    return st, obj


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
            st, _, data = req("GET", "127.0.0.1", PORT, "/")
            if st == 200:
                page = data.decode("utf-8")
                break
        except OSError:
            time.sleep(0.2)
    check("explorer запустился", bool(page))
    m = re.search(r'var TOKEN = "([^"]+)";', page)
    TOKEN = m.group(1)
    LAN_IP = ex.lan_addresses()[0] if ex.lan_addresses() else None
    print("LAN_IP:", LAN_IP)

    # --- JS синтаксис
    node = shutil.which("node")
    if node:
        scripts = re.findall(r"<script>([\s\S]*?)</script>", page)
        check("explorer.html: один inline-скрипт", len(scripts) == 1, len(scripts))
        js_file = TMP / "explorer.js"
        js_file.write_text(scripts[0], encoding="utf-8")
        res = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
        check("explorer.html: JS без синтаксических ошибок", res.returncode == 0, res.stderr[:600])
    st, _, body = req("GET", "127.0.0.1", PORT, "/static/qrcode.js")
    check("qrcode.js отдаётся странице", st == 200 and len(body) > 50000, (st, len(body)))

    # --- выдача APK и страница привязки
    apk_path = APP / "faylik.apk"
    apk_bytes = None
    if apk_path.is_file():
        apk_bytes = apk_path.read_bytes()
        st, hdr, body = req("GET", "127.0.0.1", PORT, "/app.apk")
        check("APK отдаётся", st == 200 and body == apk_bytes and hdr.get("Content-Type") == "application/vnd.android.package-archive", (st, len(body)))
        check("APK — валидный zip (PK)", body[:2] == b"PK")
    else:
        print("SKIP APK отдаётся: нет faylik.apk рядом с explorer.py (соберите APK или скачайте из Releases)")

    st, obj = api("/api/app/paircode", {})
    check("paircode: выдаёт код и URL", obj.get("ok") is True and len(obj.get("code", "")) == 6 and obj.get("paired") is False and len(obj.get("urls", [])) >= 1, obj)
    urls = obj.get("urls") or []
    code = obj.get("code")
    pair_url = urls[0]
    check("paircode: URL ведёт на /pair/<code>", pair_url.endswith("/pair/" + code), pair_url)

    st, _, body = req("GET", "127.0.0.1", PORT, "/pair/" + code)
    text = body.decode("utf-8")
    check("страница /pair/<code>: предлагает скачать APK", st == 200 and "/app.apk" in text and "Скачать faylik" in text, st)
    st, _, body = req("GET", "127.0.0.1", PORT, "/pair/wrongcode")
    check("страница /pair/неверный: код устарел", st == 200 and "истёк" in body.decode("utf-8"), st)

    if LAN_IP:
        st, _, _ = req("GET", LAN_IP, PORT, "/")
        check("PC-страница недоступна по LAN IP", st == 404, st)
        st, _, _ = req("GET", LAN_IP, PORT, "/pair/" + code, headers={"Host": f"{LAN_IP}:{PORT}"})
        check("страница привязки доступна по LAN IP", st == 200, st)
        if apk_bytes is not None:
            st, _, body = req("GET", LAN_IP, PORT, "/app.apk", headers={"Host": f"{LAN_IP}:{PORT}"})
            check("APK доступен по LAN IP", st == 200 and body == apk_bytes, st)

    st, obj = api("/api/app/status", {})
    check("status до привязки: не подключён", obj.get("ok") is True and obj.get("paired") is False, obj)

    # --- регистрация телефона
    phone_url = f"http://127.0.0.1:{PHONE_PORT}"
    reg = {"code": code, "url": phone_url, "token": PHONE_TOKEN, "name": "Realme 8"}

    st, _, data = req("POST", "127.0.0.1", PORT, "/api/pair", body=json.dumps(reg).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
    check("POST /api/pair без X-Faylik -> 403", st == 403, st)

    st, _, data = req("POST", "127.0.0.1", PORT, "/api/pair", body=json.dumps(dict(reg, code="zzzzzz")).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "pair"})
    obj = json.loads(data)
    check("POST /api/pair с неверным кодом -> ошибка", st == 400 and obj.get("ok") is False, obj)

    st, _, data = req("POST", "127.0.0.1", PORT, "/api/pair", body=json.dumps(reg).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "pair"})
    obj = json.loads(data)
    check("POST /api/pair с верным кодом -> ok", st == 200 and obj.get("ok") is True, (st, obj))

    st, _, data = req("POST", "127.0.0.1", PORT, "/api/pair", body=json.dumps(reg).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "pair"})
    check("повторное использование кода -> ошибка", st == 400, st)

    st, obj = api("/api/app/status", {})
    check("status после привязки", obj.get("ok") is True and obj.get("paired") is True and obj.get("name") == "Realme 8" and obj.get("host") == "127.0.0.1", obj)

    # --- листинг через приложение
    st, obj = api("/api/phone/list", {"backend": "app", "path": "@root"})
    roots = obj.get("entries", [])
    check("app list @root: два тома", obj.get("ok") is True and len(roots) == 2 and roots[0]["name"] == "Внутренняя память" and roots[1]["name"] == "Карта памяти (phone_sd)", obj)
    check("app list @root: занято/свободно у томов",
          all(isinstance(r.get("total"), int) and r.get("total", 0) > 0
              and isinstance(r.get("free"), int) and 0 <= r.get("free", -1) <= r.get("total", 0) for r in roots), roots)
    vol1_path = str(vol1.resolve())
    st, obj = api("/api/phone/list", {"backend": "app", "path": vol1_path})
    names = [e["name"] for e in obj.get("entries", [])]
    check("app list: содержимое внутренней памяти", obj.get("ok") is True and {"DCIM", "Download", "root note.txt", "Пустой файл.txt"} <= set(names), names)
    dcm = next((e for e in obj["entries"] if e["name"] == "DCIM"), {})
    check("app list: папка DCIM", dcm.get("is_dir") is True and dcm.get("path") == str(vol1.resolve() / "DCIM"), dcm)
    check("app list папки: total/free тома в ответе",
          isinstance(obj.get("total"), int) and obj.get("total", 0) > 0 and isinstance(obj.get("free"), int), obj)
    exp_size = sum(p.stat().st_size for p in vol1.rglob("*") if p.is_file())
    exp_files = sum(1 for p in vol1.rglob("*") if p.is_file())
    st, obj = api("/api/phone/size", {"backend": "app", "path": vol1_path})
    check("app size: размер, файлы, папки", obj.get("ok") is True and obj.get("size") == exp_size
          and obj.get("files") == exp_files and obj.get("dirs", 0) >= 2, obj)
    st, obj = api("/api/phone/size", {"backend": "app", "path": "@root"})
    check("app size в @root -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/phone/size", {"backend": "mtp", "path": vol1_path})
    check("app size mtp -> ошибка", obj.get("ok") is False, obj)

    # --- операции с телефоном через приложение
    st, obj = api("/api/phone/mkdir", {"backend": "app", "path": vol1_path, "name": "Новая папка"})
    check("app mkdir", obj.get("ok") is True and (vol1 / "Новая папка").is_dir(), obj)
    st, obj = api("/api/phone/mkdir", {"backend": "app", "path": vol1_path, "name": "Новая папка"})
    check("app mkdir дубликат -> ошибка", obj.get("ok") is False and "Уже существует" in obj.get("error", ""), obj)
    st, obj = api("/api/phone/rename", {"backend": "app", "path": str(vol1 / "Новая папка"), "new_name": "Переименована"})
    check("app rename", obj.get("ok") is True and (vol1 / "Переименована").is_dir(), obj)
    st, obj = api("/api/phone/delete", {"backend": "app", "path": vol1_path, "names": ["Переименована"]})
    check("app delete папки", obj.get("ok") is True and not (vol1 / "Переименована").exists(), obj)
    st, obj = api("/api/phone/delete", {"backend": "app", "path": "@root", "names": ["Внутренняя память"]})
    check("app delete корня -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/phone/mkdir", {"backend": "app", "path": "@root", "name": "X"})
    check("app mkdir в @root -> ошибка", obj.get("ok") is False, obj)

    # --- копирование ПК -> телефон
    src = TMP / "src"
    (src / "Отправка" / "фото" / "вложенная").mkdir(parents=True)
    (src / "Отправка" / "файл 1.txt").write_bytes(b"one")
    (src / "Отправка" / "фото" / "обои.jpg").write_bytes(os.urandom(300000))
    (src / "Отправка" / "фото" / "вложенная" / "deep.bin").write_bytes(os.urandom(70000))
    (src / "Отправка" / "дубль.txt").write_bytes(b"v1")
    (src / "single.txt").write_bytes(b"single-new")
    (src / "empty.dat").write_bytes(b"")
    api("/api/phone/mkdir", {"backend": "app", "path": vol1_path, "name": "Загрузки"})
    dest_phone = os.path.join(vol1_path, "Загрузки")

    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app",
                                    "items": [str(src / "Отправка"), str(src / "single.txt"), str(src / "empty.dat")],
                                    "dest": dest_phone})
    check("app to_phone старт", obj.get("ok") is True and obj.get("job"), obj)
    job = wait_job(obj["job"])
    check("app to_phone job done", job["state"] == "done" and job["total"] == 6 and job["done"] == 6, job)
    droot = vol1 / "Загрузки"
    check("app to_phone: файл с пробелом", (droot / "Отправка" / "файл 1.txt").read_bytes() == b"one")
    check("app to_phone: большая картинка", (droot / "Отправка" / "фото" / "обои.jpg").read_bytes() == (src / "Отправка" / "фото" / "обои.jpg").read_bytes())
    check("app to_phone: вложенная папка", (droot / "Отправка" / "фото" / "вложенная" / "deep.bin").read_bytes() == (src / "Отправка" / "фото" / "вложенная" / "deep.bin").read_bytes())
    check("app to_phone: отдельный файл", (droot / "single.txt").read_bytes() == b"single-new")
    check("app to_phone: пустой файл", (droot / "empty.dat").is_file() and (droot / "empty.dat").stat().st_size == 0)

    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app", "items": [str(src / "single.txt")], "dest": dest_phone})
    job = wait_job(obj["job"])
    check("app to_phone: дубликат -> (1)", job["state"] == "done" and (droot / "single (1).txt").read_bytes() == b"single-new", job)

    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app", "items": [str(src / "single.txt")], "dest": "@root"})
    check("app to_phone в @root -> ошибка", obj.get("ok") is False, obj)

    # --- копирование телефон -> ПК
    dl = TMP / "pc" / "Скачано"
    dl.mkdir(parents=True)
    items = [
        {"name": "DCIM", "path": str(vol1 / "DCIM"), "is_dir": True, "size": 0},
        {"name": "root note.txt", "path": str(vol1 / "root note.txt"), "is_dir": False, "size": 15},
        {"name": "Пустой файл.txt", "path": str(vol1 / "Пустой файл.txt"), "is_dir": False, "size": 0},
    ]
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": items, "dest": str(dl)})
    check("app to_pc старт", obj.get("ok") is True and obj.get("job"), obj)
    job = wait_job(obj["job"])
    check("app to_pc job done", job["state"] == "done" and job["total"] == 3 and job["done"] == 3, job)
    check("app to_pc: папка DCIM", (dl / "DCIM" / "Camera" / "IMG_0001.jpg").read_bytes() == img_bytes)
    check("app to_pc: файл с пробелом", (dl / "root note.txt").read_bytes() == b"hello from phone")
    check("app to_pc: пустой файл", (dl / "Пустой файл.txt").is_file() and (dl / "Пустой файл.txt").stat().st_size == 0)
    check("app to_pc: .part не остались", not list(dl.rglob("*.part")))

    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": [items[1]], "dest": str(dl)})
    job = wait_job(obj["job"])
    check("app to_pc: дубликат -> (1)", job["state"] == "done" and (dl / "root note (1).txt").read_bytes() == b"hello from phone", job)

    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": items, "dest": str(TMP / "нет-папки")})
    check("app to_pc: нет папки назначения -> ошибка", obj.get("ok") is False, obj)

    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": [{"name": "X", "path": "@root", "is_dir": True}], "dest": str(dl)})
    check("app to_pc из @root -> ошибка", obj.get("ok") is False, obj)

    # --- локальные копирование/перемещение, свободное место, открытие
    st, obj = api("/api/local/list", {"path": "@drives"})
    drv = obj.get("entries", [])
    check("@drives: свободное место на диске", st == 200 and any(isinstance(e.get("total"), int) and e.get("total", 0) > 0 and isinstance(e.get("free"), int) for e in drv), drv)

    loc_src = TMP / "local_src"
    (loc_src / "Папка").mkdir(parents=True)
    (loc_src / "Папка" / "внутри.txt").write_bytes(b"inside")
    (loc_src / "файл.txt").write_bytes(b"local file")
    loc_dst = TMP / "local_dst"
    loc_dst.mkdir()
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(loc_src / "файл.txt"), str(loc_src / "Папка")], "dest": str(loc_dst)})
    check("local transfer copy старт", obj.get("ok") is True and obj.get("job"), obj)
    job = wait_job(obj["job"])
    check("local copy: файл и папка", job["state"] == "done" and job["total"] == 2 and job["done"] == 2
          and (loc_dst / "файл.txt").read_bytes() == b"local file"
          and (loc_dst / "Папка" / "внутри.txt").read_bytes() == b"inside", job)
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(loc_src / "файл.txt")], "dest": str(loc_dst)})
    job = wait_job(obj["job"])
    check("local copy: дубликат -> (1)", job["state"] == "done" and (loc_dst / "файл (1).txt").read_bytes() == b"local file", job)
    loc_dst2 = TMP / "local_dst2"
    loc_dst2.mkdir()
    st, obj = api("/api/local/transfer", {"op": "move", "items": [str(loc_dst / "файл (1).txt")], "dest": str(loc_dst2)})
    job = wait_job(obj["job"])
    check("local move: файл перемещён", job["state"] == "done" and (loc_dst2 / "файл (1).txt").is_file() and not (loc_dst / "файл (1).txt").exists(), job)
    st, obj = api("/api/local/transfer", {"op": "move", "items": [str(loc_dst2 / "файл (1).txt")], "dest": str(loc_dst2)})
    job = wait_job(obj["job"])
    check("local move: в ту же папку — без изменений", job["state"] == "done" and (loc_dst2 / "файл (1).txt").is_file(), job)
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(loc_src / "Папка")], "dest": str(loc_src / "Папка")})
    job = wait_job(obj["job"])
    check("local copy: папка внутрь себя -> ошибка", job["state"] == "error" and "внутрь себя" in job.get("error", ""), job)
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(loc_src / "файл.txt")], "dest": str(TMP / "нет-папки")})
    check("local transfer: нет папки назначения -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/local/open", {"path": str(TMP / "нет-файла.txt")})
    check("local open несуществующего -> ошибка", obj.get("ok") is False and "Не найдено" in obj.get("error", ""), obj)
    st, obj = api("/api/local/reveal", {"path": str(TMP / "нет-файла.txt")})
    check("local reveal несуществующего -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/local/reveal", {"path": "D:\\"})
    check("local reveal корня -> ошибка (проводник не запускается)", obj.get("ok") is False, obj)

    # --- вырезание между панелями (ПК -> телефон -> ПК) через приложение
    cut_src = TMP / "cut_me.txt"
    cut_src.write_bytes(b"cut to phone")
    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app", "items": [str(cut_src)], "dest": vol1_path, "cut": True})
    job = wait_job(obj["job"])
    check("cut ПК->телефон: скопировано и источник убран", job["state"] == "done" and (vol1 / "cut_me.txt").read_bytes() == b"cut to phone" and not cut_src.exists(), job)
    phone_cut = vol1 / "cut_back.txt"
    phone_cut.write_bytes(b"cut to pc")
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app",
                                    "items": [{"name": "cut_back.txt", "path": str(phone_cut), "is_dir": False, "size": 10}],
                                    "dest": str(dl), "cut": True})
    job = wait_job(obj["job"])
    check("cut телефон->ПК: скачано и источник на телефоне убран", job["state"] == "done" and (dl / "cut_back.txt").read_bytes() == b"cut to pc" and not phone_cut.exists(), job)

    # --- вставка внутри телефона через приложение (copy/move)
    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(vol1 / "root note.txt")], "dest": str(vol1 / "Download")})
    check("app paste copy: файл скопирован", obj.get("ok") is True and obj.get("processed") == 1
          and (vol1 / "Download" / "root note.txt").read_bytes() == b"hello from phone"
          and (vol1 / "root note.txt").exists(), obj)
    st, obj = api("/api/app/paste", {"op": "move", "items": [str(vol1 / "Download" / "root note.txt")], "dest": str(vol1 / "DCIM")})
    check("app paste move: файл перемещён", obj.get("ok") is True and obj.get("processed") == 1
          and (vol1 / "DCIM" / "root note.txt").read_bytes() == b"hello from phone"
          and not (vol1 / "Download" / "root note.txt").exists(), obj)
    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(vol1 / "DCIM" / "root note.txt")], "dest": str(vol1 / "DCIM")})
    check("app paste: в ту же папку — без изменений", obj.get("ok") is True and obj.get("processed") == 0, obj)
    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(vol1 / "DCIM" / "root note.txt")], "dest": "@root"})
    check("app paste в @root -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(vol1 / "DCIM")], "dest": str(vol1 / "DCIM")})
    check("app paste папки внутрь себя -> ошибка", obj.get("ok") is False, obj)

    # --- параллельная загрузка/скачивание и имена-дубликаты
    par_dir = TMP / "par_upload"
    par_dir.mkdir()
    par_files = []
    for i in range(6):
        fp = par_dir / f"par_{i}.bin"
        fp.write_bytes(os.urandom(50000 + i * 7919))
        par_files.append(fp)
    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app", "items": [str(par_dir)], "dest": vol1_path, "cut": False})
    job = wait_job(obj["job"])
    check("to_phone: параллельно 6 файлов", job["state"] == "done" and job["done"] == 6
          and job.get("bytes_done", 0) >= 300000
          and all((vol1 / "par_upload" / f"par_{i}.bin").read_bytes() == par_files[i].read_bytes() for i in range(6)),
          (job, job.get("error")))
    par_dl = TMP / "par_dl"
    par_dl.mkdir()
    items = [{"name": f"par_{i}.bin", "path": str(vol1 / "par_upload" / f"par_{i}.bin"), "is_dir": False,
              "size": par_files[i].stat().st_size} for i in range(6)]
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": items, "dest": str(par_dl), "cut": False})
    job = wait_job(obj["job"])
    check("to_pc: параллельно 6 файлов", job["state"] == "done" and job["done"] == 6
          and job.get("bytes_done", 0) >= 300000
          and all((par_dl / f"par_{i}.bin").read_bytes() == par_files[i].read_bytes() for i in range(6)),
          (job, job.get("error")))
    d1 = TMP / "dup1"
    d2 = TMP / "dup2"
    ddest = TMP / "dup_dest"
    d1.mkdir()
    d2.mkdir()
    ddest.mkdir()
    (d1 / "x.txt").write_text("one", encoding="utf-8")
    (d2 / "x.txt").write_text("two", encoding="utf-8")
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(d1 / "x.txt"), str(d2 / "x.txt")], "dest": str(ddest)})
    job = wait_job(obj["job"])
    check("local copy: одинаковые имена не перезаписывают друг друга", job["state"] == "done" and job["done"] == 2
          and (ddest / "x.txt").read_text(encoding="utf-8") == "one"
          and (ddest / "x (1).txt").read_text(encoding="utf-8") == "two",
          (job, sorted(p.name for p in ddest.iterdir())))

    # --- отключение
    # --- конфликты имён: спрашивать / заменить / копировать / пропустить
    cf_src = TMP / "cf_src"
    cf_dst = TMP / "cf_dst"
    cf_src.mkdir()
    cf_dst.mkdir()
    (cf_src / "doc.txt").write_text("new local", encoding="utf-8")
    (cf_src / "fresh.txt").write_text("fresh local", encoding="utf-8")
    (cf_dst / "doc.txt").write_text("old local", encoding="utf-8")

    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(cf_src / "doc.txt"), str(cf_src / "fresh.txt")],
                                           "dest": str(cf_dst), "on_conflict": "ask"})
    check("local конфликт: ask -> need_conflict без задания", obj.get("ok") is True and obj.get("need_conflict") is True
          and obj.get("conflicts") == ["doc.txt"] and not obj.get("job"), obj)
    check("local конфликт: ask ничего не изменил", (cf_dst / "doc.txt").read_text(encoding="utf-8") == "old local"
          and not (cf_dst / "fresh.txt").exists(), sorted(p.name for p in cf_dst.iterdir()))

    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(cf_src / "doc.txt"), str(cf_src / "fresh.txt")],
                                           "dest": str(cf_dst), "on_conflict": "skip"})
    job = wait_job(obj["job"]) if obj.get("job") else None
    check("local конфликт: skip -> пропущено и скопировано остальное", obj.get("ok") is True and obj.get("skipped") == 1
          and job and job["state"] == "done" and job["done"] == 1
          and (cf_dst / "doc.txt").read_text(encoding="utf-8") == "old local"
          and (cf_dst / "fresh.txt").read_text(encoding="utf-8") == "fresh local", (obj, job))

    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(cf_src / "doc.txt")],
                                           "dest": str(cf_dst), "on_conflict": "replace"})
    job = wait_job(obj["job"])
    check("local конфликт: replace -> файл перезаписан", job["state"] == "done" and job["done"] == 1
          and (cf_dst / "doc.txt").read_text(encoding="utf-8") == "new local"
          and sorted(p.name for p in cf_dst.iterdir()) == ["doc.txt", "fresh.txt"],
          (job, sorted(p.name for p in cf_dst.iterdir())))

    (cf_src / "doc.txt").write_text("newer local", encoding="utf-8")
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(cf_src / "doc.txt")],
                                           "dest": str(cf_dst), "on_conflict": "copy"})
    job = wait_job(obj["job"])
    check("local конфликт: copy -> новое имя (1)", job["state"] == "done"
          and (cf_dst / "doc.txt").read_text(encoding="utf-8") == "new local"
          and (cf_dst / "doc (1).txt").read_text(encoding="utf-8") == "newer local", job)

    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(cf_src / "doc.txt")],
                                           "dest": str(cf_dst), "on_conflict": "skip"})
    check("local конфликт: skip всех -> skipped без задания", obj.get("ok") is True and obj.get("skipped") == 1
          and not obj.get("job"), obj)

    (cf_dst / "folder_like").mkdir()
    (cf_dst / "folder_like" / "inner.txt").write_text("keep", encoding="utf-8")
    (cf_src / "folder_like").write_text("file vs folder", encoding="utf-8")
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(cf_src / "folder_like")],
                                           "dest": str(cf_dst), "on_conflict": "replace"})
    check("local конфликт: заменить папку файлом нельзя", obj.get("ok") is False
          and "папка" in obj.get("error", "").lower()
          and (cf_dst / "folder_like" / "inner.txt").exists(), obj)

    st, obj = api("/api/local/transfer", {"op": "move", "items": [str(cf_src / "fresh.txt")],
                                           "dest": str(cf_dst), "on_conflict": "ask"})
    check("local перемещение: ask при совпадении имён", obj.get("ok") is True and obj.get("need_conflict") is True
          and obj.get("conflicts") == ["fresh.txt"] and (cf_src / "fresh.txt").exists(), obj)

    # --- конфликты имён на телефоне (вставка внутри телефона)
    ph_src = vol1 / "cf_src"
    ph_dst = vol1 / "cf_dst"
    ph_src.mkdir()
    ph_dst.mkdir()
    (ph_src / "p.txt").write_text("new phone", encoding="utf-8")
    (ph_src / "p_new.txt").write_text("new phone 2", encoding="utf-8")
    (ph_dst / "p.txt").write_text("old phone", encoding="utf-8")

    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(ph_src / "p.txt"), str(ph_src / "p_new.txt")],
                                      "dest": str(ph_dst), "on_conflict": "ask"})
    check("app paste конфликт: ask -> need_conflict", obj.get("ok") is True and obj.get("need_conflict") is True
          and obj.get("conflicts") == ["p.txt"]
          and (ph_dst / "p.txt").read_text(encoding="utf-8") == "old phone"
          and not (ph_dst / "p_new.txt").exists(), obj)

    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(ph_src / "p.txt"), str(ph_src / "p_new.txt")],
                                      "dest": str(ph_dst), "on_conflict": "skip"})
    check("app paste конфликт: skip", obj.get("ok") is True and obj.get("processed") == 1 and obj.get("skipped") == 1
          and (ph_dst / "p.txt").read_text(encoding="utf-8") == "old phone"
          and (ph_dst / "p_new.txt").read_text(encoding="utf-8") == "new phone 2", obj)

    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(ph_src / "p.txt")],
                                      "dest": str(ph_dst), "on_conflict": "replace"})
    check("app paste конфликт: replace", obj.get("ok") is True and obj.get("processed") == 1
          and (ph_dst / "p.txt").read_text(encoding="utf-8") == "new phone"
          and not (ph_dst / "p (1).txt").exists(), obj)

    (ph_src / "p.txt").write_text("newer phone", encoding="utf-8")
    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(ph_src / "p.txt")],
                                      "dest": str(ph_dst), "on_conflict": "copy"})
    check("app paste конфликт: copy -> (1)", obj.get("ok") is True and obj.get("processed") == 1
          and (ph_dst / "p.txt").read_text(encoding="utf-8") == "new phone"
          and (ph_dst / "p (1).txt").read_text(encoding="utf-8") == "newer phone", obj)

    # --- конфликты имён ПК -> телефон
    up_src = TMP / "cf_up"
    up_src.mkdir()
    up_dst = vol1 / "cf_up_dst"
    up_dst.mkdir()
    (up_src / "u.txt").write_text("new upload", encoding="utf-8")
    (up_src / "u2.txt").write_text("fresh upload", encoding="utf-8")
    (up_dst / "u.txt").write_text("old phone upload", encoding="utf-8")

    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app",
                                     "items": [str(up_src / "u.txt"), str(up_src / "u2.txt")],
                                     "dest": str(up_dst), "cut": False, "on_conflict": "ask"})
    check("to_phone конфликт: ask -> need_conflict", obj.get("ok") is True and obj.get("need_conflict") is True
          and obj.get("conflicts") == ["u.txt"] and not obj.get("job")
          and (up_dst / "u.txt").read_text(encoding="utf-8") == "old phone upload", obj)

    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app",
                                     "items": [str(up_src / "u.txt"), str(up_src / "u2.txt")],
                                     "dest": str(up_dst), "cut": False, "on_conflict": "skip"})
    job = wait_job(obj["job"])
    check("to_phone конфликт: skip", job["state"] == "done" and job["done"] == 1 and obj.get("skipped") == 1
          and (up_dst / "u.txt").read_text(encoding="utf-8") == "old phone upload"
          and (up_dst / "u2.txt").read_text(encoding="utf-8") == "fresh upload", (obj, job))

    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app", "items": [str(up_src / "u.txt")],
                                     "dest": str(up_dst), "cut": False, "on_conflict": "replace"})
    job = wait_job(obj["job"])
    check("to_phone конфликт: replace", job["state"] == "done" and job["done"] == 1
          and (up_dst / "u.txt").read_text(encoding="utf-8") == "new upload"
          and not (up_dst / "u (1).txt").exists(), (job, job.get("error")))

    (up_src / "u.txt").write_text("newer upload", encoding="utf-8")
    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app", "items": [str(up_src / "u.txt")],
                                     "dest": str(up_dst), "cut": False, "on_conflict": "copy"})
    job = wait_job(obj["job"])
    check("to_phone конфликт: copy -> (1)", job["state"] == "done" and job["done"] == 1
          and (up_dst / "u.txt").read_text(encoding="utf-8") == "new upload"
          and (up_dst / "u (1).txt").read_text(encoding="utf-8") == "newer upload", job)

    # --- конфликты имён телефон -> ПК
    dl_cf = TMP / "cf_dl"
    dl_cf.mkdir()
    (vol1 / "cf_dl_src").mkdir()
    (vol1 / "cf_dl_src" / "d.txt").write_text("new download", encoding="utf-8")
    (vol1 / "cf_dl_src" / "d2.txt").write_text("fresh download", encoding="utf-8")
    (dl_cf / "d.txt").write_text("old pc", encoding="utf-8")
    items_cf = [{"name": "d.txt", "path": str(vol1 / "cf_dl_src" / "d.txt"), "is_dir": False, "size": 12},
                {"name": "d2.txt", "path": str(vol1 / "cf_dl_src" / "d2.txt"), "is_dir": False, "size": 14}]

    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": items_cf, "dest": str(dl_cf),
                                     "cut": False, "on_conflict": "ask"})
    check("to_pc конфликт: ask -> need_conflict", obj.get("ok") is True and obj.get("need_conflict") is True
          and obj.get("conflicts") == ["d.txt"] and not obj.get("job")
          and (dl_cf / "d.txt").read_text(encoding="utf-8") == "old pc", obj)

    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": items_cf, "dest": str(dl_cf),
                                     "cut": False, "on_conflict": "skip"})
    job = wait_job(obj["job"])
    check("to_pc конфликт: skip", job["state"] == "done" and job["done"] == 1 and obj.get("skipped") == 1
          and (dl_cf / "d.txt").read_text(encoding="utf-8") == "old pc"
          and (dl_cf / "d2.txt").read_text(encoding="utf-8") == "fresh download", (obj, job))

    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": items_cf, "dest": str(dl_cf),
                                     "cut": False, "on_conflict": "replace"})
    job = wait_job(obj["job"])
    check("to_pc конфликт: replace", job["state"] == "done" and job["done"] == 2
          and (dl_cf / "d.txt").read_text(encoding="utf-8") == "new download"
          and not (dl_cf / "d (1).txt").exists(), (job, job.get("error")))

    # --- конфликты имён при копировании/скачивании без on_conflict (по умолчанию copy)
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": [items_cf[0]], "dest": str(dl_cf), "cut": False})
    job = wait_job(obj["job"])
    check("to_pc: без on_conflict -> (1)", job["state"] == "done"
          and (dl_cf / "d (1).txt").read_text(encoding="utf-8") == "new download", job)

    # --- отключение
    st, obj = api("/api/app/disconnect", {})
    check("app disconnect", obj.get("ok") is True, obj)
    st, obj = api("/api/app/status", {})
    check("status после disconnect", obj.get("paired") is False, obj)
    st, obj = api("/api/phone/list", {"backend": "app", "path": "@root"})
    check("app list после disconnect -> ошибка", obj.get("ok") is False and "не подключён" in obj.get("error", "").lower(), obj)

    # --- сохранённые пары и быстрое подключение
    check("pairs: файл сохранённых пар создан", PAIRS_FILE.is_file(), PAIRS_FILE)
    saved_doc = json.loads(PAIRS_FILE.read_text(encoding="utf-8"))
    saved_pairs = saved_doc.get("pairs") or []
    check("pairs: в файле один телефон с токеном", len(saved_pairs) == 1 and saved_pairs[0].get("token") == PHONE_TOKEN
          and saved_pairs[0].get("url") == phone_url and saved_pairs[0].get("name") == "Realme 8", saved_pairs)

    st, obj = api("/api/app/status", {})
    pairs = obj.get("pairs") or []
    check("status после disconnect: пара сохранена, авто-реконнект выключен",
          obj.get("paired") is False and obj.get("auto") is False and len(pairs) == 1
          and pairs[0].get("name") == "Realme 8" and pairs[0].get("host") == "127.0.0.1"
          and pairs[0].get("url") == phone_url and isinstance(pairs[0].get("last"), (int, float))
          and pairs[0].get("current") is False and len(pairs[0].get("id", "")) == 12, obj)
    pair_id = pairs[0]["id"]
    check("в пары не попадает токен", PHONE_TOKEN not in json.dumps(obj), obj)

    st, obj = api("/api/app/pairs", {})
    check("/api/app/pairs: список сохранённых", obj.get("ok") is True and len(obj.get("pairs") or []) == 1
          and obj["pairs"][0].get("id") == pair_id, obj)

    st, obj = api("/api/app/connect", {"id": "000000000000"})
    check("connect с неизвестным id -> ошибка", obj.get("ok") is False and "не найдено" in obj.get("error", "").lower(), obj)

    st, obj = api("/api/app/connect", {"id": pair_id})
    check("connect по id: подключается к сохранённому телефону", obj.get("ok") is True and obj.get("paired") is True
          and obj.get("name") == "Realme 8" and any(p.get("current") for p in (obj.get("pairs") or [])), obj)
    st, obj = api("/api/phone/list", {"backend": "app", "path": "@root"})
    check("после connect по id список томов работает", obj.get("ok") is True and len(obj.get("entries") or []) == 2, obj)

    st, obj = api("/api/app/forget", {"id": "000000000000"})
    check("forget неизвестного id -> ошибка", obj.get("ok") is False, obj)

    st, obj = api("/api/app/forget", {"id": pair_id})
    check("forget текущей пары: убирает из списка и отключает", obj.get("ok") is True and obj.get("paired") is False
          and len(obj.get("pairs") or []) == 0, obj)
    check("forget: файл пар обновлён", (json.loads(PAIRS_FILE.read_text(encoding="utf-8")).get("pairs") or []) == [], PAIRS_FILE)

    # --- новая привязка, затем перезапуск explorer: авто-подключение без QR
    st, obj = api("/api/app/paircode", {})
    code2 = obj.get("code")
    st, _, data = req("POST", "127.0.0.1", PORT, "/api/pair", body=json.dumps(dict(reg, code=code2)).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "pair"})
    check("повторная привязка после forget", st == 200 and json.loads(data).get("ok") is True, data[:200])

    PORT2 = 18776
    expl_proc2 = subprocess.Popen(
        [sys.executable, str(APP / "explorer.py"), "--port", str(PORT2), "--no-open"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=BASE_ENV,
    )
    page2 = ""
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            st, _, data = req("GET", "127.0.0.1", PORT2, "/")
            if st == 200:
                page2 = data.decode("utf-8")
                break
        except OSError:
            time.sleep(0.2)
    m2 = re.search(r'var TOKEN = "([^"]+)";', page2)
    TOKEN2 = m2.group(1) if m2 else ""
    check("второй explorer запустился", bool(page2) and bool(TOKEN2), page2[:100])

    auto_obj = None
    statuses = []
    deadline = time.time() + 8
    while time.time() < deadline:
        st, obj = api("/api/app/status", {}, token=TOKEN2, port=PORT2)
        statuses.append({k: obj.get(k) for k in ("paired", "connecting", "auto")})
        if obj.get("paired"):
            auto_obj = obj
            break
        time.sleep(0.2)
    check("авто-подключение при старте: без QR подключился к сохранённому телефону",
          auto_obj is not None and auto_obj.get("name") == "Realme 8" and auto_obj.get("paired") is True, statuses)
    check("авто-подключение: в списке одна текущая пара",
          auto_obj is not None and len(auto_obj.get("pairs") or []) == 1 and auto_obj["pairs"][0].get("current") is True, auto_obj)

    # --- телефон сообщает новый адрес (hello)
    hello = {"token": PHONE_TOKEN, "url": "http://127.0.0.1:18961", "name": "Realme 8 Pro"}
    st, _, data = req("POST", "127.0.0.1", PORT2, "/api/app/hello", body=json.dumps(hello).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
    check("hello без X-Faylik -> 403", st == 403, st)
    st, _, data = req("POST", "127.0.0.1", PORT2, "/api/app/hello", body=json.dumps(hello).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "hello"})
    check("hello от привязанного телефона -> ok", st == 200 and json.loads(data).get("ok") is True, data[:200])
    st, obj = api("/api/app/status", {}, token=TOKEN2, port=PORT2)
    pr = (obj.get("pairs") or [{}])[0]
    check("hello обновил адрес и имя пары", obj.get("paired") is True and pr.get("url") == "http://127.0.0.1:18961"
          and pr.get("name") == "Realme 8 Pro" and pr.get("host") == "127.0.0.1", obj)

    st, _, data = req("POST", "127.0.0.1", PORT2, "/api/app/hello",
                      body=json.dumps(dict(hello, url=phone_url, name="Realme 8")).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "hello"})
    check("hello возвращает адрес обратно -> ok", st == 200 and json.loads(data).get("ok") is True, data[:200])
    st, obj = api("/api/phone/list", {"backend": "app", "path": "@root"}, token=TOKEN2, port=PORT2)
    check("после hello по актуальному адресу телефон отвечает", obj.get("ok") is True and len(obj.get("entries") or []) == 2, obj)

    st, _, data = req("POST", "127.0.0.1", PORT2, "/api/app/hello",
                      body=json.dumps({"token": "чужая-привязка", "url": phone_url, "name": "Чужой"}).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "hello"})
    check("hello с неизвестным токеном -> ошибка", st == 400 and json.loads(data).get("ok") is False, data[:200])

    # --- disconnect выключает авто-коннект, connect подключает снова
    st, obj = api("/api/app/disconnect", {}, token=TOKEN2, port=PORT2)
    check("disconnect на втором explorer", obj.get("ok") is True, obj)
    time.sleep(1.0)
    st, obj = api("/api/app/status", {}, token=TOKEN2, port=PORT2)
    check("после disconnect авто-коннект не срабатывает", obj.get("paired") is False and obj.get("auto") is False
          and obj.get("connecting") is False and len(obj.get("pairs") or []) == 1, obj)
    st, obj = api("/api/app/connect", {}, token=TOKEN2, port=PORT2)
    check("connect без id подключает последнюю сохранённую пару", obj.get("ok") is True and obj.get("paired") is True
          and obj.get("name") == "Realme 8", obj)

    # --- защита старых проверок
    st, obj = api("/api/local/list", {"path": "@home"}, token="wrong")
    check("неверный токен -> 403", st == 403, st)
    st, obj = api("/api/local/list", {"path": "@home"}, host="evil.example:18775")
    check("чужой Host -> 403", st == 403, st)

finally:
    for p in (expl_proc, expl_proc2, phone_proc):
        if p is None:
            continue
        p.terminate()
        try:
            out, _ = p.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
        print("\n--- вывод процесса ---")
        print(out.decode("utf-8", errors="replace")[:800])
    failed = [n for n, ok in results if not ok]
    print(f"\nИтого: {len(results) - len(failed)}/{len(results)} пройдено")
    if failed:
        print("ПРОВАЛЫ:", failed)
        sys.exit(1)
    shutil.rmtree(TMP, ignore_errors=True)
