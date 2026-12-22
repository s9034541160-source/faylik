package ru.faylik.app;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URLDecoder;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

public class PhoneServer {

    public interface Logger {
        void log(String message);
    }

    private static class UserFault extends Exception {
        UserFault(String message) {
            super(message);
        }
    }

    private static final int BLOCK = 256 * 1024;
    private static final int MAX_LINE = 64 * 1024;
    private static final ThreadLocal<Boolean> KEEP_ALIVE = new ThreadLocal<Boolean>();

    private final int preferredPort;
    private final String token;
    private final String deviceName;
    private volatile File[] volumes;
    private final Logger logger;
    private final String webHtml;
    private final String webCode;
    private final Map<String, long[]> webFails = new HashMap<String, long[]>();
    private final ExecutorService pool = Executors.newCachedThreadPool();
    private volatile boolean running = false;
    private ServerSocket serverSocket;
    private int port = 0;

    public PhoneServer(int preferredPort, String token, String deviceName, File[] volumes, Logger logger) {
        this(preferredPort, token, deviceName, volumes, logger, null, "");
    }

    public PhoneServer(int preferredPort, String token, String deviceName, File[] volumes, Logger logger,
                       String webHtml, String webCode) {
        this.preferredPort = preferredPort;
        this.token = token == null ? "" : token;
        this.deviceName = deviceName == null || deviceName.isEmpty() ? "Телефон" : deviceName;
        this.volumes = volumes == null ? new File[0] : volumes;
        this.logger = logger;
        this.webHtml = webHtml == null ? "" : webHtml;
        this.webCode = webCode == null ? "" : webCode;
    }

    public int getPort() {
        return port;
    }

    public void setVolumes(File[] newVolumes) {
        this.volumes = newVolumes == null ? new File[0] : newVolumes;
    }

    public boolean isRunning() {
        return running;
    }

    public synchronized int start() throws IOException {
        if (running) {
            return port;
        }
        IOException last = null;
        for (int p = preferredPort; p < preferredPort + 20; p++) {
            try {
                ServerSocket ss = new ServerSocket();
                ss.setReuseAddress(true);
                ss.bind(new InetSocketAddress("0.0.0.0", p));
                serverSocket = ss;
                port = p;
                running = true;
                break;
            } catch (IOException e) {
                last = e;
            }
        }
        if (!running) {
            throw last != null ? last : new IOException("Нет свободного порта");
        }
        Thread t = new Thread(new Runnable() {
            public void run() {
                acceptLoop();
            }
        }, "faylik-accept");
        t.setDaemon(true);
        t.start();
        log("server started on port " + port);
        return port;
    }

    public synchronized void stop() {
        running = false;
        try {
            if (serverSocket != null) {
                serverSocket.close();
            }
        } catch (IOException ignored) {
        }
        pool.shutdownNow();
    }

    private void log(String message) {
        if (logger != null) {
            logger.log(message);
        }
    }

    private void acceptLoop() {
        while (running) {
            try {
                final Socket socket = serverSocket.accept();
                try {
                    pool.execute(new Runnable() {
                        public void run() {
                            handle(socket);
                        }
                    });
                } catch (RuntimeException rejected) {
                    try {
                        socket.close();
                    } catch (IOException ignored) {
                    }
                }
            } catch (IOException e) {
                if (!running) {
                    break;
                }
            }
        }
    }

    private void handle(Socket socket) {
        try {
            socket.setSoTimeout(60000);
            try {
                socket.setTcpNoDelay(true);
            } catch (Exception ignored) {
            }
            InputStream in = new BufferedInputStream(socket.getInputStream(), 64 * 1024);
            OutputStream out = new BufferedOutputStream(socket.getOutputStream(), 64 * 1024);
            boolean keepGoing = true;
            int served = 0;
            while (keepGoing && served < 1000) {
                String requestLine = readLine(in);
                if (requestLine == null) {
                    break;
                }
                if (requestLine.isEmpty()) {
                    continue;
                }
                served++;
                keepGoing = handleOne(requestLine, in, out, socket);
                out.flush();
            }
        } catch (java.net.SocketTimeoutException ignored) {
        } catch (Exception e) {
            log("handler error: " + e);
        } finally {
            try {
                socket.close();
            } catch (IOException ignored) {
            }
        }
    }

    private boolean handleOne(String requestLine, InputStream in, OutputStream out, Socket socket) throws IOException {
        boolean keep = false;
        try {
            String[] parts = requestLine.split(" ");
            if (parts.length < 2) {
                KEEP_ALIVE.set(Boolean.FALSE);
                sendJson(out, 400, "Bad Request", errorJson("Некорректный запрос"));
                return false;
            }
            String method = parts[0];
            String target = parts[1];
            Map<String, String> headers = new HashMap<String, String>();
            String line;
            while ((line = readLine(in)) != null && !line.isEmpty()) {
                int idx = line.indexOf(':');
                if (idx > 0) {
                    headers.put(line.substring(0, idx).trim().toLowerCase(Locale.ROOT), line.substring(idx + 1).trim());
                }
            }
            String rawPath = target;
            String rawQuery = "";
            int q = target.indexOf('?');
            if (q >= 0) {
                rawPath = target.substring(0, q);
                rawQuery = target.substring(q + 1);
            }
            Map<String, List<String>> query = parseQuery(rawQuery);
            String connHdr = headers.get("connection");
            String connLower = connHdr == null ? "" : connHdr.toLowerCase(Locale.ROOT);
            boolean http11 = parts.length >= 3 && parts[2].toUpperCase(Locale.ROOT).startsWith("HTTP/1.1");
            boolean clientKeep = http11 ? !connLower.contains("close") : connLower.contains("keep-alive");
            long bodyLen = 0;
            String cl = headers.get("content-length");
            if (cl != null) {
                try {
                    bodyLen = Long.parseLong(cl.trim());
                } catch (NumberFormatException e) {
                    bodyLen = -1;
                }
            }
            keep = clientKeep && !rawPath.equals("/api/upload") && !rawPath.equals("/api/zip") && bodyLen == 0;
            KEEP_ALIVE.set(Boolean.valueOf(keep));
            String remote = socket.getInetAddress() == null ? "" : socket.getInetAddress().getHostAddress();
            if (method.equals("GET") && rawPath.equals("/favicon.ico")) {
                String head = "HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n" + connHeader() + "\r\n";
                out.write(head.getBytes(StandardCharsets.ISO_8859_1));
                return keep;
            }
            if (method.equals("GET") && (rawPath.equals("/") || rawPath.equals("/index.html") || rawPath.equals("/w"))) {
                serveWeb(out);
                return keep;
            }
            if (method.equals("POST") && rawPath.equals("/api/web/auth")) {
                handleWebAuth(first(query, "code"), remote, out);
                return keep;
            }
            String given = first(query, "token");
            if (given == null) {
                given = headers.get("x-token");
            }
            if (!tokenOk(given)) {
                sendJson(out, 403, "Forbidden", errorJson("Нет доступа"));
                return keep;
            }
            try {
                route(method, rawPath, query, headers, in, out);
            } catch (UserFault fault) {
                sendJson(out, 400, "Bad Request", errorJson(fault.getMessage()));
            }
            return keep;
        } finally {
            KEEP_ALIVE.remove();
        }
    }

    private static String connHeader() {
        Boolean k = KEEP_ALIVE.get();
        if (k != null && k.booleanValue()) {
            return "Connection: keep-alive\r\n";
        }
        return "Connection: close\r\n";
    }

    private void serveWeb(OutputStream out) throws IOException {
        if (webHtml.isEmpty()) {
            sendJson(out, 404, "Not Found", errorJson("Веб-режим недоступен"));
            return;
        }
        byte[] body = webHtml.getBytes(StandardCharsets.UTF_8);
        String head = "HTTP/1.1 200 OK\r\n"
                + "Content-Type: text/html; charset=utf-8\r\n"
                + "Content-Length: " + body.length + "\r\n"
                + "Cache-Control: no-store\r\n"
                + "X-Content-Type-Options: nosniff\r\n"
                + "X-Frame-Options: DENY\r\n"
                + "Referrer-Policy: no-referrer\r\n"
                + connHeader() + "\r\n";
        out.write(head.getBytes(StandardCharsets.ISO_8859_1));
        out.write(body);
        out.flush();
    }

    private void handleWebAuth(String code, String ip, OutputStream out) throws IOException {
        if (webHtml.isEmpty() || webCode.isEmpty()) {
            sendJson(out, 404, "Not Found", errorJson("Веб-режим недоступен"));
            return;
        }
        long now = System.currentTimeMillis();
        synchronized (webFails) {
            long[] rec = webFails.get(ip);
            if (rec != null && rec[1] > now) {
                long wait = (rec[1] - now) / 1000L + 1;
                sendJson(out, 429, "Too Many Requests", errorJson("Слишком много попыток. Подождите " + wait + " с."));
                return;
            }
        }
        String given = code == null ? "" : code.trim();
        boolean ok = MessageDigest.isEqual(webCode.getBytes(StandardCharsets.UTF_8), given.getBytes(StandardCharsets.UTF_8));
        if (!ok) {
            synchronized (webFails) {
                long[] rec = webFails.get(ip);
                if (rec == null || now - rec[2] > 10 * 60 * 1000L) {
                    rec = new long[]{0L, 0L, now};
                }
                rec[0]++;
                rec[2] = now;
                if (rec[0] >= 5) {
                    rec[1] = now + 60000L;
                    rec[0] = 0L;
                }
                webFails.put(ip, rec);
            }
            sendJson(out, 403, "Forbidden", errorJson("Неверный код доступа"));
            return;
        }
        synchronized (webFails) {
            webFails.remove(ip);
        }
        sendJson(out, 200, "OK", "{\"ok\":true,\"token\":" + jstr(token) + ",\"name\":" + jstr(deviceName) + "}");
    }

    private void route(String method, String path, Map<String, List<String>> query,
                       Map<String, String> headers, InputStream in, OutputStream out)
            throws IOException, UserFault {
        if (path.equals("/api/info")) {
            sendJson(out, 200, "OK", "{\"ok\":true,\"name\":" + jstr(deviceName)
                    + ",\"root\":\"@root\",\"version\":1}");
            return;
        }
        if (path.equals("/api/list")) {
            String p = first(query, "path");
            handleList(p == null || p.isEmpty() ? "@root" : p, out);
            return;
        }
        if (path.equals("/api/mkdir")) {
            handleMkdir(first(query, "path"), first(query, "name"), out);
            return;
        }
        if (path.equals("/api/rename")) {
            handleRename(first(query, "path"), first(query, "new_name"), out);
            return;
        }
        if (path.equals("/api/delete")) {
            handleDelete(query.get("path"), out);
            return;
        }
        if (path.equals("/api/move")) {
            handleTransfer("move", query, out);
            return;
        }
        if (path.equals("/api/copy")) {
            handleTransfer("copy", query, out);
            return;
        }
        if (path.equals("/api/upload")) {
            handleUpload(first(query, "path"), first(query, "name"), first(query, "overwrite"), headers, in, out);
            return;
        }
        if (path.equals("/api/size")) {
            handleSize(first(query, "path"), out);
            return;
        }
        if (path.equals("/api/zip")) {
            handleZip(method, query, out);
            return;
        }
        if (path.equals("/api/file")) {
            handleFile(method, first(query, "path"), out);
            return;
        }
        sendJson(out, 404, "Not Found", errorJson("Неизвестный запрос"));
    }

    private void handleList(String rawPath, OutputStream out) throws IOException, UserFault {
        if (rawPath.equals("@root")) {
            File[] vols = volumes;
            StringBuilder sb = new StringBuilder();
            sb.append("{\"ok\":true,\"path\":\"@root\",\"entries\":[");
            boolean firstEntry = true;
            for (int i = 0; i < vols.length; i++) {
                File v = vols[i];
                try {
                    String canon = v.getCanonicalPath();
                    if (!firstEntry) {
                        sb.append(',');
                    }
                    firstEntry = false;
                    String label = i == 0 ? "Внутренняя память"
                            : ("Карта памяти" + (v.getName().isEmpty() ? "" : " (" + v.getName() + ")"));
                    sb.append("{\"name\":").append(jstr(label))
                            .append(",\"path\":").append(jstr(canon))
                            .append(",\"is_dir\":true,\"size\":0,\"mtime\":").append(v.lastModified() / 1000L)
                            .append(",\"total\":").append(v.getTotalSpace())
                            .append(",\"free\":").append(v.getUsableSpace())
                            .append('}');
                } catch (IOException ignored) {
                }
            }
            sb.append("]}");
            sendJson(out, 200, "OK", sb.toString());
            return;
        }
        File dir = resolve(rawPath);
        if (!dir.isDirectory()) {
            throw new UserFault("Это не папка");
        }
        File[] list = dir.listFiles();
        List<File> items = new ArrayList<File>();
        if (list != null) {
            for (File f : list) {
                items.add(f);
            }
        }
        Collections.sort(items, new Comparator<File>() {
            public int compare(File a, File b) {
                boolean ad = a.isDirectory();
                boolean bd = b.isDirectory();
                if (ad != bd) {
                    return ad ? -1 : 1;
                }
                return a.getName().compareToIgnoreCase(b.getName());
            }
        });
        File vol = volumeOf(dir);
        long total = vol == null ? 0 : vol.getTotalSpace();
        long free = vol == null ? 0 : vol.getUsableSpace();
        StringBuilder sb = new StringBuilder();
        sb.append("{\"ok\":true,\"path\":").append(jstr(dir.getCanonicalPath()))
                .append(",\"total\":").append(total)
                .append(",\"free\":").append(free)
                .append(",\"entries\":[");
        boolean firstEntry = true;
        for (File f : items) {
            String name = f.getName();
            if (isTempName(name)) {
                continue;
            }
            boolean isDir = f.isDirectory();
            long size = isDir ? 0 : f.length();
            long mtime = f.lastModified() / 1000L;
            if (!firstEntry) {
                sb.append(',');
            }
            firstEntry = false;
            sb.append("{\"name\":").append(jstr(name))
                    .append(",\"path\":").append(jstr(f.getAbsolutePath()))
                    .append(",\"is_dir\":").append(isDir ? "true" : "false")
                    .append(",\"size\":").append(size)
                    .append(",\"mtime\":").append(mtime)
                    .append('}');
        }
        sb.append("]}");
        sendJson(out, 200, "OK", sb.toString());
    }

    private void handleSize(String rawPath, OutputStream out) throws IOException, UserFault {
        File f = resolve(rawPath);
        if (!f.exists()) {
            throw new UserFault("Не найдено");
        }
        long size = 0;
        long files = 0;
        long dirs = 0;
        if (f.isFile()) {
            size = f.length();
            files = 1;
        } else if (f.isDirectory()) {
            ArrayDeque<File> stack = new ArrayDeque<File>();
            stack.push(f);
            while (!stack.isEmpty()) {
                File cur = stack.pop();
                File[] kids = cur.listFiles();
                if (kids == null) {
                    continue;
                }
                for (File k : kids) {
                    if (isTempName(k.getName())) {
                        continue;
                    }
                    if (k.isDirectory()) {
                        dirs++;
                        stack.push(k);
                    } else if (k.isFile()) {
                        files++;
                        size += k.length();
                    }
                }
            }
        } else {
            throw new UserFault("Не найдено");
        }
        sendJson(out, 200, "OK", "{\"ok\":true,\"size\":" + size + ",\"files\":" + files + ",\"dirs\":" + dirs + "}");
    }

    private void handleZip(String method, Map<String, List<String>> query, OutputStream out)
            throws IOException, UserFault {
        List<String> paths = query.get("path");
        if (paths == null || paths.isEmpty()) {
            throw new UserFault("Ничего не выбрано");
        }
        List<File> items = new ArrayList<File>();
        for (String raw : paths) {
            File f = resolve(raw);
            if (!f.exists()) {
                throw new UserFault("Не найдено: " + f.getName());
            }
            items.add(f);
        }
        String zipName = first(query, "name");
        if (zipName == null || zipName.trim().isEmpty()) {
            if (items.size() == 1) {
                File one = items.get(0);
                zipName = one.isDirectory() ? one.getName() + ".zip" : stripZipExt(one.getName()) + ".zip";
            } else {
                zipName = "faylik-files.zip";
            }
        } else {
            zipName = cleanName(zipName);
            if (!zipName.toLowerCase(Locale.ROOT).endsWith(".zip")) {
                zipName += ".zip";
            }
        }
        String ascii = asciiFallback(zipName);
        String enc = URLEncoder.encode(zipName, "UTF-8").replace("+", "%20");
        StringBuilder head = new StringBuilder();
        head.append("HTTP/1.1 200 OK\r\n");
        head.append("Content-Type: application/zip\r\n");
        head.append("Content-Disposition: attachment; filename=\"").append(ascii)
                .append("\"; filename*=UTF-8''").append(enc).append("\r\n");
        head.append("Cache-Control: no-store\r\n");
        head.append("Connection: close\r\n\r\n");
        out.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
        if (method.equals("HEAD")) {
            out.flush();
            return;
        }
        ZipOutputStream zos = new ZipOutputStream(new BufferedOutputStream(out, 64 * 1024));
        byte[] buf = new byte[BLOCK];
        Set<String> used = new HashSet<String>();
        for (File f : items) {
            addZipEntry(zos, f, uniqueZipBase(used, f.getName()), buf);
        }
        zos.finish();
        zos.flush();
    }

    private static String stripZipExt(String name) {
        if (name.toLowerCase(Locale.ROOT).endsWith(".zip")) {
            return name.substring(0, name.length() - 4);
        }
        return name;
    }

    private static String uniqueZipBase(Set<String> used, String name) {
        String candidate = name;
        String stem = name;
        String ext = "";
        int dot = name.lastIndexOf('.');
        if (dot > 0) {
            stem = name.substring(0, dot);
            ext = name.substring(dot);
        }
        int i = 1;
        while (!used.add(candidate.toLowerCase(Locale.ROOT))) {
            candidate = stem + " (" + i + ")" + ext;
            i++;
        }
        return candidate;
    }

    private static void addZipEntry(ZipOutputStream zos, File f, String entryPath, byte[] buf) throws IOException {
        if (f.isDirectory()) {
            zos.putNextEntry(new ZipEntry(entryPath + "/"));
            zos.closeEntry();
            File[] kids = f.listFiles();
            if (kids == null) {
                return;
            }
            List<File> sorted = new ArrayList<File>();
            for (File k : kids) {
                if (!isTempName(k.getName())) {
                    sorted.add(k);
                }
            }
            Collections.sort(sorted, new Comparator<File>() {
                public int compare(File a, File b) {
                    return a.getName().compareToIgnoreCase(b.getName());
                }
            });
            for (File k : sorted) {
                addZipEntry(zos, k, entryPath + "/" + k.getName(), buf);
            }
        } else if (f.isFile()) {
            ZipEntry entry = new ZipEntry(entryPath);
            entry.setTime(f.lastModified());
            zos.putNextEntry(entry);
            InputStream fin = new BufferedInputStream(new FileInputStream(f));
            try {
                int n;
                while ((n = fin.read(buf)) >= 0) {
                    zos.write(buf, 0, n);
                }
            } finally {
                fin.close();
            }
            zos.closeEntry();
        }
    }

    private void handleMkdir(String rawPath, String name, OutputStream out) throws IOException, UserFault {
        File dir = resolve(rawPath);
        if (!dir.isDirectory()) {
            throw new UserFault("Папка недоступна");
        }
        String safe = cleanName(name);
        File target = new File(dir, safe);
        if (target.exists()) {
            throw new UserFault("Уже существует");
        }
        if (!target.mkdir()) {
            throw new UserFault("Не удалось создать папку");
        }
        sendJson(out, 200, "OK", "{\"ok\":true,\"path\":" + jstr(target.getAbsolutePath()) + "}");
    }

    private void handleRename(String rawPath, String newName, OutputStream out) throws IOException, UserFault {
        File src = resolve(rawPath);
        if (!src.exists()) {
            throw new UserFault("Не найдено");
        }
        if (isVolumeRoot(src)) {
            throw new UserFault("Нельзя переименовать корень памяти");
        }
        String safe = cleanName(newName);
        File target = new File(src.getParentFile(), safe);
        if (target.getAbsolutePath().equals(src.getAbsolutePath())) {
            sendJson(out, 200, "OK", "{\"ok\":true}");
            return;
        }
        if (target.exists()) {
            throw new UserFault("Уже существует");
        }
        if (!src.renameTo(target)) {
            throw new UserFault("Не удалось переименовать");
        }
        sendJson(out, 200, "OK", "{\"ok\":true}");
    }

    private void handleDelete(List<String> paths, OutputStream out) throws IOException, UserFault {
        if (paths == null || paths.isEmpty()) {
            throw new UserFault("Ничего не выбрано");
        }
        int deleted = 0;
        for (String p : paths) {
            File f = resolve(p);
            if (isVolumeRoot(f)) {
                throw new UserFault("Нельзя удалить корень памяти");
            }
            if (!f.exists()) {
                continue;
            }
            if (!deleteRecursive(f)) {
                throw new UserFault("Не удалось удалить: " + f.getName());
            }
            deleted++;
        }
        sendJson(out, 200, "OK", "{\"ok\":true,\"deleted\":" + deleted + "}");
    }

    private void handleUpload(String rawPath, String name, String overwrite, Map<String, String> headers,
                              InputStream in, OutputStream out) throws IOException, UserFault {
        String cl = headers.get("content-length");
        if (cl == null) {
            throw new UserFault("Не передан размер файла");
        }
        long length;
        try {
            length = Long.parseLong(cl.trim());
        } catch (NumberFormatException e) {
            throw new UserFault("Некорректный размер файла");
        }
        if (length < 0) {
            throw new UserFault("Некорректный размер файла");
        }
        File dir = resolve(rawPath);
        if (!dir.isDirectory()) {
            throw new UserFault("Папка недоступна");
        }
        String safe = cleanName(name);
        boolean over = "1".equals(overwrite) || "true".equalsIgnoreCase(overwrite);
        if (over) {
            File existing = new File(dir, safe);
            if (existing.isDirectory()) {
                throw new UserFault("На телефоне уже есть папка с таким именем: " + safe);
            }
        }
        File tmp = new File(dir, "." + UUID.randomUUID().toString().replace("-", "") + ".part");
        long received = 0;
        OutputStream fout = null;
        boolean ok = false;
        try {
            fout = new BufferedOutputStream(new FileOutputStream(tmp));
            byte[] buf = new byte[BLOCK];
            while (received < length) {
                int toRead = (int) Math.min((long) BLOCK, length - received);
                int n = in.read(buf, 0, toRead);
                if (n < 0) {
                    break;
                }
                fout.write(buf, 0, n);
                received += n;
            }
            fout.flush();
            fout.close();
            fout = null;
            if (received != length) {
                throw new UserFault("Передача прервалась, файл не сохранён");
            }
            File target;
            boolean moved;
            if (over) {
                target = new File(dir, safe);
                moved = tmp.renameTo(target);
                if (!moved && target.exists()) {
                    target.delete();
                    moved = tmp.renameTo(target);
                }
            } else {
                target = uniqueFile(dir, safe);
                moved = tmp.renameTo(target);
            }
            if (!moved) {
                throw new UserFault("Не удалось сохранить файл");
            }
            ok = true;
            sendJson(out, 200, "OK", "{\"ok\":true,\"name\":" + jstr(target.getName()) + ",\"size\":" + length + "}");
        } finally {
            if (fout != null) {
                try {
                    fout.close();
                } catch (IOException ignored) {
                }
            }
            if (!ok) {
                try {
                    tmp.delete();
                } catch (Exception ignored) {
                }
            }
        }
    }

    private void handleFile(String method, String rawPath, OutputStream out) throws IOException, UserFault {
        File f = resolve(rawPath);
        if (!f.isFile()) {
            throw new UserFault("Файл не найден");
        }
        long size = f.length();
        String ascii = asciiFallback(f.getName());
        String enc = URLEncoder.encode(f.getName(), "UTF-8").replace("+", "%20");
        StringBuilder head = new StringBuilder();
        head.append("HTTP/1.1 200 OK\r\n");
        head.append("Content-Type: application/octet-stream\r\n");
        head.append("Content-Length: ").append(size).append("\r\n");
        head.append("Content-Disposition: attachment; filename=\"").append(ascii)
                .append("\"; filename*=UTF-8''").append(enc).append("\r\n");
        head.append("Cache-Control: no-store\r\n");
        head.append(connHeader()).append("\r\n");
        out.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
        if (method.equals("HEAD")) {
            out.flush();
            return;
        }
        InputStream fin = new BufferedInputStream(new FileInputStream(f));
        try {
            byte[] buf = new byte[BLOCK];
            int n;
            while ((n = fin.read(buf)) >= 0) {
                out.write(buf, 0, n);
            }
            out.flush();
        } finally {
            fin.close();
        }
    }

    private void handleTransfer(String op, Map<String, List<String>> query, OutputStream out)
            throws IOException, UserFault {
        List<String> paths = query.get("path");
        String destRaw = first(query, "dest_dir");
        if (paths == null || paths.isEmpty()) {
            throw new UserFault("Ничего не выбрано");
        }
        if (destRaw == null || destRaw.isEmpty()) {
            throw new UserFault("Не указана папка назначения");
        }
        File destDir = resolve(destRaw);
        if (!destDir.isDirectory()) {
            throw new UserFault("Папка назначения недоступна");
        }
        String destCanon = destDir.getCanonicalPath();
        int processed = 0;
        for (String raw : paths) {
            File src = resolve(raw);
            if (!src.exists()) {
                throw new UserFault("Не найдено: " + src.getName());
            }
            if (isVolumeRoot(src)) {
                throw new UserFault("Нельзя перенести корень памяти");
            }
            File parent = src.getParentFile();
            if (parent != null && parent.getCanonicalPath().equals(destCanon)) {
                continue;
            }
            String srcCanon = src.getCanonicalPath();
            if (src.isDirectory() && (destCanon.equals(srcCanon) || destCanon.startsWith(srcCanon + File.separator))) {
                throw new UserFault("Нельзя скопировать папку внутрь себя: " + src.getName());
            }
            File target = uniqueFile(destDir, src.getName());
            if (op.equals("move")) {
                if (!src.renameTo(target)) {
                    throw new UserFault("Не удалось переместить: " + src.getName());
                }
            } else {
                if (!copyRecursive(src, target)) {
                    throw new UserFault("Не удалось скопировать: " + src.getName());
                }
            }
            processed++;
        }
        sendJson(out, 200, "OK", "{\"ok\":true,\"processed\":" + processed + "}");
    }

    private static boolean copyRecursive(File src, File dst) {
        if (src.isDirectory()) {
            if (!dst.exists() && !dst.mkdirs()) {
                return false;
            }
            File[] kids = src.listFiles();
            if (kids != null) {
                for (File k : kids) {
                    if (!copyRecursive(k, new File(dst, k.getName()))) {
                        return false;
                    }
                }
            }
            return true;
        }
        InputStream in = null;
        OutputStream fout = null;
        boolean ok = false;
        try {
            in = new BufferedInputStream(new FileInputStream(src));
            fout = new BufferedOutputStream(new FileOutputStream(dst));
            byte[] buf = new byte[BLOCK];
            int n;
            while ((n = in.read(buf)) >= 0) {
                fout.write(buf, 0, n);
            }
            fout.flush();
            ok = true;
            return true;
        } catch (IOException e) {
            return false;
        } finally {
            if (in != null) {
                try {
                    in.close();
                } catch (IOException ignored) {
                }
            }
            if (fout != null) {
                try {
                    fout.close();
                } catch (IOException ignored) {
                }
            }
            if (!ok) {
                deleteRecursive(dst);
            }
        }
    }

    private File resolve(String rawPath) throws UserFault {
        if (rawPath == null || rawPath.isEmpty()) {
            throw new UserFault("Не указан путь");
        }
        try {
            File f = new File(rawPath);
            String canon = f.getCanonicalPath();
            File[] vols = volumes;
            for (File v : vols) {
                String vc = v.getCanonicalPath();
                if (canon.equals(vc) || canon.startsWith(vc + File.separator)) {
                    return new File(canon);
                }
            }
        } catch (IOException e) {
            throw new UserFault("Некорректный путь");
        }
        throw new UserFault("Путь вне памяти телефона");
    }

    private File volumeOf(File dir) {
        try {
            String canon = dir.getCanonicalPath();
            File[] vols = volumes;
            for (File v : vols) {
                String vc = v.getCanonicalPath();
                if (canon.equals(vc) || canon.startsWith(vc + File.separator)) {
                    return v;
                }
            }
        } catch (IOException ignored) {
        }
        return null;
    }

    private boolean isVolumeRoot(File f) {
        try {
            String canon = f.getCanonicalPath();
            File[] vols = volumes;
            for (File v : vols) {
                if (canon.equals(v.getCanonicalPath())) {
                    return true;
                }
            }
        } catch (IOException ignored) {
        }
        return false;
    }

    private boolean tokenOk(String given) {
        if (given == null) {
            return false;
        }
        return MessageDigest.isEqual(token.getBytes(StandardCharsets.UTF_8), given.getBytes(StandardCharsets.UTF_8));
    }

    private static boolean isTempName(String name) {
        return name.startsWith(".") && name.endsWith(".part");
    }

    private static File uniqueFile(File dir, String name) {
        File f = new File(dir, name);
        if (!f.exists()) {
            return f;
        }
        String stem = name;
        String ext = "";
        int dot = name.lastIndexOf('.');
        if (dot > 0) {
            stem = name.substring(0, dot);
            ext = name.substring(dot);
        }
        for (int i = 1; i < 1000; i++) {
            File c = new File(dir, stem + " (" + i + ")" + ext);
            if (!c.exists()) {
                return c;
            }
        }
        return new File(dir, stem + " (" + System.currentTimeMillis() + ")" + ext);
    }

    private static boolean deleteRecursive(File f) {
        if (f.isDirectory()) {
            File[] kids = f.listFiles();
            if (kids != null) {
                for (File k : kids) {
                    if (!deleteRecursive(k)) {
                        return false;
                    }
                }
            }
        }
        return f.delete();
    }

    private static String cleanName(String raw) throws UserFault {
        String s = raw == null ? "" : raw.replace('\\', '/');
        int slash = s.lastIndexOf('/');
        if (slash >= 0) {
            s = s.substring(slash + 1);
        }
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c < 32 || c == 127) {
                continue;
            }
            if ("<>:\"|?*".indexOf(c) >= 0) {
                c = '_';
            }
            sb.append(c);
        }
        String name = sb.toString().trim();
        while (name.endsWith(".") || name.endsWith(" ")) {
            name = name.substring(0, name.length() - 1);
        }
        if (name.isEmpty() || name.equals(".") || name.equals("..")) {
            throw new UserFault("Недопустимое имя файла");
        }
        return name;
    }

    private static String first(Map<String, List<String>> query, String key) {
        List<String> list = query.get(key);
        if (list == null || list.isEmpty()) {
            return null;
        }
        return list.get(0);
    }

    private static Map<String, List<String>> parseQuery(String qs) {
        Map<String, List<String>> map = new LinkedHashMap<String, List<String>>();
        if (qs == null || qs.isEmpty()) {
            return map;
        }
        for (String pair : qs.split("&")) {
            if (pair.isEmpty()) {
                continue;
            }
            int eq = pair.indexOf('=');
            String k = eq >= 0 ? pair.substring(0, eq) : pair;
            String v = eq >= 0 ? pair.substring(eq + 1) : "";
            try {
                k = URLDecoder.decode(k, "UTF-8");
                v = URLDecoder.decode(v, "UTF-8");
            } catch (Exception e) {
                continue;
            }
            List<String> list = map.get(k);
            if (list == null) {
                list = new ArrayList<String>();
                map.put(k, list);
            }
            list.add(v);
        }
        return map;
    }

    private static String readLine(InputStream in) throws IOException {
        java.io.ByteArrayOutputStream buf = new java.io.ByteArrayOutputStream();
        boolean any = false;
        while (true) {
            int c = in.read();
            if (c < 0) {
                break;
            }
            any = true;
            if (c == '\n') {
                break;
            }
            if (c != '\r') {
                buf.write(c);
            }
            if (buf.size() > MAX_LINE) {
                throw new IOException("Слишком длинная строка запроса");
            }
        }
        if (!any) {
            return null;
        }
        return new String(buf.toByteArray(), StandardCharsets.UTF_8);
    }

    private static String errorJson(String message) {
        return "{\"ok\":false,\"error\":" + jstr(message == null ? "Ошибка" : message) + "}";
    }

    private static void sendJson(OutputStream out, int code, String status, String json) throws IOException {
        byte[] body = json.getBytes(StandardCharsets.UTF_8);
        String head = "HTTP/1.1 " + code + " " + status + "\r\n"
                + "Content-Type: application/json; charset=utf-8\r\n"
                + "Content-Length: " + body.length + "\r\n"
                + "Cache-Control: no-store\r\n"
                + connHeader() + "\r\n";
        out.write(head.getBytes(StandardCharsets.ISO_8859_1));
        out.write(body);
        out.flush();
    }

    static String jstr(String s) {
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

    private static String asciiFallback(String name) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < name.length(); i++) {
            char c = name.charAt(i);
            if (c >= 32 && c < 127 && c != '"' && c != '\\') {
                sb.append(c);
            } else {
                sb.append('_');
            }
        }
        return sb.length() == 0 ? "file" : sb.toString();
    }

    public static void main(String[] args) throws Exception {
        List<String> pos = new ArrayList<String>();
        String webFile = null;
        String webCode = "";
        for (int i = 0; i < args.length; i++) {
            if (args[i].equals("--web") && i + 1 < args.length) {
                webFile = args[++i];
            } else if (args[i].equals("--code") && i + 1 < args.length) {
                webCode = args[++i];
            } else {
                pos.add(args[i]);
            }
        }
        int port = Integer.parseInt(pos.get(0));
        String token = pos.get(1);
        String name = pos.get(2);
        File[] vols = new File[pos.size() - 3];
        for (int i = 3; i < pos.size(); i++) {
            vols[i - 3] = new File(pos.get(i));
        }
        String webHtml = null;
        if (webFile != null) {
            webHtml = new String(java.nio.file.Files.readAllBytes(new File(webFile).toPath()), StandardCharsets.UTF_8);
        }
        PhoneServer s = new PhoneServer(port, token, name, vols, new Logger() {
            public void log(String message) {
                System.out.println("[phone] " + message);
            }
        }, webHtml, webCode);
        int actual = s.start();
        System.out.println("READY " + actual);
        System.out.flush();
        Thread.sleep(Long.MAX_VALUE);
    }
}
