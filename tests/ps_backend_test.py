import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import zipfile
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
JAVA_SRC = APP / "android" / "app" / "java" / "ru" / "faylik" / "app" / "PhoneServer.java"
PS_SCRIPT = APP / "explorer.ps1"
TMP = Path(tempfile.mkdtemp(prefix="faylik-ps-test-"))

PORT = 18782
PORT2 = 18783
PHONE_PORT = 18966
PHONE_TOKEN = "pstoken123"
results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)[:500]) if (extra and not cond) else ""))


def req(method, host, port, path, body=None, headers=None, timeout=60):
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


TOKEN = None
LAN_IP = None


def api(path, payload=None, token=None, host=None, port=None, timeout=60):
    headers = {"Content-Type": "application/json", "X-Token": TOKEN if token is None else token}
    if host:
        headers["Host"] = host
    body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode("utf-8")
    st, hdr, data = req("POST", "127.0.0.1", port or PORT, path, body=body, headers=headers, timeout=timeout)
    try:
        obj = json.loads(data)
    except Exception:
        obj = {"raw": data[:300]}
    return st, obj


def lan_ip():
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        if not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return None


# --- подготовка PhoneServer
classes = TMP / "classes"
classes.mkdir()
r = subprocess.run(["javac", "-encoding", "UTF-8", "--release", "8", "-d", str(classes), str(JAVA_SRC)],
                   capture_output=True, text=True)
check("PhoneServer.java компилируется", r.returncode == 0, r.stderr[:400])

vol1 = TMP / "phone_internal"
vol2 = TMP / "phone_sd"
(vol1 / "DCIM" / "Camera").mkdir(parents=True)
(vol1 / "Download").mkdir()
(vol1 / "DCIM" / "Camera" / "IMG_0001.jpg").write_bytes(os.urandom(4000))
(vol1 / "Заметки.txt").write_bytes("привет с телефона".encode("utf-8"))
vol2.mkdir()
(vol2 / "sd.txt").write_bytes(b"sd card")

LROOT = TMP / "local"
(LROOT / "sub").mkdir(parents=True)
(LROOT / "a.txt").write_text("local file", encoding="utf-8")
(LROOT / "Кириллица.txt").write_text("кириллица", encoding="utf-8")
(LROOT / "sub" / "b.txt").write_text("nested", encoding="utf-8")
DEST = TMP / "dest"
DEST.mkdir()

PAIRS_FILE = TMP / "pairs.json"
BASE_ENV = dict(os.environ)
BASE_ENV["FAYLIK_PAIRS_FILE"] = str(PAIRS_FILE)

phone_proc = subprocess.Popen(
    ["java", "-cp", str(classes), "ru.faylik.app.PhoneServer", str(PHONE_PORT), PHONE_TOKEN, "Realme 8",
     str(vol1), str(vol2)],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)


def start_ps(port, logname):
    logf = open(TMP / logname, "wb")
    proc = subprocess.Popen(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS_SCRIPT),
         "-Port", str(port), "-NoOpen"],
        stdout=logf, stderr=subprocess.STDOUT, env=BASE_ENV,
    )
    return proc, logf


def wait_page(port, timeout=40):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            st, _, data = req("GET", "127.0.0.1", port, "/", timeout=10)
            if st == 200 and b"faylik" in data:
                return data.decode("utf-8")
        except OSError:
            pass
        time.sleep(0.3)
    return ""


def show_log(name):
    try:
        text = (TMP / name).read_text(encoding="utf-8", errors="replace")
        print(f"\n--- {name} ---")
        print(text[-2500:])
    except Exception as e:
        print("log read error:", e)


expl_proc = None
expl_log = None
expl_proc2 = None
expl_log2 = None

try:
    expl_proc, expl_log = start_ps(PORT, "explorer1.log")
    page = wait_page(PORT)
    check("explorer.ps1 запустился и отдал страницу", bool(page) and 'var TOKEN = "' in page, page[:200])
    if not page:
        show_log("explorer1.log")
        raise SystemExit(1)
    m = re.search(r'var TOKEN = "([^"]+)";', page)
    TOKEN = m.group(1) if m else ""
    check("в странице есть токен", len(TOKEN) >= 16, len(TOKEN))
    LAN_IP = lan_ip()
    print("LAN_IP:", LAN_IP)

    # --- статика и защита
    st, hdr, body = req("GET", "127.0.0.1", PORT, "/static/qrcode.js")
    check("qrcode.js отдаётся", st == 200 and len(body) > 50000, (st, len(body)))
    apk_path = APP / "faylik.apk"
    if apk_path.is_file():
        apk_bytes = apk_path.read_bytes()
        st, hdr, body = req("GET", "127.0.0.1", PORT, "/app.apk")
        check("APK отдаётся", st == 200 and body == apk_bytes, (st, len(body)))
    else:
        print("SKIP APK отдаётся: нет faylik.apk рядом с explorer.ps1 (соберите APK или скачайте из Releases)")
    st, _, _ = req("GET", "127.0.0.1", PORT, "/favicon.ico")
    check("favicon -> 204", st == 204, st)
    st, _, _ = req("GET", "127.0.0.1", PORT, "/", headers={"Host": "evil.example:18782"})
    check("чужой Host на GET / -> 403", st == 403, st)
    st, obj = api("/api/local/list", {"path": "@home"}, token="wrong")
    check("неверный токен -> 403", st == 403, st)
    st, obj = api("/api/local/list", {"path": "@home"}, token=None)
    headers = {"Content-Type": "application/json"}
    body = json.dumps({"path": "@home"}).encode("utf-8")
    st, _, _ = req("POST", "127.0.0.1", PORT, "/api/local/list", body=body, headers=headers)
    check("API без токена -> 403", st == 403, st)

    # --- локальные файлы
    st, obj = api("/api/local/list", {"path": "@home"})
    names = [e["name"] for e in obj.get("entries", [])]
    check("local list @home: ярлыки", obj.get("ok") is True and "Этот компьютер" in names and "Домашняя папка" in names
          and obj.get("writable") is False and obj.get("parent") is None, obj)
    st, obj = api("/api/local/list", {"path": "@drives"})
    check("local list @drives: диски", obj.get("ok") is True and len(obj.get("entries", [])) >= 1
          and obj["entries"][0]["path"].endswith(":\\") and "total" in obj["entries"][0], obj)
    st, obj = api("/api/local/list", {"path": str(LROOT)})
    enames = [e["name"] for e in obj.get("entries", [])]
    check("local list папки: сортировка и поля", obj.get("ok") is True and enames[0] == "sub"
          and set(enames) == {"sub", "a.txt", "Кириллица.txt"} and obj.get("writable") is True
          and obj.get("parent") == str(TMP.resolve()), obj)
    check("local list: размер и mtime файла", any(e["name"] == "a.txt" and e["size"] == 10 and e["mtime"] > 0
          and e["is_dir"] is False for e in obj.get("entries", [])), obj)
    check("local list: крошки", [c["name"] for c in obj.get("crumbs", [])][:2] == ["Главная", "Этот компьютер"]
          and obj["crumbs"][-1]["name"] == "local", obj.get("crumbs"))
    st, obj = api("/api/local/list", {"path": str(TMP / "nope-404")})
    check("local list несуществующей папки -> ошибка", obj.get("ok") is False, obj)

    st, obj = api("/api/local/mkdir", {"path": str(LROOT), "name": "Новая папка"})
    check("local mkdir", obj.get("ok") is True and (LROOT / "Новая папка").is_dir() and obj.get("path") == str(LROOT / "Новая папка"), obj)
    st, obj = api("/api/local/mkdir", {"path": str(LROOT), "name": "Новая папка"})
    check("local mkdir дубликат -> ошибка", obj.get("ok") is False and "Уже существует" in obj.get("error", ""), obj)
    st, obj = api("/api/local/mkdir", {"path": str(LROOT), "name": "плохое/имя"})
    check("local mkdir недопустимое имя -> ошибка", obj.get("ok") is False, obj)

    st, obj = api("/api/local/rename", {"path": str(LROOT / "Кириллица.txt"), "new_name": "Переименован.txt"})
    check("local rename", obj.get("ok") is True and (LROOT / "Переименован.txt").exists() and not (LROOT / "Кириллица.txt").exists(), obj)
    st, obj = api("/api/local/rename", {"path": str(LROOT / "Переименован.txt"), "new_name": "a.txt"})
    check("local rename в существующее -> ошибка", obj.get("ok") is False and "Уже существует" in obj.get("error", ""), obj)

    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(LROOT / "a.txt"), str(LROOT / "sub")], "dest": str(DEST)})
    job_id = obj.get("job")
    st, job_obj = api("/api/job", {"id": job_id}) if job_id else (200, {})
    job = job_obj.get("job") or {}
    check("local copy: задание выполнено", obj.get("ok") is True and job.get("state") == "done" and job.get("done") == 2
          and (DEST / "a.txt").read_text(encoding="utf-8") == "local file"
          and (DEST / "sub" / "b.txt").read_text(encoding="utf-8") == "nested", (obj, job))
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(LROOT / "a.txt")], "dest": str(DEST)})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("local copy дубликат -> (1)", job.get("state") == "done" and (DEST / "a (1).txt").exists(), job)

    cf_src = TMP / "ps_cf_src"
    cf_dst = TMP / "ps_cf_dst"
    cf_src.mkdir()
    cf_dst.mkdir()
    (cf_src / "doc.txt").write_text("new local", encoding="utf-8")
    (cf_src / "fresh.txt").write_text("fresh local", encoding="utf-8")
    (cf_dst / "doc.txt").write_text("old local", encoding="utf-8")
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(cf_src / "doc.txt"), str(cf_src / "fresh.txt")],
                                           "dest": str(cf_dst), "on_conflict": "ask"})
    check("PS local конфликт: ask -> need_conflict", obj.get("ok") is True and obj.get("need_conflict") is True
          and obj.get("conflicts") == ["doc.txt"] and not obj.get("job")
          and (cf_dst / "doc.txt").read_text(encoding="utf-8") == "old local"
          and not (cf_dst / "fresh.txt").exists(), obj)
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(cf_src / "doc.txt"), str(cf_src / "fresh.txt")],
                                           "dest": str(cf_dst), "on_conflict": "skip"})
    job_id = obj.get("job")
    st, job_obj = api("/api/job", {"id": job_id}) if job_id else (200, {})
    job = job_obj.get("job") or {}
    check("PS local конфликт: skip", obj.get("ok") is True and obj.get("skipped") == 1
          and job.get("state") == "done" and job.get("done") == 1
          and (cf_dst / "doc.txt").read_text(encoding="utf-8") == "old local"
          and (cf_dst / "fresh.txt").read_text(encoding="utf-8") == "fresh local", (obj, job))
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(cf_src / "doc.txt")],
                                           "dest": str(cf_dst), "on_conflict": "replace"})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("PS local конфликт: replace", job.get("state") == "done"
          and (cf_dst / "doc.txt").read_text(encoding="utf-8") == "new local"
          and sorted(p.name for p in cf_dst.iterdir()) == ["doc.txt", "fresh.txt"],
          (obj, job, sorted(p.name for p in cf_dst.iterdir())))
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(cf_src / "doc.txt")],
                                           "dest": str(cf_dst), "on_conflict": "skip"})
    check("PS local конфликт: skip всех -> без задания", obj.get("ok") is True and obj.get("skipped") == 1
          and not obj.get("job"), obj)
    st, obj = api("/api/local/transfer", {"op": "move", "items": [str(DEST / "a (1).txt")], "dest": str(DEST)})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    check("local move в ту же папку: пропуск", (job_obj.get("job") or {}).get("done") == 1 and (DEST / "a (1).txt").exists(), job_obj)
    st, obj = api("/api/local/transfer", {"op": "move", "items": [str(DEST / "a (1).txt")], "dest": str(LROOT)})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("local move: файл перемещён", job.get("state") == "done" and (LROOT / "a (1).txt").exists() and not (DEST / "a (1).txt").exists(), job)
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(LROOT / "sub")], "dest": str(LROOT / "sub")})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("local copy папки внутрь себя -> ошибка задания", job.get("state") == "error" and "внутрь себя" in job.get("error", ""), job)
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(LROOT / "a.txt")], "dest": "@home"})
    check("local transfer в @home -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/local/transfer", {"op": "copy", "items": [str(LROOT / "нет.txt")], "dest": str(DEST)})
    check("local transfer несуществующего -> ошибка", obj.get("ok") is False, obj)

    st, obj = api("/api/local/delete", {"paths": [str(LROOT / "a (1).txt"), str(LROOT / "Новая папка")]})
    check("local delete в корзину", obj.get("ok") is True and obj.get("deleted") == 2
          and not (LROOT / "a (1).txt").exists() and not (LROOT / "Новая папка").exists(), obj)
    st, obj = api("/api/local/delete", {"paths": ["C:\\"]})
    check("local delete корня диска -> ошибка", obj.get("ok") is False and "корень" in obj.get("error", "").lower(), obj)
    st, obj = api("/api/local/reveal", {"path": "C:\\"})
    check("local reveal корня -> ошибка", obj.get("ok") is False, obj)

    st, obj = api("/api/session", {"backend": "ftp", "host": "x"})
    check("FTP в PS-версии -> ошибка", obj.get("ok") is False and "FTP" in obj.get("error", ""), obj)
    st, obj = api("/api/mtp/devices", {})
    check("MTP в PS-версии -> ошибка", obj.get("ok") is False and "MTP" in obj.get("error", ""), obj)

    # --- привязка приложения
    st, obj = api("/api/app/status", {})
    check("status до привязки", obj.get("ok") is True and obj.get("paired") is False and obj.get("pairs") == []
          and obj.get("auto") is True, obj)
    st, obj = api("/api/app/paircode", {})
    check("paircode: код и URL", obj.get("ok") is True and len(obj.get("code", "")) == 6
          and len(obj.get("urls", [])) >= 1 and obj.get("paired") is False, obj)
    code = obj.get("code")
    pair_url = (obj.get("urls") or [""])[0]
    check("paircode: URL ведёт на /pair/<code>", pair_url.endswith("/pair/" + code), pair_url)
    st, _, body = req("GET", "127.0.0.1", PORT, "/pair/" + code)
    text = body.decode("utf-8")
    check("страница /pair/<code>: ссылка на APK", st == 200 and "/app.apk" in text and "Скачать faylik" in text, st)
    st, _, body = req("GET", "127.0.0.1", PORT, "/pair/wrongcode")
    check("страница /pair/неверный: код устарел", st == 200 and "истёк" in body.decode("utf-8"), st)

    if LAN_IP:
        st, _, body = req("GET", LAN_IP, PORT, "/pair/" + code, headers={"Host": f"{LAN_IP}:{PORT}"})
        check("страница привязки доступна по LAN IP", st == 200 and "/app.apk" in body.decode("utf-8"), st)
        st, _, _ = req("GET", LAN_IP, PORT, "/", headers={"Host": f"{LAN_IP}:{PORT}"})
        check("PC-страница недоступна по LAN IP", st == 404, st)

    phone_url = f"http://127.0.0.1:{PHONE_PORT}"
    reg = {"code": code, "url": phone_url, "token": PHONE_TOKEN, "name": "Realme 8"}
    st, _, data = req("POST", "127.0.0.1", PORT, "/api/pair", body=json.dumps(reg).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
    check("POST /api/pair без X-Faylik -> 403", st == 403, st)
    st, _, data = req("POST", "127.0.0.1", PORT, "/api/pair", body=json.dumps(dict(reg, code="zzzzzz")).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "pair"})
    check("POST /api/pair с неверным кодом -> 400", st == 400 and json.loads(data).get("ok") is False, data[:200])
    st, _, data = req("POST", "127.0.0.1", PORT, "/api/pair", body=json.dumps(reg).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "pair"})
    check("POST /api/pair -> ok", st == 200 and json.loads(data).get("ok") is True, data[:200])
    st, obj = api("/api/app/status", {})
    check("status после привязки", obj.get("paired") is True and obj.get("name") == "Realme 8" and obj.get("host") == "127.0.0.1", obj)
    check("пара сохранена в файл", PAIRS_FILE.is_file()
          and (json.loads(PAIRS_FILE.read_text(encoding="utf-8")).get("pairs") or [{}])[0].get("token") == PHONE_TOKEN, PAIRS_FILE)

    # --- телефон через приложение
    st, obj = api("/api/phone/list", {"backend": "app", "path": "@root"})
    roots = obj.get("entries", [])
    check("app list @root: два тома", obj.get("ok") is True and len(roots) == 2
          and roots[0]["name"] == "Внутренняя память" and roots[1]["name"] == "Карта памяти (phone_sd)", obj)
    check("PS app list @root: свободное место проброшено",
          all(isinstance(r.get("total"), int) and r.get("total", 0) > 0
              and isinstance(r.get("free"), int) and 0 <= r.get("free", -1) <= r.get("total", 0) for r in roots), roots)
    vol1s = str(vol1.resolve())
    st, obj = api("/api/phone/list", {"backend": "app", "path": vol1s})
    names = [e["name"] for e in obj.get("entries", [])]
    check("app list: содержимое папки", obj.get("ok") is True and {"DCIM", "Download", "Заметки.txt"} <= set(names), names)
    check("PS app list папки: total/free тома",
          isinstance(obj.get("total"), int) and obj.get("total", 0) > 0 and isinstance(obj.get("free"), int), obj)
    exp_size = sum(p.stat().st_size for p in vol1.rglob("*") if p.is_file())
    exp_files = sum(1 for p in vol1.rglob("*") if p.is_file())
    st, obj = api("/api/phone/size", {"backend": "app", "path": vol1s})
    check("PS app size: размер, файлы, папки", obj.get("ok") is True and obj.get("size") == exp_size
          and obj.get("files") == exp_files and obj.get("dirs", 0) >= 2, obj)
    st, obj = api("/api/phone/size", {"backend": "app", "path": "@root"})
    check("PS app size в @root -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/phone/size", {"backend": "ftp", "path": "/"})
    check("PS app size ftp -> ошибка", obj.get("ok") is False and "FTP" in obj.get("error", ""), obj)
    st, obj = api("/api/phone/list", {"backend": "ftp", "path": "/"})
    check("phone list ftp -> ошибка", obj.get("ok") is False and "FTP" in obj.get("error", ""), obj)

    st, obj = api("/api/phone/mkdir", {"backend": "app", "path": vol1s, "name": "Папка PS"})
    check("app mkdir", obj.get("ok") is True and (vol1 / "Папка PS").is_dir(), obj)
    st, obj = api("/api/phone/mkdir", {"backend": "app", "path": vol1s, "name": "Папка PS"})
    check("app mkdir дубликат -> ошибка", obj.get("ok") is False and "Уже существует" in obj.get("error", ""), obj)
    st, obj = api("/api/phone/rename", {"backend": "app", "path": str(vol1 / "Папка PS"), "new_name": "Папка PS2"})
    check("app rename", obj.get("ok") is True and (vol1 / "Папка PS2").is_dir(), obj)
    st, obj = api("/api/phone/delete", {"backend": "app", "path": vol1s, "names": ["Папка PS2"]})
    check("app delete", obj.get("ok") is True and not (vol1 / "Папка PS2").exists(), obj)

    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(vol1 / "Заметки.txt")], "dest": str(vol1 / "Download")})
    check("app paste copy", obj.get("ok") is True and obj.get("processed") == 1
          and (vol1 / "Download" / "Заметки.txt").read_bytes() == (vol1 / "Заметки.txt").read_bytes(), obj)
    st, obj = api("/api/app/paste", {"op": "move", "items": [str(vol1 / "Download" / "Заметки.txt")], "dest": str(vol1 / "DCIM")})
    check("app paste move", obj.get("ok") is True and (vol1 / "DCIM" / "Заметки.txt").exists()
          and not (vol1 / "Download" / "Заметки.txt").exists(), obj)
    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(vol1 / "DCIM" / "Заметки.txt")], "dest": "@root"})
    check("app paste в @root -> ошибка", obj.get("ok") is False, obj)

    ph_src = vol1 / "cf_src"
    ph_dst = vol1 / "cf_dst"
    ph_src.mkdir()
    ph_dst.mkdir()
    (ph_src / "p.txt").write_text("new phone", encoding="utf-8")
    (ph_src / "p_new.txt").write_text("new phone 2", encoding="utf-8")
    (ph_dst / "p.txt").write_text("old phone", encoding="utf-8")
    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(ph_src / "p.txt"), str(ph_src / "p_new.txt")],
                                      "dest": str(ph_dst), "on_conflict": "ask"})
    check("PS app paste конфликт: ask", obj.get("ok") is True and obj.get("need_conflict") is True
          and obj.get("conflicts") == ["p.txt"]
          and (ph_dst / "p.txt").read_text(encoding="utf-8") == "old phone"
          and not (ph_dst / "p_new.txt").exists(), obj)
    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(ph_src / "p.txt"), str(ph_src / "p_new.txt")],
                                      "dest": str(ph_dst), "on_conflict": "skip"})
    check("PS app paste конфликт: skip", obj.get("ok") is True and obj.get("processed") == 1 and obj.get("skipped") == 1
          and (ph_dst / "p.txt").read_text(encoding="utf-8") == "old phone"
          and (ph_dst / "p_new.txt").read_text(encoding="utf-8") == "new phone 2", obj)
    st, obj = api("/api/app/paste", {"op": "copy", "items": [str(ph_src / "p.txt")],
                                      "dest": str(ph_dst), "on_conflict": "replace"})
    check("PS app paste конфликт: replace", obj.get("ok") is True and obj.get("processed") == 1
          and (ph_dst / "p.txt").read_text(encoding="utf-8") == "new phone"
          and not (ph_dst / "p (1).txt").exists(), obj)

    # --- загрузка на телефон (to_phone) и скачивание (to_pc)
    up_file = TMP / "up_файл.txt"
    up_file.write_text("upload body", encoding="utf-8")
    up_dir = TMP / "up_dir"
    (up_dir / "vnutri").mkdir(parents=True)
    (up_dir / "root.bin").write_bytes(os.urandom(3000))
    (up_dir / "vnutri" / "deep.txt").write_text("deep", encoding="utf-8")

    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app", "items": [str(up_file), str(up_dir)], "dest": vol1s, "cut": False})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("to_phone: задание выполнено", obj.get("ok") is True and job.get("state") == "done" and job.get("done") == 3, (obj, job, job.get("error")))
    check("to_phone: файлы на телефоне", (vol1 / "up_файл.txt").read_text(encoding="utf-8") == "upload body"
          and (vol1 / "up_dir" / "vnutri" / "deep.txt").read_text(encoding="utf-8") == "deep"
          and up_file.exists(), sorted(p.name for p in vol1.glob("*")))

    cut_src = TMP / "cut_source.txt"
    cut_src.write_text("cut me", encoding="utf-8")
    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app", "items": [str(cut_src)], "dest": vol1s, "cut": True})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("to_phone cut: источник убран", job.get("state") == "done" and (vol1 / "cut_source.txt").read_text(encoding="utf-8") == "cut me"
          and not cut_src.exists(), (job, job.get("error")))

    dl_dest = TMP / "dl_dest"
    dl_dest.mkdir()
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app",
                                    "items": [{"name": "Заметки.txt", "path": str(vol1 / "Заметки.txt"), "is_dir": False, "size": 18},
                                              {"name": "DCIM", "path": str(vol1 / "DCIM"), "is_dir": True, "size": 0}],
                                    "dest": str(dl_dest), "cut": False})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("to_pc: задание выполнено", obj.get("ok") is True and job.get("state") == "done" and job.get("done") == 3, (obj, job, job.get("error")))
    check("to_pc: файлы на компьютере", (dl_dest / "Заметки.txt").read_bytes() == (vol1 / "Заметки.txt").read_bytes()
          and (dl_dest / "DCIM" / "Camera" / "IMG_0001.jpg").exists()
          and (dl_dest / "DCIM" / "Заметки.txt").exists(), sorted(str(p.relative_to(dl_dest)) for p in dl_dest.rglob("*")))

    dl_dest2 = TMP / "dl_dest2"
    dl_dest2.mkdir()
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app",
                                    "items": [{"name": "up_файл.txt", "path": str(vol1 / "up_файл.txt"), "is_dir": False, "size": 11}],
                                    "dest": str(dl_dest2), "cut": True})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("to_pc cut: скачано и убрано с телефона", job.get("state") == "done"
          and (dl_dest2 / "up_файл.txt").read_text(encoding="utf-8") == "upload body"
          and not (vol1 / "up_файл.txt").exists(), (job, job.get("error")))
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "ftp", "items": [], "dest": str(dl_dest2)})
    check("transfer ftp -> ошибка", obj.get("ok") is False, obj)

    # --- конфликты имён: ПК -> телефон и телефон -> ПК
    up_cf_src = TMP / "ps_cf_up"
    up_cf_src.mkdir()
    up_cf_dst = vol1 / "cf_up_dst"
    up_cf_dst.mkdir()
    (up_cf_src / "u.txt").write_text("new upload", encoding="utf-8")
    (up_cf_src / "u2.txt").write_text("fresh upload", encoding="utf-8")
    (up_cf_dst / "u.txt").write_text("old phone upload", encoding="utf-8")
    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app",
                                     "items": [str(up_cf_src / "u.txt"), str(up_cf_src / "u2.txt")],
                                     "dest": str(up_cf_dst), "cut": False, "on_conflict": "ask"})
    check("PS to_phone конфликт: ask", obj.get("ok") is True and obj.get("need_conflict") is True
          and obj.get("conflicts") == ["u.txt"] and not obj.get("job")
          and (up_cf_dst / "u.txt").read_text(encoding="utf-8") == "old phone upload", obj)
    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app",
                                     "items": [str(up_cf_src / "u.txt"), str(up_cf_src / "u2.txt")],
                                     "dest": str(up_cf_dst), "cut": False, "on_conflict": "skip"})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("PS to_phone конфликт: skip", obj.get("ok") is True and obj.get("skipped") == 1
          and job.get("state") == "done" and job.get("done") == 1
          and (up_cf_dst / "u.txt").read_text(encoding="utf-8") == "old phone upload"
          and (up_cf_dst / "u2.txt").read_text(encoding="utf-8") == "fresh upload", (obj, job, job.get("error")))
    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "app", "items": [str(up_cf_src / "u.txt")],
                                     "dest": str(up_cf_dst), "cut": False, "on_conflict": "replace"})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("PS to_phone конфликт: replace", job.get("state") == "done" and job.get("done") == 1
          and (up_cf_dst / "u.txt").read_text(encoding="utf-8") == "new upload"
          and not (up_cf_dst / "u (1).txt").exists(), (obj, job, job.get("error")))

    dl_cf = TMP / "ps_cf_dl"
    dl_cf.mkdir()
    (vol1 / "cf_dl_src").mkdir()
    (vol1 / "cf_dl_src" / "d.txt").write_text("new download", encoding="utf-8")
    (vol1 / "cf_dl_src" / "d2.txt").write_text("fresh download", encoding="utf-8")
    (dl_cf / "d.txt").write_text("old pc", encoding="utf-8")
    items_cf = [{"name": "d.txt", "path": str(vol1 / "cf_dl_src" / "d.txt"), "is_dir": False, "size": 12},
                {"name": "d2.txt", "path": str(vol1 / "cf_dl_src" / "d2.txt"), "is_dir": False, "size": 14}]
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": items_cf, "dest": str(dl_cf),
                                     "cut": False, "on_conflict": "ask"})
    check("PS to_pc конфликт: ask", obj.get("ok") is True and obj.get("need_conflict") is True
          and obj.get("conflicts") == ["d.txt"] and not obj.get("job")
          and (dl_cf / "d.txt").read_text(encoding="utf-8") == "old pc", obj)
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": items_cf, "dest": str(dl_cf),
                                     "cut": False, "on_conflict": "skip"})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("PS to_pc конфликт: skip", obj.get("ok") is True and obj.get("skipped") == 1
          and job.get("state") == "done" and job.get("done") == 1
          and (dl_cf / "d.txt").read_text(encoding="utf-8") == "old pc"
          and (dl_cf / "d2.txt").read_text(encoding="utf-8") == "fresh download", (obj, job, job.get("error")))
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "app", "items": items_cf, "dest": str(dl_cf),
                                     "cut": False, "on_conflict": "replace"})
    st, job_obj = api("/api/job", {"id": obj.get("job")})
    job = job_obj.get("job") or {}
    check("PS to_pc конфликт: replace", job.get("state") == "done" and job.get("done") == 2
          and (dl_cf / "d.txt").read_text(encoding="utf-8") == "new download"
          and not (dl_cf / "d (1).txt").exists(), (obj, job, job.get("error")))

    # --- пары: disconnect, connect, forget
    st, obj = api("/api/app/disconnect", {})
    check("disconnect", obj.get("ok") is True, obj)
    st, obj = api("/api/app/status", {})
    pairs = obj.get("pairs") or []
    check("после disconnect: пара сохранена, auto выключен", obj.get("paired") is False and obj.get("auto") is False
          and len(pairs) == 1 and pairs[0].get("name") == "Realme 8" and pairs[0].get("host") == "127.0.0.1"
          and pairs[0].get("url") == phone_url and len(pairs[0].get("id", "")) == 12 and PHONE_TOKEN not in json.dumps(obj), obj)
    pair_id = pairs[0]["id"]
    st, obj = api("/api/app/pairs", {})
    check("/api/app/pairs", obj.get("ok") is True and len(obj.get("pairs") or []) == 1, obj)
    st, obj = api("/api/app/connect", {"id": "000000000000"})
    check("connect с неизвестным id -> ошибка", obj.get("ok") is False and "не найдено" in obj.get("error", "").lower(), obj)
    st, obj = api("/api/app/connect", {"id": pair_id})
    check("connect по id", obj.get("ok") is True and obj.get("paired") is True and obj.get("name") == "Realme 8", obj)
    st, obj = api("/api/phone/list", {"backend": "app", "path": "@root"})
    check("после connect список томов работает", obj.get("ok") is True and len(obj.get("entries") or []) == 2, obj)
    st, obj = api("/api/app/forget", {"id": pair_id})
    check("forget текущей пары", obj.get("ok") is True and obj.get("paired") is False and len(obj.get("pairs") or []) == 0, obj)
    check("forget: файл пар обновлён", (json.loads(PAIRS_FILE.read_text(encoding="utf-8")).get("pairs") or []) == [], PAIRS_FILE)

    # --- повторная привязка и автоподключение при старте второго экземпляра
    st, obj = api("/api/app/paircode", {})
    code2 = obj.get("code")
    st, _, data = req("POST", "127.0.0.1", PORT, "/api/pair", body=json.dumps(dict(reg, code=code2)).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "pair"})
    check("повторная привязка", st == 200 and json.loads(data).get("ok") is True, data[:200])

    expl_proc2, expl_log2 = start_ps(PORT2, "explorer2.log")
    page2 = wait_page(PORT2)
    check("второй explorer.ps1 запустился", bool(page2), page2[:100])
    m2 = re.search(r'var TOKEN = "([^"]+)";', page2)
    TOKEN2 = m2.group(1) if m2 else ""
    st, obj = api("/api/app/status", {}, token=TOKEN2, port=PORT2)
    check("авто-подключение при старте: без QR", obj.get("paired") is True and obj.get("name") == "Realme 8"
          and len(obj.get("pairs") or []) == 1 and obj["pairs"][0].get("current") is True, obj)

    # --- hello
    hello = {"token": PHONE_TOKEN, "url": "http://127.0.0.1:18967", "name": "Realme 8 Pro"}
    st, _, data = req("POST", "127.0.0.1", PORT2, "/api/app/hello", body=json.dumps(hello).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
    check("hello без X-Faylik -> 403", st == 403, st)
    st, _, data = req("POST", "127.0.0.1", PORT2, "/api/app/hello", body=json.dumps(hello).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "hello"})
    check("hello от привязанного телефона -> ok", st == 200 and json.loads(data).get("ok") is True, data[:200])
    st, obj = api("/api/app/status", {}, token=TOKEN2, port=PORT2)
    pr = (obj.get("pairs") or [{}])[0]
    check("hello обновил адрес и имя", obj.get("paired") is True and pr.get("url") == "http://127.0.0.1:18967"
          and pr.get("name") == "Realme 8 Pro", obj)
    st, _, data = req("POST", "127.0.0.1", PORT2, "/api/app/hello",
                      body=json.dumps(dict(hello, url=phone_url, name="Realme 8")).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "hello"})
    check("hello возвращает адрес обратно", st == 200 and json.loads(data).get("ok") is True, data[:200])
    st, obj = api("/api/phone/list", {"backend": "app", "path": "@root"}, token=TOKEN2, port=PORT2)
    check("после hello телефон отвечает", obj.get("ok") is True and len(obj.get("entries") or []) == 2, obj)
    st, _, data = req("POST", "127.0.0.1", PORT2, "/api/app/hello",
                      body=json.dumps({"token": "чужой", "url": phone_url, "name": "Чужой"}).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Faylik": "hello"})
    check("hello с неизвестным токеном -> 400", st == 400 and json.loads(data).get("ok") is False, data[:200])

    st, obj = api("/api/app/disconnect", {}, token=TOKEN2, port=PORT2)
    time.sleep(0.4)
    st, obj = api("/api/app/status", {}, token=TOKEN2, port=PORT2)
    check("disconnect: авто-коннект не срабатывает", obj.get("paired") is False and obj.get("auto") is False
          and len(obj.get("pairs") or []) == 1, obj)
    st, obj = api("/api/app/connect", {}, token=TOKEN2, port=PORT2)
    check("connect без id подключает последнюю пару", obj.get("ok") is True and obj.get("paired") is True, obj)

    # --- общий доступ к компьютеру (веб‑режим /w)
    def share_req(method, path, params=None, body=None, token=None, port=None):
        items = list(params or [])
        if token is not None:
            items.append(("token", token))
        q = urllib.parse.urlencode(items)
        conn = http.client.HTTPConnection("127.0.0.1", port or PORT, timeout=30)
        hdrs = {}
        if body is not None:
            hdrs["Content-Length"] = str(len(body))
        conn.request(method, path + ("?" + q if q else ""), body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        hd = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, hd, data

    def share_json(method, path, params=None, body=None, token=None, port=None):
        st_, hd_, data_ = share_req(method, path, params, body, token, port)
        try:
            return st_, json.loads(data_.decode("utf-8"))
        except Exception:
            return st_, {"raw": data_[:200]}

    st, obj = api("/api/share/status", {})
    check("PS share status до включения", obj.get("ok") is True and obj.get("enabled") is False and obj.get("code") == "", obj)
    st, _, _ = req("GET", "127.0.0.1", PORT, "/w")
    check("PS share /w выключен -> 404", st == 404, st)
    st, obj = api("/api/share/start", {})
    share_code = str(obj.get("code") or "")
    check("PS share start: код и адреса", obj.get("ok") is True and obj.get("enabled") is True
          and bool(re.fullmatch(r"\d{6}", share_code)) and isinstance(obj.get("urls"), list), obj)
    st, _, data = share_req("POST", "/api/web/auth", [("code", "000000")])
    check("PS share auth неверный код -> 403", st == 403, st)
    st, _, data = share_req("POST", "/api/web/auth", [("code", share_code)])
    aobj = json.loads(data.decode("utf-8"))
    SHARE_TOKEN = str(aobj.get("token") or "")
    check("PS share auth верный код -> токен", st == 200 and aobj.get("ok") is True and bool(SHARE_TOKEN) and bool(aobj.get("name")), aobj)
    st, hd, data = share_req("GET", "/w")
    check("PS share /w отдаёт HTML‑эксплорер", st == 200 and b'id="sel-bar"' in data and b"faylik" in data, st)
    st, obj = share_json("GET", "/api/info", token=SHARE_TOKEN)
    check("PS share info", obj.get("ok") is True and bool(obj.get("name")) and obj.get("root") == "@root", obj)
    st, obj = share_json("GET", "/api/list", [("path", "@root")], token="wrong")
    check("PS share list неверный токен -> 403", st == 403, st)
    st, obj = share_json("GET", "/api/list", [("path", "@root")], token=SHARE_TOKEN)
    rnames = [e.get("name") for e in obj.get("entries", [])]
    check("PS share list @root: диски и домашняя папка", obj.get("ok") is True and "Домашняя папка" in rnames
          and len(obj.get("entries", [])) >= 2, obj)
    ps_share_dir = TMP / "ps_share_ops"
    (ps_share_dir / "Вложенная").mkdir(parents=True)
    (ps_share_dir / "a.txt").write_text("A", encoding="utf-8")
    (ps_share_dir / "Вложенная" / "b.bin").write_bytes(b"B" * 100)
    st, obj = share_json("GET", "/api/list", [("path", str(ps_share_dir))], token=SHARE_TOKEN)
    snames = [e["name"] for e in obj.get("entries", [])]
    check("PS share list папки", obj.get("ok") is True and "a.txt" in snames and "Вложенная" in snames
          and isinstance(obj.get("total"), int) and obj.get("total", 0) > 0, obj)
    st, obj = share_json("GET", "/api/size", [("path", str(ps_share_dir))], token=SHARE_TOKEN)
    check("PS share size", obj.get("ok") is True and obj.get("size") == 101 and obj.get("files") == 2 and obj.get("dirs") == 1, obj)
    st, obj = share_json("POST", "/api/mkdir", [("path", str(ps_share_dir)), ("name", "Новая")], token=SHARE_TOKEN)
    check("PS share mkdir", obj.get("ok") is True and (ps_share_dir / "Новая").is_dir(), obj)
    st, hd, data = share_req("POST", "/api/upload", [("path", str(ps_share_dir)), ("name", "загрузка.txt")], body=b"hello ps", token=SHARE_TOKEN)
    uobj = json.loads(data.decode("utf-8"))
    check("PS share upload", st == 200 and uobj.get("ok") is True and (ps_share_dir / "загрузка.txt").read_bytes() == b"hello ps", uobj)
    st, hd, data = share_req("GET", "/api/file", [("path", str(ps_share_dir / "a.txt"))], token=SHARE_TOKEN)
    check("PS share скачивание файла", st == 200 and data == b"A" and "attachment" in hd.get("content-disposition", ""), (st, hd))
    st, obj = share_json("POST", "/api/rename", [("path", str(ps_share_dir / "a.txt")), ("new_name", "a2.txt")], token=SHARE_TOKEN)
    check("PS share rename", obj.get("ok") is True and (ps_share_dir / "a2.txt").is_file(), obj)
    st, obj = share_json("POST", "/api/copy", [("path", str(ps_share_dir / "a2.txt")), ("dest_dir", str(ps_share_dir / "Вложенная"))], token=SHARE_TOKEN)
    check("PS share copy", obj.get("ok") is True and obj.get("processed") == 1 and (ps_share_dir / "Вложенная" / "a2.txt").is_file(), obj)
    st, obj = share_json("POST", "/api/move", [("path", str(ps_share_dir / "Вложенная" / "a2.txt")), ("dest_dir", str(ps_share_dir))], token=SHARE_TOKEN)
    check("PS share move дубликат -> (1)", obj.get("ok") is True and (ps_share_dir / "a2 (1).txt").is_file()
          and not (ps_share_dir / "Вложенная" / "a2.txt").exists(), obj)
    st, hd, data = share_req("GET", "/api/zip", [("path", str(ps_share_dir)), ("name", "архив.zip")], token=SHARE_TOKEN)
    check("PS share zip: заголовки", st == 200 and hd.get("content-type") == "application/zip", (st, hd))
    zf = zipfile.ZipFile(io.BytesIO(data))
    znames = zf.namelist()
    check("PS share zip: содержимое", "ps_share_ops/" in znames and "ps_share_ops/a2.txt" in znames
          and zf.read("ps_share_ops/a2.txt") == b"A", znames)
    st, obj = share_json("POST", "/api/delete", [("path", str(ps_share_dir / "загрузка.txt"))], token=SHARE_TOKEN)
    check("PS share delete", obj.get("ok") is True and not (ps_share_dir / "загрузка.txt").exists(), obj)
    st, obj = api("/api/share/stop", {})
    check("PS share stop", obj.get("ok") is True and obj.get("enabled") is False, obj)
    st, obj = api("/api/share/start", {})
    check("PS share повторный запуск: доступ включён", obj.get("ok") is True and obj.get("enabled") is True, obj)
    st, obj = share_json("GET", "/api/info", token=SHARE_TOKEN)
    check("PS share постоянный токен работает после повторного включения", st == 200 and obj.get("ok") is True, obj)
    try:
        ps_sf = json.loads(PAIRS_FILE.read_text(encoding="utf-8"))
    except Exception:
        ps_sf = {}
    check("PS share токен сохранён в файл", ps_sf.get("share_token") == SHARE_TOKEN, ps_sf.get("share_token"))
    st, obj = api("/api/share/stop", {})
    check("PS share снова остановлен", obj.get("ok") is True and obj.get("enabled") is False, obj)

    # --- вкладка «Другой ПК»: первый PS‑проводник подключается ко второму
    st, obj = api("/api/share/start", {}, token=TOKEN2, port=PORT2)
    code_remote = str(obj.get("code") or "")
    check("PS второй ПК: доступ включён", obj.get("ok") is True and obj.get("enabled") is True and bool(re.fullmatch(r"\d{6}", code_remote)), obj)
    st, obj = api("/api/net/status", {})
    check("PS net status до подключения", obj.get("ok") is True and obj.get("connected") is False and obj.get("saved") == [], obj)
    st, obj = api("/api/net/connect", {"url": "http://127.0.0.1:%d/w" % PORT2, "code": "000000"})
    check("PS net connect неверный код -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/net/connect", {"url": "127.0.0.1:%d" % PORT2, "code": code_remote})
    check("PS net connect", obj.get("ok") is True and obj.get("port") == PORT2 and bool(obj.get("name")), obj)
    ps_net_url = "http://127.0.0.1:%d" % PORT2
    ps_saved = obj.get("saved") or []
    check("PS net connect сохраняет компьютер в списке", len(ps_saved) == 1 and ps_saved[0].get("url") == ps_net_url
          and bool(ps_saved[0].get("name")) and ps_saved[0].get("has_token") is True
          and "token" not in ps_saved[0], ps_saved)
    try:
        ps_pf = json.loads(PAIRS_FILE.read_text(encoding="utf-8"))
    except Exception:
        ps_pf = {}
    ps_net_file = ((ps_pf.get("net_pcs") or [{}])[0] or {})
    check("PS net сохранённый компьютер записан в файл с токеном",
          ps_net_file.get("url") == ps_net_url and bool(ps_net_file.get("token")), ps_pf.get("net_pcs"))
    st, obj = api("/api/phone/list", {"backend": "net", "path": "@root"})
    net_roots = [e["name"] for e in obj.get("entries", [])]
    check("PS net list @root", obj.get("ok") is True and "Домашняя папка" in net_roots and len(net_roots) >= 2, net_roots)
    ps_net_dir = TMP / "ps_net_ops"
    ps_net_dir.mkdir()
    (ps_net_dir / "one.txt").write_text("one", encoding="utf-8")
    st, obj = api("/api/phone/list", {"backend": "net", "path": str(ps_net_dir)})
    check("PS net list папки", obj.get("ok") is True and any(e["name"] == "one.txt" for e in obj.get("entries", [])), obj)
    st, obj = api("/api/phone/mkdir", {"backend": "net", "path": str(ps_net_dir), "name": "Сеть"})
    check("PS net mkdir", obj.get("ok") is True and (ps_net_dir / "Сеть").is_dir(), obj)
    (ps_net_dir / "two.txt").write_text("two", encoding="utf-8")
    st, obj = api("/api/phone/rename", {"backend": "net", "path": str(ps_net_dir / "two.txt"), "new_name": "two2.txt"})
    check("PS net rename", obj.get("ok") is True and (ps_net_dir / "two2.txt").is_file(), obj)
    st, obj = api("/api/phone/size", {"backend": "net", "path": str(ps_net_dir)})
    check("PS net size", obj.get("ok") is True and obj.get("files") == 2 and obj.get("size") == 6, obj)
    st, obj = api("/api/app/paste", {"backend": "net", "op": "copy", "items": [str(ps_net_dir / "one.txt")], "dest": str(ps_net_dir / "Сеть")})
    check("PS net paste copy", obj.get("ok") is True and obj.get("processed") == 1 and (ps_net_dir / "Сеть" / "one.txt").is_file(), obj)
    ps_send = TMP / "ps_net_send"
    ps_send.mkdir()
    (ps_send / "file.txt").write_bytes(b"net ps file")
    ps_net_dest = ps_net_dir / "Приём"
    ps_net_dest.mkdir()
    st, obj = api("/api/transfer", {"op": "to_phone", "backend": "net", "items": [str(ps_send / "file.txt")], "dest": str(ps_net_dest)})
    job = (api("/api/job", {"id": obj.get("job")})[1].get("job") or {}) if obj.get("job") else {}
    check("PS net transfer to_phone", obj.get("ok") is True and job.get("state") == "done"
          and (ps_net_dest / "file.txt").read_bytes() == b"net ps file", (obj, job))
    ps_dl = TMP / "ps_net_dl"
    ps_dl.mkdir()
    st, obj = api("/api/transfer", {"op": "to_pc", "backend": "net", "items": [
        {"name": "file.txt", "path": str(ps_net_dest / "file.txt"), "is_dir": False, "size": 11}
    ], "dest": str(ps_dl)})
    job = (api("/api/job", {"id": obj.get("job")})[1].get("job") or {}) if obj.get("job") else {}
    check("PS net transfer to_pc", obj.get("ok") is True and job.get("state") == "done"
          and (ps_dl / "file.txt").read_bytes() == b"net ps file", (obj, job))
    st, obj = api("/api/phone/delete", {"backend": "net", "path": str(ps_net_dir), "names": ["Сеть"]})
    check("PS net delete", obj.get("ok") is True and not (ps_net_dir / "Сеть").exists(), obj)
    st, obj = api("/api/net/disconnect", {})
    check("PS net disconnect", obj.get("ok") is True, obj)
    st, obj = api("/api/net/status", {})
    ps_saved = obj.get("saved") or []
    check("PS net сохранённый компьютер остаётся после отключения",
          obj.get("connected") is False and len(ps_saved) == 1 and ps_saved[0].get("url") == ps_net_url, obj)
    st, obj = api("/api/net/saved", {})
    check("PS net saved endpoint", obj.get("ok") is True and len(obj.get("saved") or []) == 1, obj)
    st, obj = api("/api/net/connect_saved", {"url": ps_net_url})
    check("PS net connect_saved без кода подключается по сохранённому токену",
          obj.get("ok") is True and obj.get("port") == PORT2 and bool(obj.get("name")), obj)
    st, obj = api("/api/phone/list", {"backend": "net", "path": "@root"})
    check("PS net connect_saved: список дисков работает", obj.get("ok") is True and len(obj.get("entries", [])) >= 2, obj)
    st, obj = api("/api/net/disconnect", {})
    check("PS net disconnect после connect_saved", obj.get("ok") is True, obj)
    st, obj = api("/api/net/forget", {"url": "127.0.0.1:%d" % PORT2})
    check("PS net forget удаляет сохранённый", obj.get("ok") is True and obj.get("saved") == [], obj)
    st, obj = api("/api/net/connect_saved", {"url": ps_net_url})
    check("PS net connect_saved неизвестный компьютер -> ошибка", obj.get("ok") is False, obj)
    st, obj = api("/api/net/status", {})
    check("PS net forget сохраняется в состоянии", obj.get("saved") == [], obj)
    st, obj = api("/api/phone/list", {"backend": "net", "path": "@root"})
    check("PS net list после отключения -> ошибка", obj.get("ok") is False and "не подключён" in obj.get("error", "").lower(), obj)

finally:
    for p, logf in ((expl_proc, expl_log), (expl_proc2, expl_log2)):
        if p is None:
            continue
        try:
            p.terminate()
            p.wait(timeout=5)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
        try:
            logf.close()
        except Exception:
            pass
    phone_proc.terminate()
    try:
        phone_proc.wait(timeout=5)
    except Exception:
        phone_proc.kill()
    failed = [n for n, ok in results if not ok]
    print(f"\nИтого: {len(results) - len(failed)}/{len(results)} пройдено")
    if failed:
        print("ПРОВАЛЫ:", failed)
        show_log("explorer1.log")
        show_log("explorer2.log")
        sys.exit(1)
    shutil.rmtree(TMP, ignore_errors=True)
