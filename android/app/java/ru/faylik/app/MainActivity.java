package ru.faylik.app;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.ImageFormat;
import android.graphics.Typeface;
import android.hardware.Camera;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.Settings;
import android.util.TypedValue;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.CompoundButton;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import com.google.zxing.BarcodeFormat;
import com.google.zxing.BinaryBitmap;
import com.google.zxing.DecodeHintType;
import com.google.zxing.MultiFormatReader;
import com.google.zxing.PlanarYUVLuminanceSource;
import com.google.zxing.Result;
import com.google.zxing.common.HybridBinarizer;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.EnumMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class MainActivity extends Activity {

    private static final int REQ_CAMERA = 101;
    private static final int REQ_PERM_OLD = 103;
    private static final int REQ_NOTIF = 104;

    private UiTheme.Palette pal;
    private int COLOR_TEXT;
    private int COLOR_MUTED;
    private int COLOR_ACCENT;
    private int COLOR_OK;
    private int COLOR_ERR;
    private int COLOR_BG;

    private TextView statusView;
    private TextView addrView;
    private TextView volumesView;
    private TextView webView;
    private TextView pairView;
    private TextView crashView;
    private Button permButton;
    private Button scanButton;
    private Switch serverSwitch;
    private Switch bgSwitch;
    private View contentGroup;
    private LinearLayout scannerBox;
    private TextView scannerHint;
    private SurfaceView previewView;
    private SurfaceHolder previewHolder;

    private Camera camera;
    private int previewW = 0;
    private int previewH = 0;
    private volatile boolean decoding = false;
    private volatile boolean scanActive = false;
    private long lastDecodeAt = 0;

    private Handler mainHandler;
    private Handler uiHandler;
    private Runnable uiUpdater;
    private ExecutorService decodeExecutor;
    private String lastPairError = "";
    private boolean syncingUi = false;

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density + 0.5f);
    }

    private LinearLayout.LayoutParams lpTop(int top) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = top;
        return lp;
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        UiTheme.applyTheme(this);
        pal = UiTheme.palette(this);
        COLOR_TEXT = pal.text;
        COLOR_MUTED = pal.muted;
        COLOR_ACCENT = pal.accent;
        COLOR_OK = pal.ok;
        COLOR_ERR = pal.err;
        COLOR_BG = pal.bg;
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        mainHandler = new Handler(Looper.getMainLooper());
        uiHandler = new Handler(Looper.getMainLooper());
        uiUpdater = new Runnable() {
            public void run() {
                if (uiHandler == null) {
                    return;
                }
                refreshState();
                uiHandler.postDelayed(this, 1000);
            }
        };
        decodeExecutor = Executors.newSingleThreadExecutor();
        Prefs.token(this);
        Diag.log(this, "Экран приложения открыт");
        setContentView(buildUi());
        UiTheme.applyWindow(this, pal);
        syncSwitches();
    }

    private View buildUi() {
        LinearLayout outer = new LinearLayout(this);
        outer.setOrientation(LinearLayout.VERTICAL);
        outer.setBackgroundColor(COLOR_BG);
        int pad = dp(22);
        outer.setPadding(pad, pad, pad, pad);

        contentGroup = buildContent();
        outer.addView(contentGroup, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        scannerBox = new LinearLayout(this);
        scannerBox.setOrientation(LinearLayout.VERTICAL);
        scannerBox.setVisibility(View.GONE);

        scannerHint = new TextView(this);
        scannerHint.setText("Наведите камеру на QR‑код на экране компьютера — подключение произойдёт автоматически");
        scannerHint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        scannerHint.setTextColor(COLOR_TEXT);
        scannerHint.setLineSpacing(0, 1.2f);
        scannerBox.addView(scannerHint);

        previewView = new SurfaceView(this);
        previewHolder = previewView.getHolder();
        previewHolder.addCallback(new SurfaceHolder.Callback() {
            public void surfaceCreated(SurfaceHolder holder) {
                tryOpenCamera();
            }

            public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {
            }

            public void surfaceDestroyed(SurfaceHolder holder) {
                stopCamera();
            }
        });
        LinearLayout.LayoutParams previewLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f);
        previewLp.topMargin = dp(16);
        previewLp.bottomMargin = dp(16);
        scannerBox.addView(previewView, previewLp);

        Button cancel = new Button(this);
        cancel.setText("Отмена");
        cancel.setAllCaps(false);
        cancel.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                closeScanner();
                refreshState();
            }
        });
        scannerBox.addView(cancel, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        outer.addView(scannerBox, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        return outer;
    }

    private View buildContent() {
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        scroll.addView(root, new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView title = new TextView(this);
        title.setText("faylik");
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 26);
        title.setTextColor(COLOR_TEXT);
        title.setTypeface(null, Typeface.BOLD);
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("Доступ к памяти телефона с компьютера по Wi‑Fi");
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        sub.setTextColor(COLOR_MUTED);
        root.addView(sub);

        statusView = new TextView(this);
        statusView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        statusView.setTextColor(COLOR_TEXT);
        statusView.setLineSpacing(0, 1.2f);
        root.addView(statusView, lpTop(dp(22)));

        addrView = new TextView(this);
        addrView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        addrView.setTextColor(COLOR_ACCENT);
        addrView.setTextIsSelectable(true);
        root.addView(addrView, lpTop(dp(8)));

        volumesView = new TextView(this);
        volumesView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        volumesView.setTextColor(COLOR_MUTED);
        root.addView(volumesView, lpTop(dp(6)));

        webView = new TextView(this);
        webView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        webView.setTextColor(COLOR_TEXT);
        webView.setTextIsSelectable(true);
        webView.setLineSpacing(0, 1.2f);
        root.addView(webView, lpTop(dp(8)));

        permButton = new Button(this);
        permButton.setText("Разрешить доступ к памяти");
        permButton.setAllCaps(false);
        permButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                requestStorageAccess();
            }
        });
        root.addView(permButton, lpTop(dp(16)));

        scanButton = new Button(this);
        scanButton.setText("Сканировать QR на компьютере");
        scanButton.setAllCaps(false);
        scanButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                openScanner();
            }
        });
        root.addView(scanButton, lpTop(dp(12)));

        serverSwitch = new Switch(this);
        serverSwitch.setText("Сервер включён");
        serverSwitch.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        serverSwitch.setTextColor(COLOR_TEXT);
        serverSwitch.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
            public void onCheckedChanged(CompoundButton buttonView, boolean isChecked) {
                if (syncingUi) {
                    return;
                }
                Diag.log(MainActivity.this, "Переключатель «Сервер»: " + (isChecked ? "вкл" : "выкл"));
                Prefs.setServerEnabled(MainActivity.this, isChecked);
                if (isChecked) {
                    if (!ServerCore.hasStorageAccess(MainActivity.this)) {
                        requestStorageAccess();
                    } else {
                        requestNotificationPermissionIfNeeded();
                    }
                }
                applyServerState();
                refreshState();
            }
        });
        root.addView(serverSwitch, lpTop(dp(18)));

        bgSwitch = new Switch(this);
        bgSwitch.setText("Работать в фоне (уведомление)");
        bgSwitch.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        bgSwitch.setTextColor(COLOR_TEXT);
        bgSwitch.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
            public void onCheckedChanged(CompoundButton buttonView, boolean isChecked) {
                if (syncingUi) {
                    return;
                }
                Diag.log(MainActivity.this, "Переключатель «Фон»: " + (isChecked ? "вкл" : "выкл"));
                Prefs.setBackgroundEnabled(MainActivity.this, isChecked);
                if (isChecked) {
                    requestNotificationPermissionIfNeeded();
                }
                applyServerState();
                refreshState();
            }
        });
        root.addView(bgSwitch, lpTop(dp(10)));

        Button settingsButton = new Button(this);
        settingsButton.setText("Настройки");
        settingsButton.setAllCaps(false);
        settingsButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                startActivity(new Intent(MainActivity.this, SettingsActivity.class));
            }
        });
        root.addView(settingsButton, lpTop(dp(8)));

        pairView = new TextView(this);
        pairView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        pairView.setTextColor(COLOR_TEXT);
        pairView.setLineSpacing(0, 1.2f);
        root.addView(pairView, lpTop(dp(18)));

        crashView = new TextView(this);
        crashView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        crashView.setTextColor(COLOR_ERR);
        crashView.setLineSpacing(0, 1.2f);
        crashView.setVisibility(View.GONE);
        root.addView(crashView, lpTop(dp(12)));

        TextView steps = new TextView(this);
        steps.setText("Как подключиться:\n"
                + "1. На компьютере запустите explorer.bat и откройте вкладку «Приложение» — появится QR‑код.\n"
                + "2. Здесь нажмите «Сканировать QR на компьютере» и наведите камеру на код с экрана — он считается автоматически.\n"
                + "3. После привязки папки телефона появятся в правой панели проводника.\n\n"
                + "Быстрое подключение: приложение запоминает компьютер, а компьютер — телефон. Когда сервер включён, проводник на компьютере сам подключается без QR‑кода. Переключатель «Работать в фоне» оставляет сервер включённым при свёрнутом приложении — в шторке появится уведомление с кнопкой «Остановить».\n\n"
                + "Режим только с браузером: если на компьютере нельзя ставить программы, откройте в браузере адрес из блока «Веб‑режим» выше и введите код доступа с этого экрана — файлы телефона можно скачивать, загружать и удалять прямо в браузере.\n\n"
                + "Телефон и компьютер — в одной сети Wi‑Fi.");
        steps.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        steps.setTextColor(COLOR_MUTED);
        steps.setLineSpacing(0, 1.3f);
        root.addView(steps, lpTop(dp(24)));

        return scroll;
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (pal != null && UiTheme.isDark(this) != pal.dark) {
            recreate();
            return;
        }
        syncSwitches();
        if (ServerCore.hasStorageAccess(this) && Prefs.serverEnabled(this)) {
            applyServerState();
        } else {
            refreshState();
        }
        announceAsync();
        if (uiHandler != null && uiUpdater != null) {
            uiHandler.removeCallbacks(uiUpdater);
            uiHandler.postDelayed(uiUpdater, 700);
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (uiHandler != null && uiUpdater != null) {
            uiHandler.removeCallbacks(uiUpdater);
        }
        if (scannerBox.getVisibility() == View.VISIBLE) {
            closeScanner();
        }
    }

    @Override
    protected void onStop() {
        super.onStop();
        if (!Prefs.backgroundEnabled(this)) {
            ServerCore.stopAsync();
        }
    }

    @Override
    protected void onDestroy() {
        Diag.log(this, "Экран приложения закрыт");
        if (uiHandler != null && uiUpdater != null) {
            uiHandler.removeCallbacks(uiUpdater);
        }
        closeScanner();
        if (decodeExecutor != null) {
            decodeExecutor.shutdownNow();
        }
        if (isFinishing() && !PhoneForegroundService.running) {
            ServerCore.stopAsync();
        }
        super.onDestroy();
    }

    private void syncSwitches() {
        if (serverSwitch == null || bgSwitch == null) {
            return;
        }
        syncingUi = true;
        serverSwitch.setChecked(Prefs.serverEnabled(this));
        bgSwitch.setChecked(Prefs.backgroundEnabled(this));
        syncingUi = false;
    }

    private void applyServerState() {
        boolean access = ServerCore.hasStorageAccess(this);
        boolean on = Prefs.serverEnabled(this);
        boolean bg = Prefs.backgroundEnabled(this);
        Diag.log(this, "Состояние: сервер=" + on + ", фон=" + bg + ", доступ=" + access
                + ", служба=" + PhoneForegroundService.running + ", работает=" + ServerCore.isRunning());
        if (!on || !access) {
            if (PhoneForegroundService.running) {
                PhoneForegroundService.stop(this);
            }
            ServerCore.stopAsync();
            refreshState();
            return;
        }
        if (bg) {
            if (!PhoneForegroundService.running || !ServerCore.isRunning()) {
                PhoneForegroundService.start(this, false);
            }
            refreshState();
            return;
        }
        if (PhoneForegroundService.running) {
            PhoneForegroundService.stop(this);
        }
        if (!ServerCore.isRunning()) {
            startServerAsync();
        } else {
            refreshState();
        }
    }

    private void startServerAsync() {
        refreshState();
        new Thread(new Runnable() {
            public void run() {
                final Context app = getApplicationContext();
                if (ServerCore.ensureStarted(app) == null) {
                    ServerCore.announce(app);
                }
                runOnUiThread(new Runnable() {
                    public void run() {
                        refreshState();
                    }
                });
            }
        }, "faylik-start").start();
    }

    private void announceAsync() {
        if (!ServerCore.isRunning() || Prefs.pairedHost(this).isEmpty()) {
            return;
        }
        final Context app = getApplicationContext();
        new Thread(new Runnable() {
            public void run() {
                ServerCore.announce(app);
            }
        }, "faylik-hello").start();
    }

    private void requestNotificationPermissionIfNeeded() {
        try {
            if (Build.VERSION.SDK_INT >= 33
                    && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIF);
            }
        } catch (Exception ignored) {
        }
    }

    private void requestStorageAccess() {
        try {
            if (Build.VERSION.SDK_INT >= 30) {
                Intent intent = new Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                        Uri.parse("package:" + getPackageName()));
                startActivity(intent);
            } else {
                requestPermissions(new String[]{
                        android.Manifest.permission.WRITE_EXTERNAL_STORAGE,
                        android.Manifest.permission.READ_EXTERNAL_STORAGE
                }, REQ_PERM_OLD);
            }
        } catch (Exception e) {
            try {
                if (Build.VERSION.SDK_INT >= 30) {
                    startActivity(new Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION));
                }
            } catch (Exception e2) {
                Toast.makeText(this, "Не удалось открыть настройки: " + e2.getMessage(), Toast.LENGTH_LONG).show();
            }
        }
    }

    private static String fmtBytes(long bytes) {
        if (bytes < 1024) {
            return bytes + " Б";
        }
        double v = bytes;
        String[] units = {"КБ", "МБ", "ГБ", "ТБ"};
        int u = -1;
        do {
            v /= 1024.0;
            u++;
        } while (v >= 1024.0 && u < units.length - 1);
        String pattern = v >= 100.0 ? "%.0f %s" : "%.1f %s";
        return String.format(new java.util.Locale("ru", "RU"), pattern, v, units[u]);
    }

    private void refreshState() {
        boolean access = ServerCore.hasStorageAccess(this);
        boolean serverOn = Prefs.serverEnabled(this);
        boolean running = ServerCore.isRunning();
        int port = ServerCore.currentPort();
        permButton.setVisibility(access ? View.GONE : View.VISIBLE);
        scanButton.setEnabled(access && running && port > 0);
        bgSwitch.setEnabled(serverOn && access);

        if (!access) {
            statusView.setText("Шаг 1. Разрешите приложению доступ к памяти телефона — без этого компьютер не увидит папки. Нажмите кнопку ниже и включите переключатель «Разрешить доступ ко всем файлам».");
            addrView.setText("");
            volumesView.setText("");
            webView.setText("");
        } else if (!serverOn) {
            statusView.setText("Сервер выключен. Включите переключатель «Сервер включён», чтобы компьютер снова видел память телефона.");
            addrView.setText("");
            volumesView.setText("");
            webView.setText("");
        } else if (!running) {
            statusView.setText(ServerCore.lastError.isEmpty() ? "Запускаю сервер…" : ServerCore.lastError);
            addrView.setText("");
            volumesView.setText("");
            webView.setText("");
        } else {
            statusView.setText(PhoneForegroundService.running
                    ? "Сервер работает в фоне — приложение можно свернуть, в шторке уведомление."
                    : "Сервер работает, пока приложение открыто.");
            String ip = ServerCore.wifiIp();
            addrView.setText(ip == null
                    ? "Нет подключения к Wi‑Fi — подключите телефон к той же сети, что и компьютер"
                    : "Телефон в сети: http://" + ip + ":" + port);
            File[] vols = ServerCore.refreshVolumes(this);
            StringBuilder vb = new StringBuilder("Память телефона: ");
            for (int i = 0; i < vols.length; i++) {
                if (i > 0) {
                    vb.append("; ");
                }
                String label = i == 0 ? "Внутренняя память" : "Карта памяти (" + vols[i].getName() + ")";
                long total = vols[i].getTotalSpace();
                long free = vols[i].getUsableSpace();
                if (total > 0) {
                    label += " — свободно " + fmtBytes(free) + " из " + fmtBytes(total);
                }
                vb.append(label);
            }
            if (vols.length <= 1) {
                vb.append(" · карта памяти не найдена");
                String vdbg = ServerCore.volumesDebug;
                if (vdbg != null && !vdbg.isEmpty()) {
                    vb.append("\nТома: ").append(vdbg);
                }
            }
            volumesView.setText(vb.toString());
            String code = ServerCore.webCode();
            if (ip == null) {
                webView.setText("Веб‑режим (только браузер на ПК): подключите телефон к Wi‑Fi");
            } else if (code.isEmpty()) {
                webView.setText("Веб‑режим: http://" + ip + ":" + port);
            } else {
                webView.setText("Веб‑режим (только браузер на ПК):\nhttp://" + ip + ":" + port
                        + "\nКод доступа: " + code);
            }
        }

        String host = Prefs.pairedHost(this);
        int pcPort = Prefs.pairedPcPort(this);
        if (!host.isEmpty()) {
            String label = pcPort > 0 ? host + ":" + pcPort : host;
            pairView.setText("Компьютер: " + label + " — привязка сохранена.\nОткройте проводник на компьютере: телефон подключится сам без QR‑кода.");
            pairView.setTextColor(COLOR_OK);
        } else if (!lastPairError.isEmpty()) {
            pairView.setText("Не удалось подключиться: " + lastPairError);
            pairView.setTextColor(COLOR_ERR);
        } else if (access) {
            pairView.setText("Ещё не подключено. Нажмите «Сканировать QR на компьютере».");
            pairView.setTextColor(COLOR_TEXT);
        } else {
            pairView.setText("");
        }

        String crashText = Diag.readCrash(this);
        if (!crashText.isEmpty()) {
            crashView.setText("Прошлый запуск завершился ошибкой. Откройте «Настройки» → «Диагностика» и покажите текст ошибки разработчику.");
            crashView.setVisibility(View.VISIBLE);
        } else {
            crashView.setVisibility(View.GONE);
        }
    }

    private void openScanner() {
        if (!ServerCore.hasStorageAccess(this) || !ServerCore.isRunning()) {
            Toast.makeText(this, "Сначала разрешите доступ к памяти и включите сервер", Toast.LENGTH_SHORT).show();
            return;
        }
        if (ServerCore.wifiIp() == null) {
            lastPairError = "подключите телефон к Wi‑Fi той же сети, что и компьютер";
            refreshState();
            return;
        }
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.CAMERA}, REQ_CAMERA);
            return;
        }
        lastPairError = "";
        scanActive = true;
        decoding = false;
        lastDecodeAt = 0;
        scannerHint.setText("Наведите камеру на QR‑код на экране компьютера — подключение произойдёт автоматически");
        scannerHint.setTextColor(COLOR_TEXT);
        contentGroup.setVisibility(View.GONE);
        scannerBox.setVisibility(View.VISIBLE);
        previewView.post(new Runnable() {
            public void run() {
                tryOpenCamera();
            }
        });
    }

    private void closeScanner() {
        scanActive = false;
        stopCamera();
        if (scannerBox != null) {
            scannerBox.setVisibility(View.GONE);
        }
        if (contentGroup != null) {
            contentGroup.setVisibility(View.VISIBLE);
        }
    }

    private void stopCamera() {
        Camera cam = camera;
        camera = null;
        decoding = false;
        if (cam != null) {
            try {
                cam.setPreviewCallbackWithBuffer(null);
            } catch (Throwable ignored) {
            }
            try {
                cam.stopPreview();
            } catch (Throwable ignored) {
            }
            try {
                cam.release();
            } catch (Throwable ignored) {
            }
        }
    }

    private void tryOpenCamera() {
        if (!scanActive || camera != null) {
            return;
        }
        if (previewHolder == null || !previewHolder.getSurface().isValid()) {
            return;
        }
        try {
            int camId = 0;
            Camera.CameraInfo info = new Camera.CameraInfo();
            int count = Camera.getNumberOfCameras();
            for (int i = 0; i < count; i++) {
                Camera.getCameraInfo(i, info);
                if (info.facing == Camera.CameraInfo.CAMERA_FACING_BACK) {
                    camId = i;
                    break;
                }
            }
            Camera cam = Camera.open(camId);
            Camera.Parameters params = cam.getParameters();
            List<Camera.Size> sizes = params.getSupportedPreviewSizes();
            Camera.Size best = null;
            if (sizes != null) {
                for (Camera.Size s : sizes) {
                    if (s.width <= 1280 && s.width >= 640 && s.width > s.height) {
                        if (best == null || s.width > best.width) {
                            best = s;
                        }
                    }
                }
                if (best == null) {
                    for (Camera.Size s : sizes) {
                        if (s.width > s.height) {
                            best = s;
                            break;
                        }
                    }
                }
                if (best == null) {
                    best = sizes.get(0);
                }
            }
            if (best != null) {
                previewW = best.width;
                previewH = best.height;
                params.setPreviewSize(previewW, previewH);
            }
            List<String> focusModes = params.getSupportedFocusModes();
            if (focusModes != null) {
                if (focusModes.contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE)) {
                    params.setFocusMode(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE);
                } else if (focusModes.contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO)) {
                    params.setFocusMode(Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO);
                } else if (focusModes.contains(Camera.Parameters.FOCUS_MODE_AUTO)) {
                    params.setFocusMode(Camera.Parameters.FOCUS_MODE_AUTO);
                }
            }
            try {
                params.setPreviewFormat(ImageFormat.NV21);
            } catch (Exception ignored) {
            }
            cam.setParameters(params);
            cam.setDisplayOrientation(90);
            cam.setPreviewDisplay(previewHolder);
            int bufSize = previewW * previewH * 3 / 2;
            cam.addCallbackBuffer(new byte[bufSize]);
            cam.setPreviewCallbackWithBuffer(new Camera.PreviewCallback() {
                public void onPreviewFrame(byte[] data, Camera c) {
                    try {
                        if (data == null) {
                            return;
                        }
                        if (decoding || !scanActive) {
                            try {
                                c.addCallbackBuffer(data);
                            } catch (Throwable ignored) {
                            }
                            return;
                        }
                        decoding = true;
                        final byte[] frame = data;
                        final int w = previewW;
                        final int h = previewH;
                        try {
                            decodeExecutor.execute(new Runnable() {
                                public void run() {
                                    decodeFrame(frame, w, h);
                                }
                            });
                        } catch (Throwable e) {
                            decoding = false;
                        }
                    } catch (Throwable ignored) {
                    }
                }
            });
            camera = cam;
            cam.startPreview();
        } catch (Throwable e) {
            stopCamera();
            scannerHint.setText("Не удалось открыть камеру: " + e);
            scannerHint.setTextColor(COLOR_ERR);
        }
    }

    private void decodeFrame(byte[] data, int w, int h) {
        try {
            long now = SystemClock.elapsedRealtime();
            if (now - lastDecodeAt < 120) {
                finishFrame(data);
                return;
            }
            lastDecodeAt = now;
            PlanarYUVLuminanceSource source = new PlanarYUVLuminanceSource(data, w, h, 0, 0, w, h, false);
            BinaryBitmap bitmap = new BinaryBitmap(new HybridBinarizer(source));
            Map<DecodeHintType, Object> hints = new EnumMap<DecodeHintType, Object>(DecodeHintType.class);
            hints.put(DecodeHintType.TRY_HARDER, Boolean.TRUE);
            hints.put(DecodeHintType.POSSIBLE_FORMATS, Collections.singletonList(BarcodeFormat.QR_CODE));
            Result result = new MultiFormatReader().decode(bitmap, hints);
            final String text = result.getText();
            if (text != null && text.contains("/pair/")) {
                mainHandler.post(new Runnable() {
                    public void run() {
                        onQrDetected(text);
                    }
                });
                return;
            }
            finishFrame(data);
        } catch (Exception e) {
            finishFrame(data);
        } catch (final Throwable t) {
            finishFrame(data);
            mainHandler.post(new Runnable() {
                public void run() {
                    if (scanActive) {
                        scannerHint.setText("Ошибка распознавания QR: " + t);
                        scannerHint.setTextColor(COLOR_ERR);
                    }
                }
            });
        }
    }

    private void finishFrame(byte[] data) {
        decoding = false;
        Camera cam = camera;
        if (cam != null && scanActive) {
            try {
                cam.addCallbackBuffer(data);
            } catch (Throwable ignored) {
            }
        }
    }

    private void onQrDetected(String text) {
        if (!scanActive) {
            return;
        }
        scanActive = false;
        stopCamera();
        scannerHint.setText("QR‑код найден, подключаюсь к компьютеру…");
        scannerHint.setTextColor(COLOR_TEXT);
        final String phoneIp = ServerCore.wifiIp();
        final int portNow = ServerCore.currentPort();
        new Thread(new Runnable() {
            public void run() {
                String pcBase = null;
                String err = null;
                try {
                    pcBase = pairWithPc(text, phoneIp, portNow);
                } catch (Throwable e) {
                    err = e.getMessage() == null ? "не удалось связаться с компьютером (" + e + ")" : e.getMessage();
                }
                final String fBase = pcBase;
                final String fErr = err;
                mainHandler.post(new Runnable() {
                    public void run() {
                        closeScanner();
                        if (fBase != null) {
                            String host = fBase;
                            try {
                                URL u = new URL(fBase);
                                host = u.getHost();
                                Prefs.savePairedPc(MainActivity.this, host, u.getPort());
                            } catch (Exception ignored) {
                            }
                            lastPairError = "";
                            Diag.log(MainActivity.this, "Привязка выполнена: " + host);
                            refreshState();
                            announceAsync();
                            Toast.makeText(MainActivity.this, "Подключено к компьютеру " + host, Toast.LENGTH_SHORT).show();
                        } else {
                            lastPairError = fErr;
                            Diag.log(MainActivity.this, "Привязка не удалась: " + fErr);
                            refreshState();
                        }
                    }
                });
            }
        }, "faylik-pair").start();
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_CAMERA) {
            if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                openScanner();
            } else {
                lastPairError = "нет разрешения на камеру — разрешите доступ к камере в настройках приложения";
                refreshState();
            }
            return;
        }
        if (requestCode == REQ_NOTIF) {
            if (ServerCore.hasStorageAccess(this) && Prefs.serverEnabled(this)) {
                applyServerState();
            }
            refreshState();
            return;
        }
        if (ServerCore.hasStorageAccess(this) && Prefs.serverEnabled(this)) {
            applyServerState();
        } else {
            refreshState();
        }
    }

    private String pairWithPc(String qrText, String phoneIp, int phonePort) throws Exception {
        if (phoneIp == null || phonePort == 0) {
            throw new Exception("нет Wi‑Fi или сервер ещё не запущен");
        }
        URL url = new URL(qrText.trim());
        String host = url.getHost();
        int port = url.getPort();
        String path = url.getPath() == null ? "" : url.getPath();
        if (!"http".equalsIgnoreCase(url.getProtocol()) || port <= 0 || !path.startsWith("/pair/")) {
            throw new Exception("это не QR‑код проводника faylik");
        }
        String code = path.substring("/pair/".length());
        int slash = code.indexOf('/');
        if (slash >= 0) {
            code = code.substring(0, slash);
        }
        if (code.isEmpty()) {
            throw new Exception("это не QR‑код проводника faylik");
        }
        String phoneUrl = "http://" + phoneIp + ":" + phonePort;
        String body = "{\"code\":" + ServerCore.jsonStr(code)
                + ",\"url\":" + ServerCore.jsonStr(phoneUrl)
                + ",\"token\":" + ServerCore.jsonStr(Prefs.token(MainActivity.this))
                + ",\"name\":" + ServerCore.jsonStr(Prefs.name(MainActivity.this)) + "}";
        HttpURLConnection conn = (HttpURLConnection) new URL("http://" + host + ":" + port + "/api/pair").openConnection();
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(8000);
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        conn.setRequestProperty("X-Faylik", "pair");
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        conn.setFixedLengthStreamingMode(bytes.length);
        OutputStream os = conn.getOutputStream();
        os.write(bytes);
        os.close();
        int status = conn.getResponseCode();
        InputStream in = status >= 400 ? conn.getErrorStream() : conn.getInputStream();
        String response = in == null ? "" : readAll(in);
        conn.disconnect();
        if (status == 200 && response.contains("\"ok\":true")) {
            return "http://" + host + ":" + port;
        }
        String error = extractError(response);
        throw new Exception(error != null ? error
                : "компьютер отклонил подключение (код " + status + "). Обновите QR‑код на компьютере и отсканируйте заново.");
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

    private static String extractError(String json) {
        Matcher m = Pattern.compile("\"error\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"").matcher(json == null ? "" : json);
        if (!m.find()) {
            return null;
        }
        String raw = m.group(1);
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < raw.length(); i++) {
            char c = raw.charAt(i);
            if (c == '\\' && i + 1 < raw.length()) {
                char n = raw.charAt(++i);
                if (n == 'n') {
                    sb.append('\n');
                } else if (n == 't') {
                    sb.append('\t');
                } else if (n == 'r') {
                    sb.append('\r');
                } else if (n == 'u' && i + 4 < raw.length()) {
                    try {
                        sb.append((char) Integer.parseInt(raw.substring(i + 1, i + 5), 16));
                        i += 4;
                    } catch (NumberFormatException e) {
                        sb.append(n);
                    }
                } else {
                    sb.append(n);
                }
            } else {
                sb.append(c);
            }
        }
        return sb.toString();
    }
}
