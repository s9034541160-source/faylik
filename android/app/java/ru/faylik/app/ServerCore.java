package ru.faylik.app;

import android.content.Context;
import android.os.Build;
import android.os.Environment;
import android.os.storage.StorageManager;
import android.os.storage.StorageVolume;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.reflect.Method;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Enumeration;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

final class ServerCore {
    static final Object LOCK = new Object();
    private static PhoneServer server;
    private static int port = 0;
    static volatile String lastError = "";
    static volatile String webCode = "";
    static volatile String volumesDebug = "";
    private static final PhoneServer.Logger QUIET = new PhoneServer.Logger() {
        public void log(String message) {
        }
    };

    private ServerCore() {
    }

    static boolean hasStorageAccess(Context ctx) {
        if (Build.VERSION.SDK_INT >= 30) {
            return Environment.isExternalStorageManager();
        }
        return ctx.checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE)
                == android.content.pm.PackageManager.PERMISSION_GRANTED;
    }

    static File[] collectVolumes(Context ctx) {
        List<File> list = new ArrayList<File>();
        Set<String> seen = new HashSet<String>();
        StringBuilder dbg = new StringBuilder();
        File internal = Environment.getExternalStorageDirectory();
        if (internal != null) {
            try {
                list.add(internal);
                seen.add(internal.getCanonicalPath());
            } catch (Exception ignored) {
            }
        }
        try {
            StorageManager sm = (StorageManager) ctx.getSystemService(Context.STORAGE_SERVICE);
            if (sm != null) {
                List<StorageVolume> svs = sm.getStorageVolumes();
                dbg.append("SM:").append(svs.size());
                for (StorageVolume sv : svs) {
                    String state = "";
                    File dir = null;
                    boolean primary = false;
                    try {
                        state = sv.getState() == null ? "" : sv.getState();
                    } catch (Exception ignored) {
                    }
                    try {
                        primary = sv.isPrimary();
                    } catch (Exception ignored) {
                    }
                    if (Build.VERSION.SDK_INT >= 30) {
                        try {
                            dir = sv.getDirectory();
                        } catch (Exception ignored) {
                        }
                    }
                    if (dir == null) {
                        try {
                            Method m = sv.getClass().getMethod("getPath");
                            Object v = m.invoke(sv);
                            if (v instanceof String) {
                                dir = new File((String) v);
                            }
                        } catch (Exception ignored) {
                        }
                    }
                    dbg.append(" [").append(primary ? "p" : "x").append(" ")
                            .append(state.isEmpty() ? "?" : state).append(" ")
                            .append(dir == null ? "?" : dir.getAbsolutePath()).append("]");
                    if (dir != null && Environment.MEDIA_MOUNTED.equals(state) && dir.isDirectory()) {
                        try {
                            String path = dir.getCanonicalPath();
                            if (!seen.contains(path)) {
                                list.add(dir);
                                seen.add(path);
                            }
                        } catch (Exception ignored) {
                        }
                    }
                }
            } else {
                dbg.append("SM:нет");
            }
        } catch (Exception e) {
            dbg.append("SM-ошибка");
        }
        try {
            File[] appDirs = ctx.getExternalFilesDirs(null);
            dbg.append(" EFD:").append(appDirs == null ? 0 : appDirs.length);
            if (appDirs != null) {
                for (File dir : appDirs) {
                    if (dir == null) {
                        continue;
                    }
                    File root = dir;
                    for (int up = 0; up < 4 && root != null; up++) {
                        root = root.getParentFile();
                    }
                    if (root == null || !root.isDirectory()) {
                        continue;
                    }
                    String path;
                    try {
                        path = root.getCanonicalPath();
                    } catch (Exception e2) {
                        path = root.getAbsolutePath();
                    }
                    if (seen.contains(path)) {
                        continue;
                    }
                    list.add(root);
                    seen.add(path);
                }
            }
        } catch (Exception ignored) {
        }
        try {
            File storage = new File("/storage");
            File[] kids = storage.listFiles();
            if (kids != null) {
                for (File f : kids) {
                    String n = f.getName();
                    if (!f.isDirectory()) {
                        continue;
                    }
                    if (n.equals("emulated") || n.equals("self") || n.equals("runtime")) {
                        continue;
                    }
                    String path;
                    try {
                        path = f.getCanonicalPath();
                    } catch (Exception e2) {
                        path = f.getAbsolutePath();
                    }
                    if (seen.contains(path)) {
                        continue;
                    }
                    list.add(f);
                    seen.add(path);
                }
            }
        } catch (Exception ignored) {
        }
        dbg.append(" итог:").append(list.size());
        volumesDebug = dbg.toString();
        return list.toArray(new File[0]);
    }

    static boolean isRunning() {
        synchronized (LOCK) {
            return server != null && server.isRunning() && port > 0;
        }
    }

    static int currentPort() {
        synchronized (LOCK) {
            return server != null && server.isRunning() ? port : 0;
        }
    }

    static String webCode() {
        return webCode;
    }

    static String ensureStarted(Context ctx) {
        synchronized (LOCK) {
            File[] vols = collectVolumes(ctx);
            Diag.log(ctx, "Тома (" + vols.length + "): " + volumesDebug);
            if (vols.length == 0) {
                lastError = "Не найдена память телефона";
                Diag.log(ctx, lastError);
                return lastError;
            }
            if (server != null && server.isRunning() && port > 0) {
                server.setVolumes(vols);
                lastError = "";
                return null;
            }
            try {
                String html = loadWebHtml(ctx);
                String code = "";
                if (html != null && !html.isEmpty()) {
                    code = String.format("%06d", new SecureRandom().nextInt(1000000));
                } else {
                    Diag.log(ctx, "Не удалось загрузить web.html из APK");
                }
                PhoneServer s = new PhoneServer(Prefs.port(ctx), Prefs.token(ctx), Prefs.name(ctx), vols, QUIET,
                        html, code);
                int p = s.start();
                server = s;
                port = p;
                webCode = code;
                lastError = "";
                Diag.log(ctx, "Сервер запущен: порт " + p + ", томов " + vols.length);
                return null;
            } catch (Exception e) {
                lastError = "Не удалось запустить сервер: " + e.getMessage();
                Diag.log(ctx, "Ошибка запуска: " + e);
                return lastError;
            }
        }
    }

    static void stop() {
        synchronized (LOCK) {
            if (server != null) {
                try {
                    server.stop();
                } catch (Exception ignored) {
                }
            }
            server = null;
            port = 0;
            webCode = "";
        }
    }

    static String loadWebHtml(Context ctx) {
        InputStream in = null;
        try {
            in = ctx.getAssets().open("web.html");
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            byte[] chunk = new byte[8192];
            int n;
            while ((n = in.read(chunk)) >= 0) {
                buf.write(chunk, 0, n);
            }
            return new String(buf.toByteArray(), StandardCharsets.UTF_8);
        } catch (Exception e) {
            return null;
        } finally {
            if (in != null) {
                try {
                    in.close();
                } catch (Exception ignored) {
                }
            }
        }
    }

    static void stopAsync() {
        new Thread(new Runnable() {
            public void run() {
                stop();
            }
        }, "faylik-stop").start();
    }

    static File[] refreshVolumes(Context ctx) {
        File[] vols = collectVolumes(ctx);
        synchronized (LOCK) {
            if (server != null && server.isRunning() && vols.length > 0) {
                server.setVolumes(vols);
            }
        }
        return vols;
    }

    static String wifiIp() {
        try {
            Enumeration<NetworkInterface> nis = NetworkInterface.getNetworkInterfaces();
            while (nis != null && nis.hasMoreElements()) {
                NetworkInterface ni = nis.nextElement();
                if (!ni.isUp() || ni.isLoopback()) {
                    continue;
                }
                String name = ni.getName() == null ? "" : ni.getName().toLowerCase();
                boolean wifiLike = name.startsWith("wlan") || name.startsWith("ap")
                        || name.startsWith("swlan") || name.startsWith("wifi");
                if (!wifiLike) {
                    continue;
                }
                Enumeration<InetAddress> addrs = ni.getInetAddresses();
                while (addrs.hasMoreElements()) {
                    InetAddress a = addrs.nextElement();
                    if (a instanceof Inet4Address && !a.isLoopbackAddress() && a.isSiteLocalAddress()) {
                        return a.getHostAddress();
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return null;
    }

    static boolean announce(Context ctx) {
        String host = Prefs.pairedHost(ctx);
        int pcPort = Prefs.pairedPcPort(ctx);
        int phonePort = currentPort();
        String ip = wifiIp();
        if (host.isEmpty() || pcPort <= 0 || phonePort <= 0 || ip == null) {
            return false;
        }
        HttpURLConnection conn = null;
        try {
            String phoneUrl = "http://" + ip + ":" + phonePort;
            String body = "{\"token\":" + jsonStr(Prefs.token(ctx))
                    + ",\"url\":" + jsonStr(phoneUrl)
                    + ",\"name\":" + jsonStr(Prefs.name(ctx)) + "}";
            URL url = new URL("http://" + wrapHost(host) + ":" + pcPort + "/api/app/hello");
            conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(3000);
            conn.setReadTimeout(3000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            conn.setRequestProperty("X-Faylik", "hello");
            byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
            conn.setFixedLengthStreamingMode(bytes.length);
            OutputStream os = conn.getOutputStream();
            os.write(bytes);
            os.close();
            int status = conn.getResponseCode();
            InputStream in = status >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String response = in == null ? "" : readAll(in);
            return status == 200 && response.contains("\"ok\":true");
        } catch (Exception e) {
            return false;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private static String wrapHost(String host) {
        if (host.indexOf(':') >= 0 && !host.startsWith("[")) {
            return "[" + host + "]";
        }
        return host;
    }

    private static String readAll(InputStream in) throws Exception {
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        byte[] chunk = new byte[4096];
        int n;
        while ((n = in.read(chunk)) >= 0) {
            buf.write(chunk, 0, n);
        }
        in.close();
        return new String(buf.toByteArray(), StandardCharsets.UTF_8);
    }

    static String jsonStr(String s) {
        if (s == null) {
            return "\"\"";
        }
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"':
                    sb.append("\\\"");
                    break;
                case '\\':
                    sb.append("\\\\");
                    break;
                case '\n':
                    sb.append("\\n");
                    break;
                case '\r':
                    sb.append("\\r");
                    break;
                case '\t':
                    sb.append("\\t");
                    break;
                default:
                    if (c < 32) {
                        sb.append(String.format("\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
            }
        }
        return sb.append('"').toString();
    }
}
