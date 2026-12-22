package ru.faylik.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

import java.security.SecureRandom;

final class Prefs {
    private static final String FILE = "faylik";
    private static final String TOKEN = "token";
    private static final String NAME = "device_name";
    private static final String PORT = "port";
    private static final String SERVER_ON = "server_enabled";
    private static final String BACKGROUND = "background_enabled";
    private static final String PAIRED_HOST = "paired_host";
    private static final String PAIRED_PORT = "paired_port";
    private static final String THEME_MODE = "theme_mode";
    static final int DEFAULT_PORT = 8788;
    static final int THEME_SYSTEM = 0;
    static final int THEME_LIGHT = 1;
    static final int THEME_DARK = 2;

    private Prefs() {
    }

    static SharedPreferences get(Context ctx) {
        return ctx.getSharedPreferences(FILE, Context.MODE_PRIVATE);
    }

    static String token(Context ctx) {
        SharedPreferences sp = get(ctx);
        String t = sp.getString(TOKEN, "");
        if (t == null || t.isEmpty()) {
            t = randomToken();
            sp.edit().putString(TOKEN, t).apply();
        }
        return t;
    }

    private static String randomToken() {
        SecureRandom rnd = new SecureRandom();
        byte[] b = new byte[16];
        rnd.nextBytes(b);
        StringBuilder sb = new StringBuilder();
        for (byte x : b) {
            sb.append(String.format("%02x", x));
        }
        return sb.toString();
    }

    static String defaultName() {
        return Build.MODEL == null || Build.MODEL.trim().isEmpty() ? "Телефон" : Build.MODEL.trim();
    }

    static String name(Context ctx) {
        String n = get(ctx).getString(NAME, "");
        if (n == null || n.trim().isEmpty()) {
            return defaultName();
        }
        return n.trim();
    }

    static boolean nameCustom(Context ctx) {
        String n = get(ctx).getString(NAME, "");
        return n != null && !n.trim().isEmpty();
    }

    static void setName(Context ctx, String value) {
        String v = value == null ? "" : value.trim();
        if (v.isEmpty() || v.equals(defaultName())) {
            get(ctx).edit().remove(NAME).apply();
        } else {
            get(ctx).edit().putString(NAME, v).apply();
        }
    }

    static int port(Context ctx) {
        int p = get(ctx).getInt(PORT, DEFAULT_PORT);
        if (p < 1024 || p > 65535) {
            p = DEFAULT_PORT;
        }
        return p;
    }

    static void setPort(Context ctx, int value) {
        get(ctx).edit().putInt(PORT, value).apply();
    }

    static boolean serverEnabled(Context ctx) {
        return get(ctx).getBoolean(SERVER_ON, true);
    }

    static void setServerEnabled(Context ctx, boolean value) {
        get(ctx).edit().putBoolean(SERVER_ON, value).apply();
    }

    static boolean backgroundEnabled(Context ctx) {
        return get(ctx).getBoolean(BACKGROUND, true);
    }

    static void setBackgroundEnabled(Context ctx, boolean value) {
        get(ctx).edit().putBoolean(BACKGROUND, value).apply();
    }

    static String pairedHost(Context ctx) {
        String h = get(ctx).getString(PAIRED_HOST, "");
        return h == null ? "" : h;
    }

    static int pairedPcPort(Context ctx) {
        return get(ctx).getInt(PAIRED_PORT, 0);
    }

    static void savePairedPc(Context ctx, String host, int port) {
        get(ctx).edit()
                .putString(PAIRED_HOST, host == null ? "" : host)
                .putInt(PAIRED_PORT, port)
                .apply();
    }

    static void clearPairedPc(Context ctx) {
        get(ctx).edit().remove(PAIRED_HOST).remove(PAIRED_PORT).apply();
    }

    static int themeMode(Context ctx) {
        int v = get(ctx).getInt(THEME_MODE, THEME_SYSTEM);
        if (v == THEME_LIGHT || v == THEME_DARK) {
            return v;
        }
        return THEME_SYSTEM;
    }

    static void setThemeMode(Context ctx, int value) {
        int v = (value == THEME_LIGHT || value == THEME_DARK) ? value : THEME_SYSTEM;
        get(ctx).edit().putInt(THEME_MODE, v).apply();
    }
}
