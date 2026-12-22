#!/usr/bin/env python3
"""Сборка faylik.apk без Gradle: aapt2 -> javac -> d8 -> zipalign -> apksigner.

Нужны JDK (javac, keytool) и Android SDK (platforms/android-XX, build-tools/XX).
Запуск: python android/build_apk.py
"""

import os
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_DIR = HERE / "app"
BUILD = HERE / "build"
LIBS = HERE / "libs"
SIGNING_PROPS = HERE / "keystore.properties"
DEFAULT_KEYSTORE = "faylik.keystore"
OUT_APK = HERE.parent / "faylik.apk"

MIN_SDK = 26
TARGET_SDK = 34
ZXING_JAR = LIBS / "zxing-core-3.5.3.jar"
PACKAGE_PATH = Path("ru") / "faylik" / "app"


def load_signing():
    props = {}
    if SIGNING_PROPS.is_file():
        for line in SIGNING_PROPS.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            props[key.strip()] = value.strip()
    store = os.environ.get("FAYLIK_KEYSTORE") or props.get("storeFile") or DEFAULT_KEYSTORE
    keystore = Path(store)
    if not keystore.is_absolute():
        keystore = HERE / keystore
    alias = os.environ.get("FAYLIK_KS_ALIAS") or props.get("keyAlias") or "faylik"
    password = os.environ.get("FAYLIK_KS_PASS") or props.get("storePassword") or ""
    return keystore, alias, password


def find_sdk():
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        p = os.environ.get(env)
        if p and Path(p).is_dir():
            return Path(p)
    cand = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"
    if cand.is_dir():
        return cand
    raise SystemExit("Не найден Android SDK (ANDROID_HOME или %LOCALAPPDATA%\\Android\\Sdk)")


def pick_dir(parent, prefix):
    dirs = sorted([d for d in parent.iterdir() if d.is_dir() and d.name.startswith(prefix)],
                  key=lambda d: d.name)
    if not dirs:
        raise SystemExit(f"В {parent} нет папок {prefix}*")
    preferred = [d for d in dirs if d.name == prefix + "35"]
    return preferred[0] if preferred else dirs[-1]


def _uleb(data, pos):
    result = 0
    shift = 0
    while True:
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, pos
        shift += 7


def dex_class_names(dex):
    string_ids_size, string_ids_off = struct.unpack_from("<II", dex, 56)
    type_ids_size, type_ids_off = struct.unpack_from("<II", dex, 64)
    class_defs_size, class_defs_off = struct.unpack_from("<II", dex, 96)
    strings = []
    for i in range(string_ids_size):
        (off,) = struct.unpack_from("<I", dex, string_ids_off + 4 * i)
        _, p = _uleb(dex, off)
        end = dex.index(b"\x00", p)
        strings.append(dex[p:end].decode("utf-8", "replace"))
    types = []
    for i in range(type_ids_size):
        (sid,) = struct.unpack_from("<I", dex, type_ids_off + 4 * i)
        types.append(strings[sid])
    names = set()
    for i in range(class_defs_size):
        (cidx,) = struct.unpack_from("<I", dex, class_defs_off + 32 * i)
        names.add(types[cidx])
    return names


SECRET_FLAGS = {"-storepass", "-keypass", "--ks-pass", "--key-pass"}


def run(cmd, cwd=None, timeout=300):
    shown = []
    hide_next = False
    for c in cmd:
        s = str(c)
        if hide_next:
            shown.append("***")
            hide_next = False
            continue
        shown.append(s)
        if s in SECRET_FLAGS:
            hide_next = True
    print(">", " ".join(shown))
    res = subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None,
                         capture_output=True, timeout=timeout)
    out = res.stdout.decode("utf-8", errors="replace")
    err = res.stderr.decode("utf-8", errors="replace")
    if out.strip():
        print(out.strip())
    if res.returncode != 0:
        print(err.strip(), file=sys.stderr)
        raise SystemExit(f"Команда завершилась с кодом {res.returncode}")
    if err.strip():
        print(err.strip(), file=sys.stderr)
    return out


def main():
    sdk = find_sdk()
    platform = pick_dir(sdk / "platforms", "android-")
    build_tools = pick_dir(sdk / "build-tools", "")
    android_jar = platform / "android.jar"
    aapt2 = build_tools / "aapt2.exe"
    d8 = build_tools / "d8.bat"
    zipalign = build_tools / "zipalign.exe"
    apksigner = build_tools / "apksigner.bat"
    for tool in (android_jar, aapt2, d8, zipalign, apksigner, ZXING_JAR):
        if not tool.is_file():
            raise SystemExit(f"Не найден {tool}")
    for tool in ("javac", "keytool", "jar"):
        if not shutil.which(tool):
            raise SystemExit(f"Не найдено в PATH: {tool}")

    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True)

    # 1. Ресурсы и R.java
    run([aapt2, "compile", "--dir", APP_DIR / "res", "-o", BUILD / "res.zip"])
    assets_dir = APP_DIR / "assets"
    link_cmd = [
        aapt2, "link",
        "-o", BUILD / "base.apk",
        "-I", android_jar,
        "--manifest", APP_DIR / "AndroidManifest.xml",
        "-R", BUILD / "res.zip",
        "--java", BUILD / "gen",
        "--min-sdk-version", str(MIN_SDK),
        "--target-sdk-version", str(TARGET_SDK),
        "--auto-add-overlay",
    ]
    if assets_dir.is_dir():
        link_cmd += ["-A", assets_dir]
    run(link_cmd)

    # 2. Компиляция Java
    classes = BUILD / "classes"
    classes.mkdir()
    r_java = BUILD / "gen" / PACKAGE_PATH / "R.java"
    sources = [
        APP_DIR / "java" / PACKAGE_PATH / "MainActivity.java",
        APP_DIR / "java" / PACKAGE_PATH / "SettingsActivity.java",
        APP_DIR / "java" / PACKAGE_PATH / "PhoneForegroundService.java",
        APP_DIR / "java" / PACKAGE_PATH / "PhoneServer.java",
        APP_DIR / "java" / PACKAGE_PATH / "Prefs.java",
        APP_DIR / "java" / PACKAGE_PATH / "UiTheme.java",
        APP_DIR / "java" / PACKAGE_PATH / "ServerCore.java",
        APP_DIR / "java" / PACKAGE_PATH / "Diag.java",
        APP_DIR / "java" / PACKAGE_PATH / "FaylikApp.java",
        r_java,
    ]
    if not r_java.is_file():
        raise SystemExit(f"aapt2 не сгенерировал {r_java}")
    cp = os.pathsep.join([str(android_jar), str(ZXING_JAR)])
    run(["javac", "-encoding", "UTF-8", "--release", "8", "-classpath", cp,
         "-d", classes] + sources)
    run(["jar", "cf", BUILD / "classes.jar", "-C", classes, "."])

    # 3. DEX
    dex_dir = BUILD / "dex"
    dex_dir.mkdir()
    run(["cmd", "/c", d8, "--release", "--lib", android_jar, "--min-api", str(MIN_SDK),
         "--output", dex_dir, BUILD / "classes.jar", ZXING_JAR])
    dex = dex_dir / "classes.dex"
    if not dex.is_file():
        raise SystemExit("d8 не создал classes.dex")

    # 4. Упаковка dex в APK
    with_dex = BUILD / "with-dex.apk"
    shutil.copyfile(BUILD / "base.apk", with_dex)
    with zipfile.ZipFile(with_dex, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.write(dex, "classes.dex")

    # 5. Выравнивание
    aligned = BUILD / "aligned.apk"
    run([zipalign, "-f", "-p", "4", with_dex, aligned])

    # 6. Ключ и подпись
    keystore, ks_alias, ks_pass = load_signing()
    if not ks_pass:
        raise SystemExit(
            "Не задан пароль ключа подписи. Скопируйте android/keystore.properties.example\n"
            "в android/keystore.properties и укажите ключ или задайте переменные окружения\n"
            "FAYLIK_KEYSTORE, FAYLIK_KS_ALIAS, FAYLIK_KS_PASS."
        )
    if not keystore.is_file():
        run([
            "keytool", "-genkeypair", "-keystore", keystore, "-alias", ks_alias,
            "-storepass", ks_pass, "-keypass", ks_pass,
            "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
            "-dname", "CN=faylik, O=faylik, C=RU",
        ])
    run([
        "cmd", "/c", apksigner, "sign",
        "--ks", keystore, "--ks-key-alias", ks_alias,
        "--ks-pass", "pass:" + ks_pass, "--key-pass", "pass:" + ks_pass,
        "--out", OUT_APK, aligned,
    ])

    # 7. Проверка
    run(["cmd", "/c", apksigner, "verify", "--verbose", "--print-certs", OUT_APK])
    badging = run([aapt2, "dump", "badging", OUT_APK])

    with zipfile.ZipFile(OUT_APK) as zf:
        defined = dex_class_names(zf.read("classes.dex"))
        names = set(zf.namelist())
    if "assets/web.html" not in names:
        raise SystemExit("В APK не попал assets/web.html (веб-режим)")
    required = (
        "Lcom/google/zxing/MultiFormatReader;",
        "Lcom/google/zxing/PlanarYUVLuminanceSource;",
        "Lcom/google/zxing/common/HybridBinarizer;",
        "Lru/faylik/app/MainActivity;",
        "Lru/faylik/app/SettingsActivity;",
        "Lru/faylik/app/PhoneForegroundService;",
        "Lru/faylik/app/PhoneServer;",
        "Lru/faylik/app/Prefs;",
        "Lru/faylik/app/UiTheme;",
        "Lru/faylik/app/ServerCore;",
        "Lru/faylik/app/Diag;",
        "Lru/faylik/app/FaylikApp;",
    )
    missing = [c for c in required if c not in defined]
    if missing:
        raise SystemExit("В classes.dex не хватает классов: " + ", ".join(missing))
    zxing_count = sum(1 for c in defined if "com/google/zxing" in c)
    print()
    print(f"classes.dex: классов {len(defined)}, из них ZXing {zxing_count}")
    print(f"Готово: {OUT_APK} ({OUT_APK.stat().st_size} байт)")
    for line in badging.splitlines():
        if line.startswith(("package:", "launchable-activity:", "uses-permission:", "application-label:", "sdkVersion:", "targetSdkVersion:")):
            print("  " + line)


if __name__ == "__main__":
    main()
