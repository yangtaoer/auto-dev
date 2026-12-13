package com.yangtaoer.autodev.admin;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ActivityNotFoundException;
import android.content.ComponentName;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.system.Os;
import android.util.Log;
import android.widget.Toast;

import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

final class MobileUpdates {
    static final String INSTALL_ACTION = "com.yangtaoer.autodev.admin.INSTALL_VERIFIED_UPDATE";
    static final String APK_TYPE = "application/vnd.android.package-archive";
    static final int NOTIFICATIONS_REQUEST = 2102;
    static final int INSTALL_SOURCES_REQUEST = 2103;
    private static final String CHANNEL = "autodev_updates";
    private static final String ORIGIN = "https://" + MainActivity.WORKSPACE_HOST;
    private static final int UPDATE_ID = 6090;
    private static final long CHECK_GAP = 60 * 1000L;
    private static final long FOREGROUND_INTERVAL = 15 * 60 * 1000L;
    private static final long REMINDER_DELAY = 4 * 60 * 60 * 1000L;
    private static final long BACKGROUND_INTERVAL = 2 * 60 * 60 * 1000L;
    private static final long MAX_APK_BYTES = 96L * 1024 * 1024;
    private static final ExecutorService NETWORK = Executors.newSingleThreadExecutor();
    private static final Handler MAIN = new Handler(Looper.getMainLooper());

    private final Activity activity;
    private final Context app;
    private boolean foreground, checking, downloading, readyToInstall, explicitCheck;
    private long lastCheck;
    private Release available;
    private AlertDialog prompt;
    private final Runnable refresh = new Runnable() {
        @Override public void run() {
            if (foreground) resume(false);
        }
    };

    MobileUpdates(Activity activity) {
        this.activity = activity;
        this.app = activity.getApplicationContext();
    }

    private static SharedPreferences preferences(Context context) {
        return context.getSharedPreferences("autodev_updates", Context.MODE_PRIVATE);
    }

    static File updateFile(Context context) {
        return new File(context.getFilesDir(), "autodev-update.apk");
    }

    static void schedule(Context context) {
        JobScheduler scheduler = context.getSystemService(JobScheduler.class);
        if (scheduler == null || scheduler.getPendingJob(UPDATE_ID) != null) return;
        try {
            scheduler.schedule(new JobInfo.Builder(UPDATE_ID, new ComponentName(context, AppUpdateJob.class))
                    .setPersisted(true).setPeriodic(BACKGROUND_INTERVAL)
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).build());
        } catch (RuntimeException error) {
            Log.w("AutoDev", "Could not schedule the update check", error);
        }
    }

    static void requestNotifications(Activity activity) {
        if (Build.VERSION.SDK_INT < 33
                || activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
                || preferences(activity).getBoolean("notification_permission_requested", false)) return;
        preferences(activity).edit().putBoolean("notification_permission_requested", true).apply();
        activity.requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, NOTIFICATIONS_REQUEST);
    }

    private static final class Release {
        final long code;
        final String version;
        final String path;
        final long size;
        final String checksum;

        Release(JSONObject release, long current) throws Exception {
            code = release.getLong("version_code");
            version = release.getString("version");
            path = release.getString("download_path");
            checksum = release.getString("sha256").toLowerCase(Locale.ROOT);
            size = release.getLong("bytes");
            if (code <= current || !version.matches("[0-9]+\\.[0-9]{1,3}-Beta\\.[0-9]{1,3}")
                    || !path.equals("/official/downloads/AutoDev-" + version + "-Android-debug.apk")
                    || !checksum.matches("[a-f0-9]{64}") || size < 1 || size > MAX_APK_BYTES) {
                throw new IOException("Invalid update metadata");
            }
        }
    }

    private static boolean postponed(Context context, long code) {
        SharedPreferences state = preferences(context);
        long remaining = state.getLong("remind_at", 0) - System.currentTimeMillis();
        return state.getLong("later_code", 0) == code && remaining > 0 && remaining <= REMINDER_DELAY;
    }

    private static Release latest(Context context) throws Exception {
        PackageManager manager = context.getPackageManager();
        long current = versionCode(manager.getPackageInfo(context.getPackageName(), signingFlags()));
        SharedPreferences state = preferences(context);
        File apk = updateFile(context);
        if (state.getLong("staged_code", 0) <= current && apk.isFile() && apk.delete()) {
            state.edit().remove("staged_code").remove("staged_name").remove("staged_sha256").apply();
            cancelNotification(context);
        }
        JSONObject item = readManifest(current).optJSONObject("update");
        return item == null ? null : new Release(item, current);
    }

    private static void cancelNotification(Context context) {
        NotificationManager notifications = context.getSystemService(NotificationManager.class);
        if (notifications != null) notifications.cancel(UPDATE_ID);
    }

    static void check(Context context, Runnable done) {
        Context app = context.getApplicationContext();
        NETWORK.execute(new Runnable() {
            @Override public void run() {
                try {
                    Release item = latest(app);
                    if (item != null && !postponed(app, item.code)) notifyVersion(app, item.version, item.code);
                } catch (Exception error) {
                    Log.i("AutoDev", "Background update check deferred: " + error.getClass().getSimpleName());
                } finally {
                    if (done != null) MAIN.post(done);
                }
            }
        });
    }

    void resume(boolean fromNotification) {
        foreground = true;
        MAIN.removeCallbacks(refresh);
        MAIN.postDelayed(refresh, FOREGROUND_INTERVAL);
        if (readyToInstall) {
            readyToInstall = false;
            install(activity, true);
            return;
        }
        if (downloading || prompt != null) return;
        explicitCheck |= fromNotification;
        if (checking) return;
        long now = android.os.SystemClock.elapsedRealtime();
        if (!explicitCheck && lastCheck > 0 && now - lastCheck < CHECK_GAP) {
            if (available != null) offer(available);
            return;
        }
        lastCheck = now;
        available = null;
        checking = true;
        NETWORK.execute(new Runnable() {
            @Override public void run() {
                try {
                    Release item = latest(app);
                    MAIN.post(new Runnable() {
                        @Override public void run() { checked(item); }
                    });
                } catch (Exception error) {
                    MAIN.post(new Runnable() {
                        @Override public void run() {
                            checking = false;
                            lastCheck = 0;
                            if (explicitCheck && foreground) message("检查更新失败，请稍后重试");
                            explicitCheck = false;
                        }
                    });
                }
            }
        });
    }

    private void checked(Release item) {
        checking = false;
        if (activity.isDestroyed() || activity.isFinishing()) return;
        available = item;
        if (!foreground) return;
        if (item != null) offer(item);
        else {
            if (explicitCheck) message("当前已是最新版本");
            explicitCheck = false;
            requestNotifications(activity);
        }
    }

    void pause() {
        foreground = false;
        MAIN.removeCallbacks(refresh);
    }

    void close() {
        pause();
        if (prompt != null) prompt.dismiss();
    }

    private void message(String text) {
        Toast.makeText(app, text, Toast.LENGTH_SHORT).show();
    }

    private void offer(Release item) {
        available = null;
        boolean force = explicitCheck;
        explicitCheck = false;
        if (!force && postponed(app, item.code)) return;
        String current;
        try {
            current = app.getPackageManager().getPackageInfo(app.getPackageName(), 0).versionName;
        } catch (PackageManager.NameNotFoundException error) {
            return;
        }
        cancelNotification(app);
        ask(item, "发现新版本 " + item.version, "当前版本 " + current + "。是否更新到最新版本？", "立即更新");
    }

    private void ask(Release item, String title, String description, String action) {
        if (!foreground || activity.isFinishing() || activity.isDestroyed()) return;
        DialogInterface.OnClickListener choice = new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                if (which == DialogInterface.BUTTON_POSITIVE) downloadAndInstall(item);
                else remindLater(item);
            }
        };
        prompt = new AlertDialog.Builder(activity)
                .setIcon(R.drawable.autodev_icon)
                .setTitle(title)
                .setMessage(description)
                .setNegativeButton("稍后再说", choice)
                .setPositiveButton(action, choice)
                .setOnCancelListener(new DialogInterface.OnCancelListener() {
                    @Override public void onCancel(DialogInterface dialog) { remindLater(item); }
                })
                .setOnDismissListener(new DialogInterface.OnDismissListener() {
                    @Override public void onDismiss(DialogInterface dialog) {
                        if (prompt == dialog) prompt = null;
                    }
                })
                .show();
    }

    private void remindLater(Release item) {
        preferences(app).edit().putLong("later_code", item.code)
                .putLong("remind_at", System.currentTimeMillis() + REMINDER_DELAY).apply();
    }

    private void downloadAndInstall(Release item) {
        if (downloading) return;
        downloading = true;
        message("正在下载并校验更新包…");
        NETWORK.execute(new Runnable() {
            @Override public void run() {
                try {
                    stage(app, item);
                    MAIN.post(new Runnable() {
                        @Override public void run() {
                            downloading = false;
                            if (foreground && !activity.isDestroyed() && !activity.isFinishing()) install(activity, true);
                            else {
                                readyToInstall = true;
                                notifyVersion(app, item.version, item.code);
                            }
                        }
                    });
                } catch (Exception error) {
                    MAIN.post(new Runnable() {
                        @Override public void run() {
                            downloading = false;
                            lastCheck = 0;
                            ask(item, "更新未完成", "下载或校验失败，请检查网络后重试。", "重试");
                        }
                    });
                }
            }
        });
    }

    private static void stage(Context context, Release release) throws Exception {
        PackageManager manager = context.getPackageManager();
        PackageInfo installed = manager.getPackageInfo(context.getPackageName(), signingFlags());
        if (release.code <= versionCode(installed)) throw new IOException("Already updated");
        File apk = updateFile(context);
        File candidate = File.createTempFile("autodev-update-", ".apk", context.getFilesDir());
        try {
            download(release.path, candidate, release.size, release.checksum);
            PackageInfo incoming = manager.getPackageArchiveInfo(candidate.getPath(), signingFlags());
            if (!samePackage(installed, incoming) || versionCode(incoming) != release.code) {
                throw new IOException("Update package identity did not match");
            }
            Os.rename(candidate.getPath(), apk.getPath());
            preferences(context).edit().putLong("staged_code", release.code)
                    .putString("staged_name", release.version).putString("staged_sha256", release.checksum).apply();
        } finally {
            if (candidate.isFile()) candidate.delete();
        }
    }

    private static HttpURLConnection connect(String path) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) new URL(ORIGIN + path).openConnection();
        connection.setConnectTimeout(8000);
        connection.setReadTimeout(12000);
        connection.setInstanceFollowRedirects(false);
        connection.setRequestProperty("Cache-Control", "no-cache");
        return connection;
    }

    private static JSONObject readManifest(long version) throws Exception {
        HttpURLConnection connection = connect("/api/mobile/update?platform=android&version_code=" + version);
        try {
            if (connection.getResponseCode() != 200) throw new IOException("Update metadata unavailable");
            try (InputStream input = connection.getInputStream(); ByteArrayOutputStream output = new ByteArrayOutputStream()) {
                byte[] bytes = new byte[2048];
                int count;
                while ((count = input.read(bytes)) != -1) {
                    if (output.size() + count > 8192) throw new IOException("Invalid update metadata size");
                    output.write(bytes, 0, count);
                }
                return new JSONObject(output.toString(StandardCharsets.UTF_8.name()));
            }
        } finally {
            connection.disconnect();
        }
    }

    private static void download(String path, File target, long expectedSize, String expectedHash) throws Exception {
        HttpURLConnection connection = connect(path);
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        long received = 0;
        try {
            if (connection.getResponseCode() != 200) throw new IOException("Update APK unavailable");
            try (InputStream input = connection.getInputStream(); FileOutputStream output = new FileOutputStream(target)) {
                byte[] bytes = new byte[32768];
                int count;
                while ((count = input.read(bytes)) != -1) {
                    received += count;
                    if (received > expectedSize) throw new IOException("Update APK exceeds declared size");
                    digest.update(bytes, 0, count);
                    output.write(bytes, 0, count);
                }
            }
        } finally {
            connection.disconnect();
        }
        StringBuilder hash = new StringBuilder();
        for (byte item : digest.digest()) hash.append(String.format(Locale.ROOT, "%02x", item & 255));
        if (received != expectedSize || !expectedHash.contentEquals(hash)) throw new IOException("Update APK checksum failed");
    }

    private static int signingFlags() {
        return Build.VERSION.SDK_INT >= 28 ? PackageManager.GET_SIGNING_CERTIFICATES : PackageManager.GET_SIGNATURES;
    }

    private static long versionCode(PackageInfo info) {
        return Build.VERSION.SDK_INT >= 28 ? info.getLongVersionCode() : info.versionCode;
    }

    private static Signature[] signatures(PackageInfo info) {
        if (Build.VERSION.SDK_INT < 28) return info.signatures;
        return info.signingInfo == null ? null : info.signingInfo.getApkContentsSigners();
    }

    private static boolean samePackage(PackageInfo current, PackageInfo next) {
        if (next == null || !current.packageName.equals(next.packageName)) return false;
        Signature[] before = signatures(current);
        Signature[] after = signatures(next);
        return before != null && before.length > 0 && after != null
                && new HashSet<>(Arrays.asList(before)).equals(new HashSet<>(Arrays.asList(after)));
    }

    private static void notifyVersion(Context context, String version, long code) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager == null || version.isEmpty() || !manager.areNotificationsEnabled()
                || preferences(context).getLong("notified_code", 0) >= code) return;
        Notification.Builder notification;
        if (Build.VERSION.SDK_INT >= 26) {
            manager.createNotificationChannel(new NotificationChannel(CHANNEL, "AutoDev 版本更新", NotificationManager.IMPORTANCE_DEFAULT));
            if (manager.getNotificationChannel(CHANNEL).getImportance() == NotificationManager.IMPORTANCE_NONE) return;
            notification = new Notification.Builder(context, CHANNEL);
        } else {
            notification = new Notification.Builder(context);
        }
        Intent open = new Intent(context, MainActivity.class).setAction(INSTALL_ACTION)
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent intent = PendingIntent.getActivity(context, UPDATE_ID, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        manager.notify(UPDATE_ID, notification.setSmallIcon(android.R.drawable.stat_sys_download)
                .setContentTitle("AutoDev " + version + " 可更新")
                .setContentText("点击查看版本并选择是否更新")
                .setContentIntent(intent).setAutoCancel(true).build());
        preferences(context).edit().putLong("notified_code", code).apply();
    }

    static void install(Activity activity, boolean requestPermission) {
        File apk = updateFile(activity);
        try {
            PackageManager manager = activity.getPackageManager();
            PackageInfo current = manager.getPackageInfo(activity.getPackageName(), signingFlags());
            PackageInfo next = manager.getPackageArchiveInfo(apk.getPath(), signingFlags());
            if (!samePackage(current, next) || versionCode(next) <= versionCode(current)
                    || versionCode(next) != preferences(activity).getLong("staged_code", 0)) return;
            if (Build.VERSION.SDK_INT >= 26 && !manager.canRequestPackageInstalls()) {
                if (requestPermission) activity.startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + activity.getPackageName())), INSTALL_SOURCES_REQUEST);
                return;
            }
            Uri file = Uri.parse("content://" + activity.getPackageName() + ".updates/update.apk");
            activity.startActivity(new Intent(Intent.ACTION_VIEW).setDataAndType(file, APK_TYPE)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));
        } catch (ActivityNotFoundException | PackageManager.NameNotFoundException | SecurityException error) {
            Toast.makeText(activity, "暂时无法打开系统安装器", Toast.LENGTH_SHORT).show();
        }
    }
}
