package ru.faylik.app;

import android.content.Context;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

final class Diag {
    private static final Object LOCK = new Object();
    private static final int MAX_LOG = 64 * 1024;

    private Diag() {
    }

    private static File logFile(Context ctx) {
        return new File(ctx.getFilesDir(), "faylik.log");
    }

    private static File crashFile(Context ctx) {
        return new File(ctx.getFilesDir(), "last-crash.txt");
    }

    static void log(Context ctx, String message) {
        if (ctx == null) {
            return;
        }
        synchronized (LOCK) {
            try {
                String ts = new SimpleDateFormat("dd.MM HH:mm:ss", Locale.US).format(new Date());
                File f = logFile(ctx);
                if (f.length() > MAX_LOG) {
                    f.delete();
                }
                FileOutputStream out = new FileOutputStream(f, true);
                try {
                    out.write((ts + " " + message + "\n").getBytes(StandardCharsets.UTF_8));
                } finally {
                    out.close();
                }
            } catch (Exception ignored) {
            }
        }
    }

    static void crash(Context ctx, Throwable t) {
        if (ctx == null || t == null) {
            return;
        }
        synchronized (LOCK) {
            try {
                StringWriter sw = new StringWriter();
                PrintWriter pw = new PrintWriter(sw);
                String ts = new SimpleDateFormat("dd.MM.yyyy HH:mm:ss", Locale.US).format(new Date());
                pw.println("Время: " + ts);
                pw.println("Устройство: " + android.os.Build.MANUFACTURER + " " + android.os.Build.MODEL
                        + ", Android " + android.os.Build.VERSION.RELEASE
                        + " (API " + android.os.Build.VERSION.SDK_INT + ")");
                t.printStackTrace(pw);
                pw.flush();
                File f = crashFile(ctx);
                FileOutputStream out = new FileOutputStream(f, false);
                try {
                    out.write(sw.toString().getBytes(StandardCharsets.UTF_8));
                } finally {
                    out.close();
                }
                log(ctx, "СБОЙ: " + t.getClass().getName() + ": " + t.getMessage());
            } catch (Exception ignored) {
            }
        }
    }

    private static String readFile(File f, int maxBytes) {
        try {
            if (!f.isFile()) {
                return "";
            }
            long len = f.length();
            if (len <= 0 || len > maxBytes) {
                return "";
            }
            FileInputStream in = new FileInputStream(f);
            try {
                ByteArrayOutputStream buf = new ByteArrayOutputStream();
                byte[] chunk = new byte[4096];
                int n;
                while ((n = in.read(chunk)) >= 0) {
                    buf.write(chunk, 0, n);
                }
                return new String(buf.toByteArray(), StandardCharsets.UTF_8);
            } finally {
                in.close();
            }
        } catch (Exception e) {
            return "";
        }
    }

    static String readCrash(Context ctx) {
        synchronized (LOCK) {
            return readFile(crashFile(ctx), 128 * 1024);
        }
    }

    static void clearCrash(Context ctx) {
        synchronized (LOCK) {
            try {
                crashFile(ctx).delete();
            } catch (Exception ignored) {
            }
        }
    }

    static String readLog(Context ctx) {
        synchronized (LOCK) {
            String text = readFile(logFile(ctx), 128 * 1024);
            if (text.length() > 6000) {
                return text.substring(text.length() - 6000);
            }
            return text;
        }
    }

    static void clearLog(Context ctx) {
        synchronized (LOCK) {
            try {
                logFile(ctx).delete();
            } catch (Exception ignored) {
            }
        }
    }
}
