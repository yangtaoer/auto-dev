package com.yangtaoer.autodev.admin;

import android.Manifest;
import android.app.Activity;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ActivityNotFoundException;
import android.content.ComponentName;
import android.content.Context;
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
    private static final long CHECK_GAP = 15 * 60 * 1000L;
    private static final long BACKGROUND_INTERVAL = 2 * 60 * 60 * 1000L;
    private static final long MAX_APK_BYTES = 96L * 1024 * 1024;
    private static final ExecutorService NETWORK = Executors.newSingleThreadExecutor();
    private static final Handler MAIN = new Handler(Looper.getMainLooper());

    private MobileUpdates() {}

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

    static void check(Context context, Runnable done) {
        Context app = context.getApplicationContext();
        NETWORK.execute(new Runnable() {
            @Override
            public void run() {
                try {
                    update(app);
                } catch (Exception error) {
                    Log.i("AutoDev", "Update check deferred: " + error.getClass().getSimpleName());
                } finally {
                    if (done != null) MAIN.post(done);
                }
            }
        });
    }

    private static void update(Context context) throws Exception {
        PackageManager manager = context.getPackageManager();
        PackageInfo installed = manager.getPackageInfo(context.getPackageName(), signingFlags());
        long current = versionCode(installed);
        SharedPreferences state = preferences(context);
        long staged = state.getLong("staged_code", 0);
        File apk = updateFile(context);
        if (staged <= current && apk.isFile() && apk.delete()) {
            state.edit().remove("staged_code").remove("staged_name").remove("notified_code").apply();
            NotificationManager notifications = context.getSystemService(NotificationManager.class);
            if (notifications != null) notifications.cancel(UPDATE_ID);
        }
        if (staged > current && apk.isFile()) notifyVersion(context, state.getString("staged_name", ""), staged);

        long now = System.currentTimeMillis();
        long age = now - state.getLong("checked_at", 0);
        if (age >= 0 && age < CHECK_GAP) return;
        JSONObject response = readManifest(current);
        JSONObject release = response.optJSONObject("update");
        if (release == null) {
            state.edit().putLong("checked_at", now).apply();
            return;
        }
        long code = release.getLong("version_code");
        String version = release.getString("version");
        String path = release.getString("download_path");
        String checksum = release.getString("sha256").toLowerCase(Locale.ROOT);
        long size = release.getLong("bytes");
        if (code <= current || !version.matches("[0-9]+\\.[0-9]{1,3}-Beta\\.[0-9]{1,3}")
                || !path.equals("/official/downloads/AutoDev-" + version + "-Android-debug.apk")
                || !checksum.matches("[a-f0-9]{64}") || size < 1 || size > MAX_APK_BYTES) {
            throw new IOException("Invalid update metadata");
        }
        if (code == staged && apk.isFile() && checksum.equals(state.getString("staged_sha256", ""))) {
            state.edit().putLong("checked_at", now).apply();
            return;
        }
        File candidate = File.createTempFile("autodev-update-", ".apk", context.getFilesDir());
        try {
            download(path, candidate, size, checksum);
            PackageInfo incoming = manager.getPackageArchiveInfo(candidate.getPath(), signingFlags());
            if (!samePackage(installed, incoming) || versionCode(incoming) != code) {
                throw new IOException("Update package identity did not match");
            }
            Os.rename(candidate.getPath(), apk.getPath());
            state.edit().putLong("checked_at", now).putLong("staged_code", code)
                    .putString("staged_name", version).putString("staged_sha256", checksum).apply();
            notifyVersion(context, version, code);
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
        manager.notify(UPDATE_ID, notification.setSmallIcon(android.R.drawable.stat_sys_download_done)
                .setContentTitle("AutoDev " + version + " 可更新")
                .setContentText("安装包已校验，点击确认安装")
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
