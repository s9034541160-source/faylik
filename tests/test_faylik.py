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
TMP = Path(tempfile.mkdtemp(prefix="faylik-test-"))
SHARE = TMP / "Sync"
PORT = 18765

proc = subprocess.Popen(
    [sys.executable, str(APP / "faylik.py"), str(SHARE), "--port", str(PORT), "--no-open"],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
)

results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)) if (extra and not cond) else ""))


def req(method, host, path, body=None, headers=None, timeout=15):
    conn = http.client.HTTPConnection(host, PORT, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


try:
    deadline = time.time() + 15
    ready = False
    while time.time() < deadline:
        try:
            st, _, _ = req("GET", "127.0.0.1", "/api/info", timeout=2)
            if st == 200:
                ready = True
                break
        except OSError:
            time.sleep(0.2)
    check("сервер запустился", ready)
    if not ready:
        raise SystemExit(1)

    st, _, body = req("GET", "127.0.0.1", "/api/info")
    info = json.loads(body)
    urls = info["urls"]
    print("URLs:", urls)
    token = urls[0].split("/s/")[1].rstrip("/")
    lan_host = urllib.parse.urlsplit(urls[0]).hostname
    check("папка создана", SHARE.is_dir(), info)
    check("токен в URL", len(token) >= 10, token)

    # --- страницы
    st, hdr, body = req("GET", "127.0.0.1", "/")
    text = body.decode("utf-8")
    check("PC-страница 200", st == 200, st)
    check("PC-страница: плейсхолдеры заменены", "__FOLDER__" not in text and "/*__URLS__*/[]" not in text)
    check("PC-страница: URL с токеном", ("/s/" + token + "/") in text)
    check("PC-страница: qrcode.js подключён", "/static/qrcode.js" in text)

    if lan_host and lan_host != "127.0.0.1":
        st, _, _ = req("GET", lan_host, "/")
        check("PC-страница недоступна по LAN-адресу", st == 404, st)
        st, _, _ = req("GET", lan_host, "/api/list")
        check("PC API недоступен по LAN-адресу", st == 404, st)
        st, _, body = req("GET", lan_host, "/s/" + token + "/")
        check("телефонная страница доступна по LAN-адресу", st == 200, st)
    else:
        check("LAN-адрес найден", False, "только 127.0.0.1")

    st, _, body = req("GET", "127.0.0.1", "/s/" + token + "/")
    text = body.decode("utf-8")
    check("телефонная страница 200", st == 200, st)
    check("телефонная страница: base подставлен", ('"/s/' + token + '/"') in text and "/*__BASE__*/null" not in text)

    st, _, _ = req("GET", "127.0.0.1", "/s/wrongtoken/api/list")
    check("неверный токен -> 404", st == 404, st)
    st, _, _ = req("GET", "127.0.0.1", "/s/" + token + "/../api/list")
    check("кривой путь -> 404", st == 404, st)

    st, hdr, body = req("GET", "127.0.0.1", "/static/qrcode.js")
    check("qrcode.js отдаётся", st == 200 and len(body) > 50000, (st, len(body)))

    # --- загрузка с телефона (кириллица, пробелы, бинарные данные)
    payload = os.urandom(3 * 1024 * 1024 + 17)
    cname = "Отчёт за декабрь (final).pdf"
    q = urllib.parse.quote(cname, safe="")
    st, _, body = req("POST", "127.0.0.1", "/s/" + token + "/api/upload?name=" + q, body=payload,
                      headers={"Content-Type": "application/octet-stream", "Content-Length": str(len(payload))})
    check("загрузка с телефона 200", st == 200, (st, body[:200]))
    data = json.loads(body)
    check("имя сохранено кириллицей", data.get("name") == cname, data)
    saved = SHARE / cname
    check("файл на диске совпадает", saved.is_file() and saved.read_bytes() == payload)

    st, _, body = req("POST", "127.0.0.1", "/s/" + token + "/api/upload?name=" + q, body=b"second",
                      headers={"Content-Length": "6"})
    data = json.loads(body)
    check("дубликат получает (1)", st == 200 and data.get("name") == "Отчёт за декабрь (final) (1).pdf", data)

    # --- загрузка с ПК
    st, _, body = req("POST", "127.0.0.1", "/api/upload?name=hello.txt", body=b"hello",
                      headers={"Content-Length": "5"})
    check("загрузка с ПК 200", st == 200 and (SHARE / "hello.txt").read_bytes() == b"hello", (st, body[:200]))

    # --- path traversal
    st, _, body = req("POST", "127.0.0.1", "/api/upload?name=" + urllib.parse.quote("../../evil.txt", safe=""),
                      body=b"x", headers={"Content-Length": "1"})
    check("traversal обезврежен", st == 200 and (SHARE / "evil.txt").is_file() and not (TMP / "evil.txt").exists(), (st, body[:200]))

    # --- запрещённые символы / пустое имя
    st, _, body = req("POST", "127.0.0.1", "/api/upload?name=" + urllib.parse.quote('a<b>:c?.txt', safe=""),
                      body=b"y", headers={"Content-Length": "1"})
    check("запрещённые символы заменены", st == 200 and (SHARE / "a_b__c_.txt").is_file(), json.loads(body))

    # --- пустое тело
    st, _, _ = req("POST", "127.0.0.1", "/api/upload?name=empty.txt", body=b"", headers={"Content-Length": "0"})
    check("пустой файл -> 400", st == 400, st)

    # --- неверный токен при загрузке
    st, _, _ = req("POST", "127.0.0.1", "/s/nope/api/upload?name=x.txt", body=b"zzz", headers={"Content-Length": "3"})
    check("загрузка с неверным токеном -> 404", st == 404 and not (SHARE / "x.txt").exists(), st)

    # --- список
    st, _, body = req("GET", "127.0.0.1", "/s/" + token + "/api/list")
    listing = json.loads(body)
    names = [f["name"] for f in listing["files"]]
    print("Files:", names)
    check("список содержит файлы", all(n in names for n in [cname, "Отчёт за декабрь (final) (1).pdf", "hello.txt", "evil.txt"]), names)
    check("в списке нет .part и пустого", not any(n.endswith(".part") for n in names) and "empty.txt" not in names, names)
    sizes_ok = all(f["size"] == (SHARE / f["name"]).stat().st_size for f in listing["files"])
    check("размеры в списке верны", sizes_ok)
    mtimes = [f["mtime"] for f in listing["files"]]
    check("сортировка по времени desc", mtimes == sorted(mtimes, reverse=True), mtimes)

    # --- скачивание
    st, hdr, body = req("GET", "127.0.0.1", "/s/" + token + "/f/" + q)
    check("скачивание 200 и байты совпадают", st == 200 and body == payload, (st, len(body)))
    cd = hdr.get("Content-Disposition", "")
    check("Content-Disposition с UTF-8 именем", "attachment" in cd and "filename*=UTF-8''" in cd, cd)
    check("Content-Type октет-стрим", hdr.get("Content-Type") == "application/octet-stream", hdr.get("Content-Type"))

    st, _, _ = req("GET", "127.0.0.1", "/s/" + token + "/f/" + urllib.parse.quote("missing.txt", safe=""))
    check("скачивание несуществующего -> 404", st == 404, st)
    st, _, _ = req("GET", "127.0.0.1", "/s/" + token + "/f/" + urllib.parse.quote("../faylik.py", safe=""))
    check("скачивание вне папки -> 404", st == 404, st)

    # --- HEAD
    st, hdr, body = req("HEAD", "127.0.0.1", "/s/" + token + "/f/hello.txt")
    check("HEAD отдаёт размер без тела", st == 200 and hdr.get("Content-Length") == "5" and body == b"", (st, hdr.get("Content-Length"), len(body)))

    # --- открытие папки (не запускаем проводник в тесте, только маршрут неверного метода)
    st, _, _ = req("GET", "127.0.0.1", "/api/open")
    check("GET /api/open -> 404", st == 404, st)

    # --- JS-синтаксис и генерация QR через node
    pc_html = req("GET", "127.0.0.1", "/")[2].decode("utf-8")
    ph_html = req("GET", "127.0.0.1", "/s/" + token + "/")[2].decode("utf-8")
    node = shutil.which("node")
    if node:
        for fname, html_src in (("pc", pc_html), ("phone", ph_html)):
            scripts = re.findall(r"<script>([\s\S]*?)</script>", html_src)
            check(f"{fname}.html: один inline-скрипт", len(scripts) == 1, len(scripts))
            js_file = TMP / f"{fname}.js"
            js_file.write_text(scripts[0], encoding="utf-8")
            res = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
            check(f"{fname}.html: JS без синтаксических ошибок", res.returncode == 0, res.stderr[:500])

        qr_test = r"""
const fs = require('fs'), vm = require('vm');
const src = fs.readFileSync(process.argv[2], 'utf8');
const ctx = { console };
vm.createContext(ctx);
vm.runInContext(src, ctx);
const qr = ctx.qrcode(0, 'M');
qr.addData(process.argv[3]);
qr.make();
const svg = qr.createSvgTag({ cellSize: 5, margin: 2, scalable: true });
if (!svg.startsWith('<svg') || !svg.includes('<path d="M')) { console.error('bad svg'); process.exit(1); }
console.log('modules=' + qr.getModuleCount() + ' svgLen=' + svg.length);
"""
        qr_file = TMP / "qr_test.js"
        qr_file.write_text(qr_test, encoding="utf-8")
        res = subprocess.run([node, str(qr_file), str(APP / "static" / "qrcode.js"), urls[0]],
                             capture_output=True, text=True)
        check("QR-код генерируется (node)", res.returncode == 0 and "modules=" in res.stdout, (res.stdout, res.stderr[:400]))
        print("QR test:", res.stdout.strip())
    else:
        check("node найден", False)

finally:
    proc.terminate()
    try:
        out, _ = proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
    print("\n--- output сервера ---")
    print(out.decode("utf-8", errors="replace"))
    failed = [n for n, ok in results if not ok]
    print(f"\nИтого: {len(results) - len(failed)}/{len(results)} пройдено")
    if failed:
        print("ПРОВАЛЫ:", failed)
        sys.exit(1)
    shutil.rmtree(TMP, ignore_errors=True)
