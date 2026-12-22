package ru.faylik.app;

import android.app.Activity;
import android.content.Context;
import android.content.res.Configuration;
import android.view.View;
import android.view.Window;

final class UiTheme {

    static final class Palette {
        final boolean dark;
        final int bg;
        final int card;
        final int text;
        final int muted;
        final int accent;
        final int ok;
        final int err;

        Palette(boolean dark, int bg, int card, int text, int muted, int accent, int ok, int err) {
            this.dark = dark;
            this.bg = bg;
            this.card = card;
            this.text = text;
            this.muted = muted;
            this.accent = accent;
            this.ok = ok;
            this.err = err;
        }
    }

    private UiTheme() {
    }

    static boolean isDark(Context ctx) {
        int mode = Prefs.themeMode(ctx);
        if (mode == Prefs.THEME_LIGHT) {
            return false;
        }
        if (mode == Prefs.THEME_DARK) {
            return true;
        }
        int ui = ctx.getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK;
        return ui == Configuration.UI_MODE_NIGHT_YES;
    }

    static Palette palette(Context ctx) {
        if (isDark(ctx)) {
            return new Palette(true, 0xFF15161A, 0xFF1E2026, 0xFFECEBE7, 0xFF98968F,
                    0xFF5B8DF5, 0xFF4ADE80, 0xFFF87171);
        }
        return new Palette(false, 0xFFF4F2ED, 0xFFFFFFFF, 0xFF1B1A17, 0xFF77736A,
                0xFF2563EB, 0xFF15803D, 0xFFB91C1C);
    }

    static void applyTheme(Activity activity) {
        activity.setTheme(isDark(activity) ? R.style.AppThemeDark : R.style.AppThemeLight);
    }

    static void applyWindow(Activity activity, Palette p) {
        Window w = activity.getWindow();
        w.setStatusBarColor(p.bg);
        w.setNavigationBarColor(p.bg);
        View decor = w.getDecorView();
        int flags = decor.getSystemUiVisibility();
        int lightFlags = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
        if (p.dark) {
            flags &= ~lightFlags;
        } else {
            flags |= lightFlags;
        }
        decor.setSystemUiVisibility(flags);
    }
}
