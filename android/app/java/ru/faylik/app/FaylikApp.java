package ru.faylik.app;

import android.app.Application;
import android.content.Context;

public class FaylikApp extends Application {

    @Override
    public void onCreate() {
        super.onCreate();
        final Context app = getApplicationContext();
        final Thread.UncaughtExceptionHandler prev = Thread.getDefaultUncaughtExceptionHandler();
        Thread.setDefaultUncaughtExceptionHandler(new Thread.UncaughtExceptionHandler() {
            public void uncaughtException(Thread thread, Throwable ex) {
                try {
                    Diag.crash(app, ex);
                } catch (Throwable ignored) {
                }
                if (prev != null) {
                    prev.uncaughtException(thread, ex);
                }
            }
        });
        Diag.log(app, "Приложение запущено");
    }
}
