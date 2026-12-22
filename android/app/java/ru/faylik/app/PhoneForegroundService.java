package ru.faylik.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.ConnectivityManager;
import android.net.Network;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;

public class PhoneForegroundService extends Service {
    public static final String ACTION_START = "ru.faylik.app.START";
    public static final String ACTION_STOP = "ru.faylik.app.STOP";
    public static final String ACTION_RESTART = "ru.faylik.app.RESTART";
    private static final String CHANNEL_ID = "faylik-server";
    private static final int NOTIF_ID = 1001;

    static volatile boolean running = false;

    private Handler mainHandler;
    private ConnectivityManager.NetworkCallback netCallback;

    public static void start(Context ctx, boolean restart) {
        try {
            Intent intent = new Intent(ctx, PhoneForegroundService.class);
            intent.setAction(restart ? ACTION_RESTART : ACTION_START);
            ctx.startForegroundService(intent);
        } catch (Throwable t) {
            Diag.log(ctx, "Не удалось запустить службу: " + t);
        }
    }

    public static void stop(Context ctx) {
        try {
            ctx.stopService(new Intent(ctx, PhoneForegroundService.class));
        } catch (Throwable t) {
            Diag.log(ctx, "Не удалось остановить службу: " + t);
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        running = true;
        mainHandler = new Handler(Looper.getMainLooper());
        Diag.log(this, "Служба создана");
        try {
            createChannel();
        } catch (Throwable t) {
            Diag.log(this, "Канал уведомлений: " + t);
        }
        try {
            registerNetwork();
        } catch (Throwable t) {
            Diag.log(this, "Сетевая слежка: " + t);
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        try {
            return handleStart(intent);
        } catch (Throwable t) {
            Diag.log(this, "Сбой onStartCommand: " + t);
            try {
                stopSelf();
            } catch (Throwable ignored) {
            }
            return START_NOT_STICKY;
        }
    }

    private int handleStart(Intent intent) {
        String action = intent == null || intent.getAction() == null ? ACTION_START : intent.getAction();
        if (ACTION_STOP.equals(action)) {
            Diag.log(this, "Служба: команда остановить");
            ServerCore.stopAsync();
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
            return START_NOT_STICKY;
        }
        startForegroundCompat();
        final boolean restart = ACTION_RESTART.equals(action);
        final Context app = getApplicationContext();
        Diag.log(this, "Служба: старт (restart=" + restart + ")");
        new Thread(new Runnable() {
            public void run() {
                try {
                    if (!Prefs.serverEnabled(app) || !Prefs.backgroundEnabled(app)) {
                        Diag.log(app, "Служба: сервер выключен в настройках — не запускаю");
                        return;
                    }
                    if (restart) {
                        ServerCore.stop();
                    }
                    if (ServerCore.ensureStarted(app) == null) {
                        ServerCore.announce(app);
                    }
                    mainHandler.post(new Runnable() {
                        public void run() {
                            updateNotification();
                        }
                    });
                } catch (Throwable t) {
                    Diag.log(app, "Служба (поток): " + t);
                }
            }
        }, "faylik-service-start").start();
        return START_STICKY;
    }

    private void startForegroundCompat() {
        try {
            Notification n = buildNotification();
            if (Build.VERSION.SDK_INT >= 34) {
                startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            } else {
                startForeground(NOTIF_ID, n);
            }
        } catch (Throwable t) {
            Diag.log(this, "startForeground: " + t);
            try {
                Notification simple = new Notification.Builder(this, CHANNEL_ID)
                        .setSmallIcon(R.drawable.ic_stat_faylik)
                        .setContentTitle("faylik — сервер включён")
                        .setContentText("Сервер работает")
                        .build();
                if (Build.VERSION.SDK_INT >= 34) {
                    startForeground(NOTIF_ID, simple, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
                } else {
                    startForeground(NOTIF_ID, simple);
                }
            } catch (Throwable t2) {
                Diag.log(this, "startForeground (упрощённое): " + t2);
                stopSelf();
            }
        }
    }

    private void createChannel() {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm == null) {
            return;
        }
        NotificationChannel ch = new NotificationChannel(CHANNEL_ID, "Сервер faylik", NotificationManager.IMPORTANCE_LOW);
        ch.setDescription("Уведомление о работе сервера faylik в фоне");
        ch.setShowBadge(false);
        nm.createNotificationChannel(ch);
    }

    private Notification buildNotification() {
        int flags = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE;
        Intent open = new Intent(this, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent content = PendingIntent.getActivity(this, 0, open, flags);
        Intent stopIntent = new Intent(this, PhoneForegroundService.class);
        stopIntent.setAction(ACTION_STOP);
        PendingIntent stop = PendingIntent.getService(this, 1, stopIntent, flags);
        int p = ServerCore.currentPort();
        String ip = ServerCore.wifiIp();
        String code = ServerCore.webCode();
        String text;
        if (p > 0 && ip != null) {
            text = "http://" + ip + ":" + p + (code.isEmpty() ? "" : " · код для браузера: " + code);
        } else if (p > 0) {
            text = "Сервер работает на порту " + p + " · нет Wi‑Fi";
        } else {
            text = "Запускаю сервер…";
        }
        Notification.Builder b = new Notification.Builder(this, CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_stat_faylik)
                .setContentTitle("faylik — сервер включён")
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setContentIntent(content)
                .setOngoing(true)
                .setShowWhen(false)
                .addAction(R.drawable.ic_stop, "Остановить", stop);
        return b.build();
    }

    private void updateNotification() {
        try {
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nm != null && running) {
                nm.notify(NOTIF_ID, buildNotification());
            }
        } catch (Throwable t) {
            Diag.log(this, "Обновление уведомления: " + t);
        }
    }

    private void registerNetwork() {
        ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        if (cm == null) {
            return;
        }
        netCallback = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onAvailable(Network network) {
                final Context app = getApplicationContext();
                new Thread(new Runnable() {
                    public void run() {
                        try {
                            if (!ServerCore.isRunning()) {
                                return;
                            }
                            ServerCore.announce(app);
                            mainHandler.post(new Runnable() {
                                public void run() {
                                    updateNotification();
                                }
                            });
                        } catch (Throwable t) {
                            Diag.log(app, "Сеть: " + t);
                        }
                    }
                }, "faylik-net").start();
            }
        };
        cm.registerDefaultNetworkCallback(netCallback);
    }

    @Override
    public void onDestroy() {
        running = false;
        Diag.log(this, "Служба остановлена");
        if (netCallback != null) {
            try {
                ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
                if (cm != null) {
                    cm.unregisterNetworkCallback(netCallback);
                }
            } catch (Throwable ignored) {
            }
            netCallback = null;
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
