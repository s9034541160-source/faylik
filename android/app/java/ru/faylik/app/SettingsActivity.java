package ru.faylik.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Bundle;
import android.provider.Settings;
import android.text.InputType;
import android.util.TypedValue;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

public class SettingsActivity extends Activity {
    private UiTheme.Palette pal;
    private int COLOR_TEXT;
    private int COLOR_MUTED;
    private int COLOR_ERR;
    private int COLOR_BG;

    private EditText nameEdit;
    private EditText portEdit;
    private TextView pcView;
    private TextView errorView;
    private TextView diagView;
    private Button forgetButton;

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
        COLOR_ERR = pal.err;
        COLOR_BG = pal.bg;
        Diag.log(this, "Экран настроек открыт");
        setContentView(buildUi());
        UiTheme.applyWindow(this, pal);
        showPc();
        refreshDiag();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (pal != null && UiTheme.isDark(this) != pal.dark) {
            recreate();
            return;
        }
        showPc();
        refreshDiag();
    }

    private View buildUi() {
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(COLOR_BG);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(22);
        root.setPadding(pad, pad, pad, pad);
        scroll.addView(root, new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView title = new TextView(this);
        title.setText("Настройки");
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 26);
        title.setTextColor(COLOR_TEXT);
        title.setTypeface(null, Typeface.BOLD);
        root.addView(title);

        TextView nameLabel = new TextView(this);
        nameLabel.setText("Имя телефона в проводнике на компьютере");
        nameLabel.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        nameLabel.setTextColor(COLOR_MUTED);
        root.addView(nameLabel, lpTop(dp(20)));

        nameEdit = new EditText(this);
        nameEdit.setSingleLine(true);
        nameEdit.setText(Prefs.name(this));
        nameEdit.setHint(Prefs.defaultName());
        nameEdit.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        nameEdit.setTextColor(COLOR_TEXT);
        root.addView(nameEdit, lpTop(dp(6)));

        TextView nameHint = new TextView(this);
        nameHint.setText("По умолчанию — модель телефона (" + Prefs.defaultName() + ").");
        nameHint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        nameHint.setTextColor(COLOR_MUTED);
        root.addView(nameHint, lpTop(dp(4)));

        TextView portLabel = new TextView(this);
        portLabel.setText("Порт сервера");
        portLabel.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        portLabel.setTextColor(COLOR_MUTED);
        root.addView(portLabel, lpTop(dp(18)));

        portEdit = new EditText(this);
        portEdit.setSingleLine(true);
        portEdit.setInputType(InputType.TYPE_CLASS_NUMBER);
        portEdit.setText(String.valueOf(Prefs.port(this)));
        portEdit.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        portEdit.setTextColor(COLOR_TEXT);
        root.addView(portEdit, lpTop(dp(6)));

        TextView portHint = new TextView(this);
        portHint.setText("От 1024 до 65535. Если порт занят, приложение возьмёт следующий свободный.");
        portHint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        portHint.setTextColor(COLOR_MUTED);
        root.addView(portHint, lpTop(dp(4)));

        errorView = new TextView(this);
        errorView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        errorView.setTextColor(COLOR_ERR);
        errorView.setVisibility(View.GONE);
        root.addView(errorView, lpTop(dp(10)));

        Button save = new Button(this);
        save.setText("Сохранить");
        save.setAllCaps(false);
        save.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                saveSettings();
            }
        });
        root.addView(save, lpTop(dp(14)));

        TextView themeTitle = new TextView(this);
        themeTitle.setText("Оформление");
        themeTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        themeTitle.setTextColor(COLOR_TEXT);
        themeTitle.setTypeface(null, Typeface.BOLD);
        root.addView(themeTitle, lpTop(dp(28)));

        final RadioGroup themeGroup = new RadioGroup(this);
        themeGroup.setOrientation(RadioGroup.VERTICAL);
        final int[] themeIds = { View.generateViewId(), View.generateViewId(), View.generateViewId() };
        final int[] themeModes = { Prefs.THEME_SYSTEM, Prefs.THEME_LIGHT, Prefs.THEME_DARK };
        String[] themeLabels = { "Как в системе", "Светлая", "Тёмная" };
        int currentTheme = Prefs.themeMode(this);
        for (int i = 0; i < themeModes.length; i++) {
            RadioButton rb = new RadioButton(this);
            rb.setId(themeIds[i]);
            rb.setText(themeLabels[i]);
            rb.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
            rb.setTextColor(COLOR_TEXT);
            themeGroup.addView(rb);
            if (themeModes[i] == currentTheme) {
                rb.setChecked(true);
            }
        }
        themeGroup.setOnCheckedChangeListener(new RadioGroup.OnCheckedChangeListener() {
            public void onCheckedChanged(RadioGroup group, int checkedId) {
                int newMode = Prefs.THEME_SYSTEM;
                for (int i = 0; i < themeIds.length; i++) {
                    if (themeIds[i] == checkedId) {
                        newMode = themeModes[i];
                    }
                }
                if (newMode == Prefs.themeMode(SettingsActivity.this)) {
                    return;
                }
                Prefs.setThemeMode(SettingsActivity.this, newMode);
                Diag.log(SettingsActivity.this, "Тема оформления: " + newMode);
                recreate();
            }
        });
        root.addView(themeGroup, lpTop(dp(4)));

        TextView pcTitle = new TextView(this);
        pcTitle.setText("Компьютер");
        pcTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        pcTitle.setTextColor(COLOR_TEXT);
        pcTitle.setTypeface(null, Typeface.BOLD);
        root.addView(pcTitle, lpTop(dp(28)));

        pcView = new TextView(this);
        pcView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        pcView.setTextColor(COLOR_TEXT);
        pcView.setLineSpacing(0, 1.2f);
        root.addView(pcView, lpTop(dp(8)));

        forgetButton = new Button(this);
        forgetButton.setText("Забыть компьютер");
        forgetButton.setAllCaps(false);
        forgetButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                confirmForget();
            }
        });
        root.addView(forgetButton, lpTop(dp(10)));

        Button sysButton = new Button(this);
        sysButton.setText("Системные настройки приложения");
        sysButton.setAllCaps(false);
        sysButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                openAppSettings();
            }
        });
        root.addView(sysButton, lpTop(dp(24)));

        TextView sysHint = new TextView(this);
        sysHint.setText("Разрешения, батарея, автозапуск — чтобы фоновый сервер не останавливался системой.");
        sysHint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        sysHint.setTextColor(COLOR_MUTED);
        root.addView(sysHint, lpTop(dp(4)));

        Button battery = new Button(this);
        battery.setText("Настройки батареи");
        battery.setAllCaps(false);
        battery.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                openBatterySettings();
            }
        });
        root.addView(battery, lpTop(dp(10)));

        TextView diagTitle = new TextView(this);
        diagTitle.setText("Диагностика");
        diagTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        diagTitle.setTextColor(COLOR_TEXT);
        diagTitle.setTypeface(null, Typeface.BOLD);
        root.addView(diagTitle, lpTop(dp(28)));

        TextView diagHint = new TextView(this);
        diagHint.setText("Если приложение закрывалось с ошибкой или карта памяти не находится — скопируйте текст ниже и покажите разработчику.");
        diagHint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        diagHint.setTextColor(COLOR_MUTED);
        root.addView(diagHint, lpTop(dp(6)));

        diagView = new TextView(this);
        diagView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        diagView.setTextColor(COLOR_MUTED);
        diagView.setTextIsSelectable(true);
        diagView.setTypeface(Typeface.MONOSPACE);
        diagView.setLineSpacing(0, 1.15f);
        root.addView(diagView, lpTop(dp(8)));

        Button diagRefresh = new Button(this);
        diagRefresh.setText("Обновить диагностику");
        diagRefresh.setAllCaps(false);
        diagRefresh.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                refreshDiag();
            }
        });
        root.addView(diagRefresh, lpTop(dp(8)));

        Button diagClear = new Button(this);
        diagClear.setText("Очистить журнал и ошибку");
        diagClear.setAllCaps(false);
        diagClear.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                Diag.clearCrash(SettingsActivity.this);
                Diag.clearLog(SettingsActivity.this);
                refreshDiag();
                Toast.makeText(SettingsActivity.this, "Диагностика очищена", Toast.LENGTH_SHORT).show();
            }
        });
        root.addView(diagClear, lpTop(dp(6)));

        Button back = new Button(this);
        back.setText("Назад");
        back.setAllCaps(false);
        back.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                finish();
            }
        });
        root.addView(back, lpTop(dp(24)));

        return scroll;
    }

    private void refreshDiag() {
        if (diagView == null) {
            return;
        }
        String crash = Diag.readCrash(this);
        String log = Diag.readLog(this);
        StringBuilder sb = new StringBuilder();
        if (!crash.isEmpty()) {
            sb.append("ПОСЛЕДНЯЯ ОШИБКА:\n").append(crash.trim()).append("\n\n");
        } else {
            sb.append("Ошибок приложения не зафиксировано.\n\n");
        }
        sb.append("ЖУРНАЛ:\n").append(log.trim().isEmpty() ? "(пусто)" : log.trim());
        diagView.setText(sb.toString());
    }

    private void showError(String text) {
        errorView.setText(text);
        errorView.setVisibility(View.VISIBLE);
    }

    private void saveSettings() {
        errorView.setVisibility(View.GONE);
        int newPort;
        try {
            newPort = Integer.parseInt(portEdit.getText().toString().trim());
        } catch (Exception e) {
            showError("Порт должен быть числом от 1024 до 65535");
            return;
        }
        if (newPort < 1024 || newPort > 65535) {
            showError("Порт должен быть числом от 1024 до 65535");
            return;
        }
        String newName = nameEdit.getText().toString().trim();
        String oldName = Prefs.name(this);
        int oldPort = Prefs.port(this);
        Prefs.setName(this, newName);
        Prefs.setPort(this, newPort);
        String effectiveName = Prefs.name(this);
        nameEdit.setText(effectiveName);
        Diag.log(this, "Настройки сохранены: порт " + newPort + ", имя " + effectiveName);
        if (!oldName.equals(effectiveName) || oldPort != newPort) {
            restartIfRunning();
        }
        Toast.makeText(this, "Сохранено", Toast.LENGTH_SHORT).show();
        refreshDiag();
    }

    private void restartIfRunning() {
        if (!ServerCore.isRunning()) {
            return;
        }
        if (PhoneForegroundService.running && Prefs.backgroundEnabled(this) && Prefs.serverEnabled(this)) {
            PhoneForegroundService.start(this, true);
            return;
        }
        final Context app = getApplicationContext();
        new Thread(new Runnable() {
            public void run() {
                ServerCore.stop();
                if (Prefs.serverEnabled(app) && ServerCore.ensureStarted(app) == null) {
                    ServerCore.announce(app);
                }
            }
        }, "faylik-restart").start();
    }

    private void showPc() {
        String host = Prefs.pairedHost(this);
        int port = Prefs.pairedPcPort(this);
        if (host.isEmpty()) {
            pcView.setText("Компьютер ещё не запомнен. Вернитесь в главное окно и отсканируйте QR‑код с экрана компьютера.");
            forgetButton.setEnabled(false);
        } else {
            String label = port > 0 ? host + ":" + port : host;
            pcView.setText("Сохранённый компьютер: " + label
                    + "\nТелефон сам сообщает ему свой адрес, когда сервер включается или меняется сеть Wi‑Fi — компьютер подключается без QR‑кода.");
            forgetButton.setEnabled(true);
        }
    }

    private void confirmForget() {
        if (Prefs.pairedHost(this).isEmpty()) {
            return;
        }
        new AlertDialog.Builder(this)
                .setTitle("Забыть компьютер?")
                .setMessage("Телефон перестанет автоматически сообщать этому компьютеру свой адрес. Для нового подключения понадобится отсканировать QR‑код.")
                .setPositiveButton("Забыть", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        Prefs.clearPairedPc(SettingsActivity.this);
                        Diag.log(SettingsActivity.this, "Компьютер забыт");
                        showPc();
                        refreshDiag();
                        Toast.makeText(SettingsActivity.this, "Компьютер забыт", Toast.LENGTH_SHORT).show();
                    }
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void openAppSettings() {
        try {
            startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.parse("package:" + getPackageName())));
        } catch (Exception e) {
            Toast.makeText(this, "Не удалось открыть настройки: " + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    private void openBatterySettings() {
        try {
            startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
        } catch (Exception e) {
            openAppSettings();
        }
    }
}
