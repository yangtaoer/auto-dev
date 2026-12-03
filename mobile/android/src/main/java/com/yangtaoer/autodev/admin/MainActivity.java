package com.yangtaoer.autodev.admin;

import android.app.Activity;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.SslErrorHandler;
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

public final class MainActivity extends Activity {
    private static final String WORKSPACE_HOST = "auto.yangtaoer.com.cn";
    private static final String WORKSPACE_PATH = "/mobile/";
    private static final String WORKSPACE_URL = "https://" + WORKSPACE_HOST + WORKSPACE_PATH;

    private WebView web;
    private LinearLayout connectionPanel;
    private ProgressBar progress;
    private TextView message;
    private Button retry;
    private boolean failed;

    @Override
    public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(getColor(R.color.window_background));
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.window_background));
        root.addView(web, new FrameLayout.LayoutParams(-1, -1));

        configureWebView();
        createConnectionPanel(root);
        setContentView(root);
        openWorkspace();
    }

    private void configureWebView() {
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setGeolocationEnabled(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        web.setWebViewClient(new WorkspaceClient());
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

    private static boolean isWorkspace(Uri uri) {
        return "https".equals(uri.getScheme())
                && WORKSPACE_HOST.equalsIgnoreCase(uri.getHost())
                && uri.getUserInfo() == null
                && (uri.getPort() == -1 || uri.getPort() == 443)
                && WORKSPACE_PATH.equals(uri.getEncodedPath());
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
        ((FrameLayout) web.getParent()).removeView(web);
        web.destroy();
        super.onDestroy();
    }

    private final class WorkspaceClient extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            return !isWorkspace(request.getUrl());
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            if (!failed && isWorkspace(Uri.parse(url))) {
                connectionPanel.setVisibility(View.GONE);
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
