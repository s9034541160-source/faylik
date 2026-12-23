# faylik

**Minimalist file manager between your computer and Android phone over Wi‑Fi.**

[Русский](README.ru.md)

`faylik` does one job — moving and managing files between a PC and an Android phone on the same
local network — and does it with as little fuss as possible. No cloud, no accounts, no internet,
no heavy frameworks. Two panes in a browser on the PC and one small app on the phone; or no app
on the PC at all — just a browser.

> **Small by design. Capable where it matters.**

![faylik demo: copy a file to the phone and pick Copy, Replace, Skip or Cancel on a name conflict](docs/screenshots/demo.gif)

## Screenshots

![faylik explorer: computer files on the left, phone storage on the right](docs/screenshots/explorer.png)

![Conflict dialog: Copy, Replace, Skip or Cancel](docs/screenshots/conflict.png)

![Web mode: phone files in a browser, no app on the PC](docs/screenshots/web-mode.png)

## Why faylik

- **Minimal footprint.** The desktop explorer is a single Python file that uses only the standard
  library (or a single PowerShell script where Python is locked down). The Android app is about
  290 KB: plain Java, no AndroidX, no Gradle — built with `javac` + `d8`.
- **No cloud, no accounts.** Data goes directly over local Wi‑Fi; the internet is never involved.
- **Browser‑only mode.** A phone or a computer running the faylik explorer can serve its own file
  manager page — a device with nothing but a browser can browse, download and upload files.
- **Direct computer‑to‑computer link.** The **Поделиться** button in the explorer shares this PC
  through a browser (like the phone's web mode), and the **Другой ПК** tab connects another computer
  right into the explorer — laptop ↔ laptop, computer ↔ laptop, phone ↔ computer.
- **Yet a full explorer.** Two panes, copy / move / paste, rename, delete, properties, hotkeys,
  drag & drop, conflict choice, FTP and MTP, background server, SD card support.
- **Asks before overwriting.** If a file with the same name already exists, faylik offers
  **Copy** (keep both, the new one gets `(1)`), **Replace**, **Skip** or **Cancel** — no silent
  renames.
- **Fast.** `TCP_NODELAY`, keep‑alive connections, 256 KB / 1 MB buffers, up to 4 parallel file
  transfers in the explorer and 3 in the browser.

## Installation

### Phone

1. Download `faylik.apk` from [Releases](../../releases/latest).
2. Open it on the phone and allow installation from this source.
3. Launch **faylik** and grant **All files access** (without it the PC cannot see `DCIM`,
   `Download`, etc.).

### Computer — pick what fits

| Option | Requirements | Start |
|---|---|---|
| **Python explorer** (recommended) | Python 3.10+ on Windows 10/11 | `explorer.bat` or `python explorer.py` |
| **PowerShell explorer** | Only built‑in Windows PowerShell 5.1 | `explorer-ps.bat` |
| **Browser only** | Nothing to install | Open the phone's web‑mode address in any browser |
| **Quick share** | Python 3.10+ | `faylik.bat` or `python faylik.py` — QR page + `Sync` folder |

Put `faylik.apk` next to `explorer.py` (or `explorer.ps1`) if you want the QR pairing page to serve
the APK to the phone directly.

## Quick start

1. Start `explorer.bat` on the PC — the explorer opens at `http://127.0.0.1:8770/` (this page is
   available only from this computer). Allow Python access to **private networks** in the Windows
   firewall when asked.
2. On the right pane choose the **App** tab — a QR code appears.
3. In the faylik app, tap **Scan QR code on the computer** and point the camera at the QR code.
   In a couple of seconds the phone appears in the right pane: **Internal storage**, **SD card**.
4. Select files or folders on either side and press **To phone →** / **← To computer**, use
   Ctrl+C / Ctrl+X / Ctrl+V, or drag them to the other pane.

The phone and the PC must be on the same Wi‑Fi network (a phone hotspot works too). Pair once:
the computer remembers the phone in `faylik-pairs.json` next to `explorer.py` and reconnects
automatically — no QR code needed after restarts.

No app on the PC? In the faylik app turn on the server and open the **Web mode** address
(`http://<phone‑ip>:<port>`) in the browser, then enter the 6‑digit code — see
[Browser mode](#browser-mode-no-app-on-the-pc).

Need to move files between computers? Press **Поделиться** in the explorer on one of them and open
the shown address in a browser on the other device — or connect to it on the **Другой ПК** tab
(see [Computers over the network](#computers-over-the-network-share-and-the-other-pc-tab)).

## Features

### Two‑pane explorer

- **Left pane — computer:** shortcuts, disks with free space, folders, new folder, rename, delete
  (to the recycle bin on Windows), open, show in Explorer.
- **Right pane — phone:** three connection modes — **App** (QR pairing, recommended),
  **Wi‑Fi FTP**, **USB MTP**.
- Copy, move, paste between panes and inside the phone; drag & drop; transfer progress; automatic
  list refresh.
- **Context menu** (right click): open, show in Explorer, copy, cut, paste, rename, delete,
  properties, copy path, new folder, refresh, select all.
- **Conflict dialog:** Copy / Replace / Skip / Cancel for any operation that would overwrite
  existing files (PC ↔ phone, inside the PC, inside the phone, browser uploads). Replacing an
  existing folder with a file is refused with a clear message.
- **Hotkeys:** F2 rename, Delete delete, F5 / Ctrl+R refresh, Backspace up, Enter open,
  Ctrl+A select all, Esc close menu.
- **Properties:** name, folder, type, size, modified date, full path; totals for multi‑selection.
- **Free space and folder sizes:** phone volumes show their free space, and a folder size can be
  calculated on demand with **Folder size** in the context menu (App or FTP connections).
- Sort by name / size / date (folders first), double click opens folders and files.
- **Speed:** enlarged buffers, `TCP_NODELAY`, keep‑alive, parallel file transfers. A single large
  file is limited by Wi‑Fi: 2.4 GHz usually gives 2–5 MB/s, 5 GHz is noticeably faster; a phone
  hotspot works too. In the PowerShell version transfers are sequential (only the copy buffer is
  enlarged).

### Computers over the network: Share and the Other PC tab

- **Share button** in the explorer header turns on access to this computer for other devices on
  the same Wi‑Fi: it shows a 6‑digit code, a QR code and an address like `http://<ip>:<port>/w`.
  While sharing is on, a browser on another PC, laptop or phone opens the same HTML explorer: all
  drives and the home folder, free space, sorting and search, multi‑select, folder and multi‑item
  ZIP downloads, uploads with detailed progress, rename, move and delete. **Stop sharing** closes
  the page and resets the code.
- **Other PC tab** in the right pane: enter the address and code from the other computer (e.g.
  `http://192.168.1.10:8770/w` and the code from its Share dialog) — its drives and home folder
  appear in the right pane like phone storage. Copy and move both ways with progress and the
  conflict dialog, paste inside the other PC, rename, delete, properties and folder size
  measurement work.
- **Saved computers:** after a successful connection the address, name and access token of the
  other PC are remembered (in `faylik-pairs.json`, key `net_pcs`). The sharing PC also keeps a
  permanent access token in `faylik-pairs.json` (`share_token`) across stop and explorer restart,
  so a PC that connected once comes back without a code: just click it in the **Saved computers**
  list (sharing must be enabled on that PC). The 6‑digit code is still needed for the first
  connection of a new device; × removes an entry.
- Available in both explorers — `explorer.py` and `explorer.ps1`; the web page is the same one the
  phone app serves.
- **Scenarios:** laptop ↔ laptop, laptop ↔ desktop, phone browser ↔ laptop/desktop, desktop ↔ phone
  (app or the phone's web mode).

### Phone app

- Server switch, **Run in background** (foreground notification with address, browser code and a
  **Stop** button), Android 13+ notification permission and battery‑settings shortcuts.
- **Appearance:** light and dark themes; follows the system theme by default, or choose **System /
  Light / Dark** in Settings. Status bar and navigation bar match the theme.
- **Settings:** phone name, port (1024–65535, default 8788, next free port if busy), **Forget
  computer**, system app settings, battery settings.
- **SD card:** volumes are detected via `StorageManager`, with diagnostics shown on screen.
  Each volume on the main screen shows its free space: "free X of Y".
- **Diagnostics:** recent actions log and the last crash text, with refresh / clear buttons.
- Permanent random token for the PC; one‑time QR pairing code valid for 15 minutes.

### Web mode (no app on the PC)

1. In the faylik app enable the server — the **Web mode** block shows `http://<phone‑ip>:<port>`
   and a 6‑digit access code (also visible in the notification).
2. Open that address in any browser on the PC (same Wi‑Fi or phone hotspot) and enter the code.
3. Browse volumes and folders, download files and folders (as ZIP archives), upload files
   (button or drag & drop), create folders, rename, delete, select multiple items and move them
   to other folders.

- **Used and free space:** volumes show free space and a usage bar, and the folder header shows
  "Used X of Y · free Z". A folder size is calculated on demand with the **Размер** button in the
  folder row (file and folder counts are in the tooltip).
- **Sorting and search:** click **Имя / Размер / Тип / Изменён** headers to sort (folders always
  first); a second click flips the direction and the choice is saved in the browser. The
  **Поиск по имени** field filters the current folder.
- **Selection and batch actions:** checkboxes on rows (Shift for a range, **Выделить все**), and
  an action bar: **Скачать** (several files and folders as one ZIP archive), **Переместить**
  (destination folder picker with the same Copy / Replace / Skip conflict dialog), **Удалить**.
  Folder rows also have a **ZIP** button to download them as an archive.
- **Upload progress:** percent, bytes uploaded of total, speed, time remaining, file number and
  the files in progress; the **Отменить** button aborts the upload.
- **Light and dark themes:** the page follows the system color scheme automatically (light by
  default), and the **Тема** button in the header cycles **Auto → Light → Dark** (saved in the
  browser).
- **Auto‑refresh:** the file list silently re‑loads every 3 seconds — new or deleted files appear
  without pressing **Refresh**. Polling pauses while an action or dialog is active and while the
  tab is in the background; on returning to the tab the list refreshes immediately.

The code is valid until the server restarts; 5 wrong attempts block input for one minute.
Everything works directly over Wi‑Fi — nothing is installed on the PC.

### Quick share (`faylik.bat`)

- Double‑click `faylik.bat` (or run `python faylik.py`): a page with a QR code opens on the PC.
- Scan it with the phone camera: phone → PC with "Send files to computer", PC → phone by dropping
  files on the PC page — they land in the `Sync` folder and appear on the phone.
- Duplicate names are saved as `name (1).ext`.
- Custom folder / port: `faylik.bat "D:\Photos"`, `--port 9000`, `--no-open`.

### Wi‑Fi FTP and USB MTP

- **FTP:** start an FTP server on the phone (e.g. Primitive FTPd), open the **Wi‑Fi · FTP** tab,
  enter address, port (usually 2121) and credentials, connect. Delete has no recycle bin.
- **MTP:** connect a data cable, unlock the phone and choose "File transfer (MTP)" → **USB · MTP**
  tab → **Find phone** → pick the storage. Rename is unavailable; Windows may ask to confirm
  deletion.

## How it works and security

- The desktop page and API are available only from this computer (`127.0.0.1`).
- Over LAN only `/pair/<code>`, `/app.apk`, `/api/pair` (one‑time code required),
  `/api/app/hello` (permanent phone token required), and the `/w` page plus the computer‑sharing
  API — only while **Поделиться** is enabled and only with the code and token — are exposed.
- Sharing this computer is off by default and works only until stopped: after 5 wrong codes input
  is blocked for a minute; when stopped `/w` and the API return 404/403, and the code for new
  devices will be new next time. The permanent access token is kept in `faylik-pairs.json`
  (`share_token`) so saved computers reconnect without a code. While sharing is on, other devices
  can see all drives and the home folder of this computer — enable it only on trusted networks.
- A connection to another PC (**Другой ПК**) stores its address, name and token in
  `faylik-pairs.json` (`net_pcs`) and reconnects without a code while sharing is enabled there;
  × removes the entry.
- The phone app runs an HTTP server protected by a permanent random token; QR pairing passes the
  PC address and a one‑time code, the app sends its address and token to the PC.
- Web mode serves `web.html` without data and exchanges the 6‑digit code for the token.
- `faylik-pairs.json` stores paired phone tokens, other PCs and this computer's share token — do
  not share it (remove a pair with **Forget** in the explorer, a PC with × in the saved list; to
  rotate the share token delete the `share_token` key). It is excluded from git.

## Requirements

- **Phone:** Android 8.0+ (minSdk 26).
- **Computer:** Windows 10/11. Python 3.10+ for `explorer.py` / `faylik.py`, or just built‑in
  PowerShell 5.1 for `explorer.ps1`, or a modern browser for web mode.
- **Network:** phone and PC on the same Wi‑Fi network or a phone hotspot.

## Build the APK from source

```bat
python android\build_apk.py
```

Requires JDK 17+ (`javac`, `keytool`, `jar` in `PATH`) and Android SDK (`platforms/android-35`,
`build-tools/36.0.0` — nearby versions work too; searched in `ANDROID_HOME` or
`%LOCALAPPDATA%\Android\Sdk`). No Gradle: `aapt2 → javac → d8 → zipalign → apksigner`; the script
checks that the required classes (including the ZXing QR decoder) are inside the APK.

**Signing key.** The private key is not in the repository. The script reads
`android/keystore.properties` (copy `android/keystore.properties.example`; the real file is
gitignored) or environment variables `FAYLIK_KEYSTORE`, `FAYLIK_KS_ALIAS`, `FAYLIK_KS_PASS`.
If the keystore file does not exist, `keytool` creates one with this alias and password. To
install over a release APK, sign with the same key; otherwise uninstall the previous version first.

Sources in `android/app/`:

- `java/ru/faylik/app/PhoneServer.java` — phone storage HTTP server (pure Java, no Android API;
  runs and is tested on a PC); also serves the web‑mode page;
- `assets/web.html` — web‑mode page (phone storage file manager for the PC browser);
- `java/ru/faylik/app/MainActivity.java` — main screen: storage permission, server and
  background switches, QR camera scanning and PC pairing;
- `java/ru/faylik/app/SettingsActivity.java` — phone name, port, forget computer, system and
  battery settings;
- `java/ru/faylik/app/PhoneForegroundService.java` — foreground server service with notification
  and Stop button; reports the phone address to the PC when the network changes;
- `java/ru/faylik/app/ServerCore.java` — server start/stop, storage volumes, Wi‑Fi IP, `/api/app/hello`;
- `java/ru/faylik/app/Prefs.java` — persistent settings (token, name, port, saved PC);
- `java/ru/faylik/app/Diag.java`, `FaylikApp.java` — action log and crash capture;
- `AndroidManifest.xml`, `res/` — manifest, name, icons.

QR decoder library: `android/libs/zxing-core-3.5.3.jar` (ZXing, Apache License 2.0).

## Tests

Automated tests live in `tests/` and target Windows (Java phone server, Python explorer backend,
PowerShell version, web and JS parts). They need Python 3.10+, JDK 17+ (`javac`, `java`), Node.js
for the JS check, PowerShell 5.1 for the PS version and `pip install pyftpdlib` for the FTP test.
Tests create temporary folders in the system temp directory and never touch working files.

```bat
python tests\phone_server_test.py     :: phone app server (PhoneServer.java), 84 checks
python tests\app_backend_test.py      :: Python explorer + app, 122 checks
python tests\explorer_test.py         :: Python explorer + FTP, 135 checks
python tests\ps_backend_test.py       :: PowerShell explorer, 148 checks
python tests\test_faylik.py           :: quick share faylik.py, 40 checks
python tests\check_explorer_js.py     :: JS syntax in explorer.html and web.html (needs Node.js)
python tests\dex_check.py faylik.apk  :: classes in classes.dex (if the APK is built)
```

Checks that need `faylik.apk` next to `explorer.py` (serving the APK and the pairing page) run
only when the file exists; otherwise they are skipped with `SKIP`.

## Project structure

- `faylik.py`, `static/pc.html`, `static/phone.html` — quick share over QR code and `Sync` folder.
- `explorer.py`, `static/explorer.html`, `mtp_bridge.ps1` — two‑pane Python explorer: computer,
  faylik app, FTP client, MTP via Windows Explorer, computer sharing and the Other PC tab; saved
  pairs and computers — `faylik-pairs.json` (created after the first pairing or connection).
- `explorer.ps1`, `explorer-ps.bat` — the same explorer on built‑in PowerShell (no Python):
  local files, the phone via the app, computer sharing and the Other PC tab.
- `android/` — phone app sources, `assets/web.html` (web mode), `build_apk.py`.
- `static/qrcode.js` — QR generator [qrcode-generator](https://github.com/kazuhikoarase/qrcode-generator)
  by Kazuhiko Arase (MIT).
- `tests/` — automated tests.
- `docs/screenshots/` — screenshots and the demo GIF for this README.
- `LICENSE` — MIT.

## Troubleshooting

- **The phone does not open the address (quick share):** make sure the phone is on the same Wi‑Fi
  network; allow Python access to private networks in Windows Firewall; if the PC has several
  network addresses (VPN, virtual adapters), pick another address in the drop‑down under the QR
  code.
- **Corporate restrictions:** locked‑down PCs may block local servers or isolate Wi‑Fi — a phone
  hotspot, the PowerShell version or the browser‑only web mode usually help.
- **Phone app:** if something fails, open **Settings → Diagnostics** and send the text from there.

Looking for pure send‑and‑receive without a PC server? [LocalSend](https://github.com/localsend/localsend)
is a great open‑source option — it needs apps on both devices and does not browse phone folders
in a desktop file manager.

## License

[MIT](LICENSE). Third‑party: `static/qrcode.js` (qrcode-generator, MIT) and
`android/libs/zxing-core-3.5.3.jar` (ZXing, Apache License 2.0) keep their own licenses.
