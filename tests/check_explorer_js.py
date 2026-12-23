import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
html = (REPO / "static" / "explorer.html").read_text(encoding="utf-8")
html = html.replace("/*__TOKEN__*/null", '"testtoken"')
scripts = re.findall(r"<script>([\s\S]*?)</script>", html)
print("inline scripts:", len(scripts))
if not scripts:
    raise SystemExit("В explorer.html не найден inline-скрипт")
node = shutil.which("node")
if not node:
    raise SystemExit("Не найден Node.js (node) — он нужен для проверки синтаксиса JS")
tmp_dir = Path(tempfile.mkdtemp(prefix="faylik-js-check-"))
try:
    js = tmp_dir / "explorer_check.js"
    js.write_text(scripts[0], encoding="utf-8")
    res = subprocess.run([node, "--check", str(js)], capture_output=True, text=True)
    print("node --check:", res.returncode)
    if res.returncode != 0:
        print(res.stderr[:1500])
        sys.exit(1)

    web_html = (REPO / "android" / "app" / "assets" / "web.html").read_text(encoding="utf-8")
    web_scripts = re.findall(r"<script>([\s\S]*?)</script>", web_html)
    print("web.html inline scripts:", len(web_scripts))
    if len(web_scripts) != 1:
        print("В web.html должен быть один inline-скрипт")
        sys.exit(1)
    web_js = tmp_dir / "web_check.js"
    web_js.write_text(web_scripts[0], encoding="utf-8")
    res = subprocess.run([node, "--check", str(web_js)], capture_output=True, text=True)
    print("node --check web.html:", res.returncode)
    if res.returncode != 0:
        print(res.stderr[:1500])
        sys.exit(1)
finally:
    shutil.rmtree(tmp_dir, ignore_errors=True)

ids = ["ctx-menu", "props-modal", "props-body", "props-title", "props-close",
       "conflict-modal", "conflict-copy", "conflict-replace", "conflict-skip", "conflict-cancel",
       "left-list", "right-list", "pane-left", "pane-right",
       "btn-share", "share-modal", "share-close", "share-start", "share-stop", "share-code",
       "share-url", "share-qr", "share-alt", "share-off", "share-on", "share-error",
       "tab-net", "net-panel", "net-url", "net-code", "net-connect", "net-state", "net-error", "net-saved", "right-title"]
missing = [i for i in ids if ('id="' + i + '"') not in html]
for i in ids:
    print(i, "in html:", i not in missing)
if missing:
    print("Не найдены элементы:", ", ".join(missing))
    sys.exit(1)

web_ids = ["sort-name", "sort-size", "sort-mtime", "sort-type", "filter", "filter-info",
           "check-all", "sel-bar", "sel-count", "sel-download", "sel-move", "sel-delete", "sel-clear",
           "space-info", "upload-stats", "upload-percent", "upload-current", "upload-cancel",
           "move-modal", "move-crumbs", "move-list", "move-up", "move-here", "move-cancel",
           "conflict-title", "conflict-hint"]
web_missing = [i for i in web_ids if ('id="' + i + '"') not in web_html]
for i in web_ids:
    print("web", i, "in html:", i not in web_missing)
if web_missing:
    print("Не найдены элементы web.html:", ", ".join(web_missing))
    sys.exit(1)
print("OK")
