package com.yangtaoer.autodev.admin;

import android.app.Activity;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.view.Gravity;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.SslErrorHandler;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;
import java.util.regex.Pattern;

public final class MainActivity extends Activity {
    static final String WORKSPACE_HOST = "auto.yangtaoer.com.cn";
    private static final String WORKSPACE_PATH = "/mobile/";
    private static final String WORKSPACE_URL = "https://" + WORKSPACE_HOST + WORKSPACE_PATH;
    private static final int OPEN_ATTACHMENT = 2101;
    private static final Pattern ATTACHMENT_PATH = Pattern.compile(
            "^/api/project-qa/conversations/[0-9a-fA-F-]{36}/assets/[0-9a-fA-F-]{36}$");

    private WebView web;
    private LinearLayout connectionPanel;
    private ProgressBar progress;
    private TextView message;
    private Button retry;
    private boolean failed;
    private ValueCallback<Uri[]> attachmentPicker;
    private DeviceSession deviceSession;

    @Override
    public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(getColor(R.color.window_background));
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.window_background));
        root.addView(web, new FrameLayout.LayoutParams(-1, -1));

        configureWebView();
        deviceSession = new DeviceSession(this, WORKSPACE_URL);
        createConnectionPanel(root);
        setContentView(root);
        deviceSession.restore(new Runnable() {
            @Override public void run() {
                if (!isDestroyed()) openWorkspace();
            }
        });
        MobileUpdates.schedule(this);
    }

    @Override
    protected void onResume() {
        super.onResume();
        MobileUpdates.check(this, null);
        acceptUpdate(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        acceptUpdate(intent);
    }

    private void acceptUpdate(Intent intent) {
        if (intent != null && MobileUpdates.INSTALL_ACTION.equals(intent.getAction())) {
            intent.setAction(null);
            MobileUpdates.install(this, true);
        }
    }

    @Override
    public void onRequestPermissionsResult(int request, String[] permissions, int[] grants) {
        super.onRequestPermissionsResult(request, permissions, grants);
        if (request == MobileUpdates.NOTIFICATIONS_REQUEST) MobileUpdates.check(this, null);
    }

    private void configureWebView() {
        WebSettings settings = web.getSettings();
        try {
            String version = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
            if (version != null) {
                settings.setUserAgentString(settings.getUserAgentString() + " AutoDevNative/" + version);
            }
        } catch (PackageManager.NameNotFoundException ignored) {
            // The workspace can still show its web version.
        }
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setGeolocationEnabled(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        web.setWebViewClient(new WorkspaceClient());
        web.setWebChromeClient(new AttachmentChooser());
        web.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String agent, String disposition, String mime, long size) {
                downloadAttachment(url, disposition, mime);
            }
        });
    }

    private void createConnectionPanel(FrameLayout root) {
        connectionPanel = new LinearLayout(this);
        connectionPanel.setOrientation(LinearLayout.VERTICAL);
        connectionPanel.setGravity(Gravity.CENTER);
        connectionPanel.setPadding(dp(24), dp(24), dp(24), dp(24));
        connectionPanel.setBackgroundColor(getColor(R.color.window_background));
        root.addView(connectionPanel, new FrameLayout.LayoutParams(-1, -1));

        ImageView icon = new ImageView(this);
        icon.setImageResource(R.drawable.autodev_icon);
        connectionPanel.addView(icon, new LinearLayout.LayoutParams(dp(64), dp(64)));

        TextView title = new TextView(this);
        title.setText(R.string.app_name);
        title.setTextSize(24);
        title.setTextColor(getColor(R.color.workspace_dark));
        title.setTypeface(null, Typeface.BOLD);
        title.setGravity(Gravity.CENTER);
        addWithGap(title, 14);

        message = new TextView(this);
        message.setTextSize(14);
        message.setTextColor(Color.rgb(78, 102, 99));
        message.setGravity(Gravity.CENTER);
        message.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        addWithGap(message, 12);

        progress = new ProgressBar(this);
        LinearLayout.LayoutParams progressLayout = new LinearLayout.LayoutParams(dp(28), dp(28));
        progressLayout.topMargin = dp(14);
        connectionPanel.addView(progress, progressLayout);

        retry = new Button(this);
        retry.setText(R.string.retry);
        retry.setTextColor(Color.WHITE);
        retry.setBackgroundTintList(ColorStateList.valueOf(Color.rgb(17, 99, 79)));
        retry.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                openWorkspace();
            }
        });
        addWithGap(retry, 10);
    }

    private void addWithGap(View view, int top) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-2, -2);
        params.topMargin = dp(top);
        connectionPanel.addView(view, params);
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void openWorkspace() {
        failed = false;
        message.setText(R.string.connecting);
        progress.setVisibility(View.VISIBLE);
        retry.setVisibility(View.GONE);
        connectionPanel.setVisibility(View.VISIBLE);
        web.loadUrl(WORKSPACE_URL);
    }

    private void showFailure(int messageId) {
        failed = true;
        message.setText(messageId);
        progress.setVisibility(View.GONE);
        retry.setVisibility(View.VISIBLE);
        connectionPanel.setVisibility(View.VISIBLE);
    }

    private static boolean isServiceOrigin(Uri uri) {
        return "https".equals(uri.getScheme())
                && WORKSPACE_HOST.equalsIgnoreCase(uri.getHost())
                && uri.getUserInfo() == null
                && (uri.getPort() == -1 || uri.getPort() == 443);
    }

    private static boolean isWorkspace(Uri uri) {
        return isServiceOrigin(uri) && WORKSPACE_PATH.equals(uri.getEncodedPath());
    }

    private void downloadAttachment(String url, String disposition, String mime) {
        Uri target = Uri.parse(url);
        String path = target.getEncodedPath();
        if (!isServiceOrigin(target) || path == null || !ATTACHMENT_PATH.matcher(path).matches()
                || !"1".equals(target.getQueryParameter("download"))) return;

        String cookies = CookieManager.getInstance().getCookie(url);
        if (cookies == null || cookies.isEmpty()) return;
        String filename = URLUtil.guessFileName(url, disposition, mime).replaceAll("[/\\\\\\p{Cntrl}]", "_");
        try {
            DownloadManager.Request request = new DownloadManager.Request(target);
            request.addRequestHeader("Cookie", cookies);
            request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            request.setTitle(filename);
            if (mime != null && !mime.isEmpty()) request.setMimeType(mime);
            if (Build.VERSION.SDK_INT >= 29) {
                request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, filename);
            } else {
                request.setDestinationInExternalFilesDir(this, Environment.DIRECTORY_DOWNLOADS,
                        System.currentTimeMillis() + "-" + filename);
            }
            DownloadManager manager = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
            manager.enqueue(request);
            Toast.makeText(this, "正在下载附件", Toast.LENGTH_SHORT).show();
        } catch (RuntimeException error) {
            Toast.makeText(this, "暂时无法下载附件", Toast.LENGTH_SHORT).show();
        }
    }

    private void openExternalLink(Uri uri) {
        String scheme = uri.getScheme();
        if (uri.getHost() == null || uri.getUserInfo() != null
                || !("https".equalsIgnoreCase(scheme) || "http".equalsIgnoreCase(scheme))) return;
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (ActivityNotFoundException error) {
            Toast.makeText(this, "找不到可以打开此链接的浏览器", Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == MobileUpdates.INSTALL_SOURCES_REQUEST) {
            MobileUpdates.install(this, false);
            return;
        }
        if (request != OPEN_ATTACHMENT || attachmentPicker == null) return;
        ValueCallback<Uri[]> callback = attachmentPicker;
        attachmentPicker = null;
        Uri[] files = WebChromeClient.FileChooserParams.parseResult(result, data);
        if (files != null) {
            for (Uri file : files) {
                if (!"content".equals(file.getScheme())) {
                    files = null;
                    break;
                }
            }
        }
        callback.onReceiveValue(files);
    }

    @Override
    protected void onStop() {
        deviceSession.save();
        CookieManager.getInstance().flush();
        super.onStop();
    }

    private final class AttachmentChooser extends WebChromeClient {
        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
            if (view.getUrl() == null || !isWorkspace(Uri.parse(view.getUrl()))) return false;
            if (attachmentPicker != null) attachmentPicker.onReceiveValue(null);
            attachmentPicker = callback;
            try {
                startActivityForResult(params.createIntent(), OPEN_ATTACHMENT);
            } catch (ActivityNotFoundException error) {
                attachmentPicker = null;
                callback.onReceiveValue(null);
                Toast.makeText(MainActivity.this, "找不到可用的文件选择器", Toast.LENGTH_SHORT).show();
            }
            return true;
        }
    }

    @Override
    public void onBackPressed() {
        if (!failed && web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        if (attachmentPicker != null) {
            attachmentPicker.onReceiveValue(null);
            attachmentPicker = null;
        }
        ((FrameLayout) web.getParent()).removeView(web);
        web.destroy();
        super.onDestroy();
    }

    private final class WorkspaceClient extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri url = request.getUrl();
            if (isWorkspace(url)) return false;
            String path = url.getEncodedPath();
            if (isServiceOrigin(url) && path != null && ATTACHMENT_PATH.matcher(path).matches()
                    && "1".equals(url.getQueryParameter("download"))) return false;
            if (request.isForMainFrame() && request.hasGesture()
                    && view.getUrl() != null && isWorkspace(Uri.parse(view.getUrl()))) openExternalLink(url);
            return true;
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            if (!failed && isWorkspace(Uri.parse(url))) {
                deviceSession.save();
                CookieManager.getInstance().flush();
                connectionPanel.setVisibility(View.GONE);
                MobileUpdates.requestNotifications(MainActivity.this);
            }
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            if (request.isForMainFrame()) {
                showFailure(R.string.network_error);
            }
        }

        @Override
        public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse response) {
            if (request.isForMainFrame()) {
                showFailure(R.string.service_error);
            }
        }

        @Override
        public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
            handler.cancel();
            if (error.getUrl() != null && isWorkspace(Uri.parse(error.getUrl()))) {
                showFailure(R.string.certificate_error);
            }
        }
    }
}
