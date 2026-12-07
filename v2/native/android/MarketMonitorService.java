package com.tradesight.mobile;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.content.res.AssetManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.util.Base64;
import android.webkit.JavascriptInterface;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import androidx.core.app.NotificationCompat;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.Collections;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

import javax.crypto.Cipher;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

public final class MarketMonitorService extends Service {
    public static final String ACTION_START = "com.tradesight.mobile.action.START_MARKET_MONITOR";
    public static final String ACTION_STOP = "com.tradesight.mobile.action.STOP_MARKET_MONITOR";
    public static final String ACTION_START_WORKER = "com.tradesight.mobile.action.START_BACKGROUND_WORKER";
    public static final String ACTION_STOP_WORKER = "com.tradesight.mobile.action.STOP_BACKGROUND_WORKER";
    public static final String EXTRA_TITLE = "title";
    public static final String EXTRA_BODY = "body";

    private static final String CHANNEL_ID = "tradesight-background-monitor";
    private static final String TRADE_CHANNEL_ID = "tradesight-trade-events";
    private static final int NOTIFICATION_ID = 7321;
    private static final String PREFS = "tradesight_market_monitor";
    private static final String PREF_RUNNING = "running";
    private static final String PREF_STARTED_AT = "started_at";
    private static final String PREF_STOP_REASON = "stop_reason";
    private static final String PREF_WORKER_RUNNING = "worker_running";
    private static final String PREF_WORKER_STATUS = "worker_status";
    private static final String CREDENTIAL_PREFS = "tradesight_secure_credentials";
    private static final String CREDENTIAL_KEY = "siftingio_api_key";
    private static final String CREDENTIAL_MT5_KEY = "mt5_bridge_token";
    private static final String KEY_ALIAS = "com.tradesight.mobile.siftingio.aes";

    private PowerManager.WakeLock wakeLock;
    private WebView workerWebView;
    private static volatile boolean serviceRunning = false;
    private static volatile MarketMonitorService instance;

    public static boolean isRunning(Context context) {
        return serviceRunning;
    }

    public static MarketMonitorService getInstance() {
        return instance;
    }

    /** Called by the Capacitor plugin on the main thread for an acknowledged handoff. */
    public void startWorkerNow() {
        if (serviceRunning) startBackgroundWorker();
    }

    /** Destroys the background WebView before the Activity reconnects its provider feeds. */
    public void stopWorkerNow() {
        stopBackgroundWorker("STOPPED");
    }

    public static long getStartedAt(Context context) {
        return context.getSharedPreferences(PREFS, MODE_PRIVATE).getLong(PREF_STARTED_AT, 0L);
    }

    public static String getStopReason(Context context) {
        return context.getSharedPreferences(PREFS, MODE_PRIVATE).getString(PREF_STOP_REASON, null);
    }

    public static boolean isWorkerRunning(Context context) {
        return context.getSharedPreferences(PREFS, MODE_PRIVATE).getBoolean(PREF_WORKER_RUNNING, false);
    }

    public static String getWorkerStatus(Context context) {
        return context.getSharedPreferences(PREFS, MODE_PRIVATE).getString(PREF_WORKER_STATUS, "STOPPED");
    }

    @Override
    public void onCreate() {
        super.onCreate();
        instance = this;
        createNotificationChannels();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? ACTION_START : intent.getAction();
        if (ACTION_STOP.equals(action)) {
            stopMonitoring("Stopped by user");
            return START_NOT_STICKY;
        }

        boolean restoreWorker = intent == null &&
            getSharedPreferences(PREFS, MODE_PRIVATE).getBoolean(PREF_WORKER_RUNNING, false);
        if (!ensureForeground(intent)) return START_NOT_STICKY;
        if (ACTION_START_WORKER.equals(action) || restoreWorker) {
            startBackgroundWorker();
        } else if (ACTION_STOP_WORKER.equals(action)) {
            stopBackgroundWorker("STOPPED");
        }
        return START_STICKY;
    }

    private boolean ensureForeground(Intent intent) {
        String title = intent == null ? null : intent.getStringExtra(EXTRA_TITLE);
        String body = intent == null ? null : intent.getStringExtra(EXTRA_BODY);
        if (title == null || title.trim().isEmpty()) title = "TradeSight monitoring active";
        if (body == null || body.trim().isEmpty()) body = "Background market engine is ready when TradeSight is minimized.";

        boolean wasRunning = serviceRunning;
        try {
            Notification notification = buildNotification(title, body);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
                );
            } else {
                startForeground(NOTIFICATION_ID, notification);
            }
        } catch (RuntimeException error) {
            serviceRunning = false;
            getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putBoolean(PREF_RUNNING, false)
                .putString(PREF_STOP_REASON, "Android refused to start the foreground service: " + error.getClass().getSimpleName())
                .apply();
            stopSelf();
            return false;
        }

        serviceRunning = true;
        android.content.SharedPreferences.Editor state = getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(PREF_RUNNING, true)
            .putString(PREF_STOP_REASON, null);
        if (!wasRunning) state.putLong(PREF_STARTED_AT, System.currentTimeMillis());
        state.apply();
        acquireWakeLock();
        return true;
    }

    private void createNotificationChannels() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null) return;
        NotificationChannel monitor = new NotificationChannel(
            CHANNEL_ID, "TradeSight background monitoring", NotificationManager.IMPORTANCE_LOW
        );
        monitor.setDescription("Visible notification while the background market engine is active.");
        monitor.setShowBadge(false);
        manager.createNotificationChannel(monitor);

        NotificationChannel trades = new NotificationChannel(
            TRADE_CHANNEL_ID, "TradeSight trade alerts", NotificationManager.IMPORTANCE_HIGH
        );
        trades.setDescription("New setups, take-profit and stop-loss alerts.");
        trades.enableVibration(true);
        manager.createNotificationChannel(trades);
    }

    private Notification buildNotification(String title, String body) {
        Intent openAppIntent = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent contentIntent = null;
        if (openAppIntent != null) {
            openAppIntent.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            contentIntent = PendingIntent.getActivity(
                this, 7321, openAppIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
            );
        }

        NotificationCompat.Builder builder = new NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(getApplicationInfo().icon)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(new NotificationCompat.BigTextStyle().bigText(body))
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false);
        if (contentIntent != null) builder.setContentIntent(contentIntent);
        return builder.build();
    }

    private void acquireWakeLock() {
        if (wakeLock != null && wakeLock.isHeld()) return;
        PowerManager manager = (PowerManager) getSystemService(POWER_SERVICE);
        if (manager == null) return;
        wakeLock = manager.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "TradeSight:MarketMonitor");
        // Release before Android 15's shared six-hour dataSync foreground-service limit.
        wakeLock.acquire(5L * 60L * 60L * 1000L + 50L * 60L * 1000L);
    }

    private void startBackgroundWorker() {
        if (workerWebView != null) return;
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(PREF_WORKER_RUNNING, false)
            .putString(PREF_WORKER_STATUS, "STARTING")
            .apply();

        try {
            WebView webView = new WebView(getApplicationContext());
            workerWebView = webView;
            webView.setBackgroundColor(Color.TRANSPARENT);
            webView.getSettings().setJavaScriptEnabled(true);
            webView.getSettings().setDomStorageEnabled(true);
            webView.getSettings().setDatabaseEnabled(true);
            webView.getSettings().setLoadsImagesAutomatically(false);
            webView.getSettings().setBlockNetworkImage(true);
            webView.getSettings().setAllowFileAccess(false);
            webView.getSettings().setAllowContentAccess(false);
            webView.getSettings().setJavaScriptCanOpenWindowsAutomatically(false);
            webView.getSettings().setSupportMultipleWindows(false);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                webView.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, true);
            }
            webView.addJavascriptInterface(new BackgroundBridge(this), "TradeSightBackground");
            webView.setWebViewClient(new WebViewClient() {
                @Override
                public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                    Uri uri = request.getUrl();
                    if ("https".equalsIgnoreCase(uri.getScheme()) && "localhost".equalsIgnoreCase(uri.getHost())) {
                        return packagedAsset(uri.getPath());
                    }
                    return super.shouldInterceptRequest(view, request);
                }

                @Override
                public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                    Uri uri = request.getUrl();
                    return !("https".equalsIgnoreCase(uri.getScheme()) &&
                        "localhost".equalsIgnoreCase(uri.getHost()));
                }

                @Override
                public void onReceivedError(WebView view, WebResourceRequest request, android.webkit.WebResourceError error) {
                    if (request.isForMainFrame()) {
                        reportWorkerStatus("FAILED");
                    }
                }

                @Override
                public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                    if (workerWebView == view) {
                        workerWebView = null;
                        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                            .putBoolean(PREF_WORKER_RUNNING, false)
                            .putString(PREF_WORKER_STATUS, "RENDERER_STOPPED")
                            .apply();
                        view.destroy();
                    }
                    return true;
                }
            });
            webView.resumeTimers();
            webView.loadUrl("https://localhost/background-monitor.html");
        } catch (RuntimeException error) {
            stopBackgroundWorker("FAILED");
        }
    }

    private WebResourceResponse packagedAsset(String rawPath) {
        String path = rawPath == null ? "" : Uri.decode(rawPath);
        while (path.startsWith("/")) path = path.substring(1);
        if (path.isEmpty()) path = "index.html";
        if (path.contains("..") || path.indexOf('\\') >= 0) {
            return new WebResourceResponse("text/plain", "UTF-8", 403, "Forbidden", Collections.emptyMap(), null);
        }

        String mime = mimeType(path);
        try {
            AssetManager assets = getAssets();
            InputStream stream = assets.open("public/" + path, AssetManager.ACCESS_STREAMING);
            Map<String, String> headers = new HashMap<>();
            headers.put("Access-Control-Allow-Origin", "https://localhost");
            headers.put("Cache-Control", "no-store");
            return new WebResourceResponse(mime, "UTF-8", 200, "OK", headers, stream);
        } catch (Exception error) {
            return new WebResourceResponse("text/plain", "UTF-8", 404, "Not Found", Collections.emptyMap(),
                new java.io.ByteArrayInputStream("Asset not found".getBytes(StandardCharsets.UTF_8)));
        }
    }

    private String mimeType(String path) {
        String lower = path.toLowerCase(Locale.ROOT);
        if (lower.endsWith(".html")) return "text/html";
        if (lower.endsWith(".js") || lower.endsWith(".mjs")) return "text/javascript";
        if (lower.endsWith(".css")) return "text/css";
        if (lower.endsWith(".json") || lower.endsWith(".webmanifest")) return "application/json";
        if (lower.endsWith(".svg")) return "image/svg+xml";
        if (lower.endsWith(".png")) return "image/png";
        if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return "image/jpeg";
        if (lower.endsWith(".woff2")) return "font/woff2";
        if (lower.endsWith(".woff")) return "font/woff";
        if (lower.endsWith(".wasm")) return "application/wasm";
        if (lower.endsWith(".ico")) return "image/x-icon";
        return "application/octet-stream";
    }

    private void stopBackgroundWorker(String status) {
        WebView webView = workerWebView;
        workerWebView = null;
        if (webView != null) {
            try {
                webView.stopLoading();
                webView.removeJavascriptInterface("TradeSightBackground");
                webView.loadUrl("about:blank");
                webView.destroy();
            } catch (RuntimeException ignored) {
                // The renderer may already have been reclaimed by Android.
            }
        }
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(PREF_WORKER_RUNNING, false)
            .putString(PREF_WORKER_STATUS, status)
            .apply();
    }

    private void releaseWakeLock() {
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        wakeLock = null;
    }

    private void stopMonitoring(String reason) {
        stopBackgroundWorker("STOPPED");
        serviceRunning = false;
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(PREF_RUNNING, false)
            .putString(PREF_STOP_REASON, reason)
            .apply();
        releaseWakeLock();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) stopForeground(STOP_FOREGROUND_REMOVE);
        else stopForeground(true);
        stopSelf();
    }

    private void reportWorkerStatus(String status) {
        boolean running = "RUNNING".equals(status);
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(PREF_WORKER_RUNNING, running)
            .putString(PREF_WORKER_STATUS, status)
            .apply();
    }

    private String readSiftingIoKey() {
        try {
            String encoded = getSharedPreferences(CREDENTIAL_PREFS, MODE_PRIVATE)
                .getString(CREDENTIAL_KEY, null);
            if (encoded == null || encoded.isEmpty()) return null;
            byte[] encrypted = Base64.decode(encoded, Base64.NO_WRAP);
            if (encrypted.length <= 12) return null;
            byte[] iv = new byte[12];
            byte[] ciphertext = new byte[encrypted.length - iv.length];
            System.arraycopy(encrypted, 0, iv, 0, iv.length);
            System.arraycopy(encrypted, iv.length, ciphertext, 0, ciphertext.length);

            KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
            keyStore.load(null);
            java.security.Key key = keyStore.getKey(KEY_ALIAS, null);
            if (!(key instanceof SecretKey)) return null;
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, (SecretKey) key, new GCMParameterSpec(128, iv));
            return new String(cipher.doFinal(ciphertext), StandardCharsets.UTF_8);
        } catch (Exception error) {
            return null;
        }
    }

    private String readMt5BridgeToken() {
        try {
            String encoded = getSharedPreferences(CREDENTIAL_PREFS, MODE_PRIVATE)
                .getString(CREDENTIAL_MT5_KEY, null);
            if (encoded == null || encoded.isEmpty()) return null;
            byte[] encrypted = Base64.decode(encoded, Base64.NO_WRAP);
            if (encrypted.length <= 12) return null;
            byte[] iv = new byte[12];
            byte[] ciphertext = new byte[encrypted.length - iv.length];
            System.arraycopy(encrypted, 0, iv, 0, iv.length);
            System.arraycopy(encrypted, iv.length, ciphertext, 0, ciphertext.length);

            KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
            keyStore.load(null);
            java.security.Key key = keyStore.getKey(KEY_ALIAS, null);
            if (!(key instanceof SecretKey)) return null;
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, (SecretKey) key, new GCMParameterSpec(128, iv));
            return new String(cipher.doFinal(ciphertext), StandardCharsets.UTF_8);
        } catch (Exception error) {
            return null;
        }
    }

    private void notifyTradeEvent(String title, String body, String eventId) {
        if (title == null || title.trim().isEmpty()) return;
        String safeTitle = title.trim().substring(0, Math.min(110, title.trim().length()));
        String safeBody = body == null ? "" : body.trim();
        if (safeBody.length() > 2_000) safeBody = safeBody.substring(0, 2_000);
        String key = eventId == null || eventId.trim().isEmpty() ? safeTitle : eventId;
        int id = Math.abs(key.hashCode());
        if (id == 0) id = 1;

        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null) return;
        Intent openAppIntent = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent contentIntent = null;
        if (openAppIntent != null) {
            openAppIntent.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            contentIntent = PendingIntent.getActivity(
                this, id, openAppIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
            );
        }

        NotificationCompat.Builder builder = new NotificationCompat.Builder(this, TRADE_CHANNEL_ID)
            .setSmallIcon(getApplicationInfo().icon)
            .setContentTitle(safeTitle)
            .setContentText(safeBody)
            .setStyle(new NotificationCompat.BigTextStyle().bigText(safeBody))
            .setCategory(NotificationCompat.CATEGORY_EVENT)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setOnlyAlertOnce(false);
        if (contentIntent != null) builder.setContentIntent(contentIntent);
        manager.notify(id, builder.build());
    }

    @Override
    public void onTimeout(int startId, int fgsType) {
        stopMonitoring("Android's foreground-service time limit was reached.");
    }

    @Override
    public void onDestroy() {
        stopBackgroundWorker("SERVICE_STOPPED");
        serviceRunning = false;
        releaseWakeLock();
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(PREF_RUNNING, false)
            .apply();
        if (instance == this) instance = null;
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private static final class BackgroundBridge {
        private final MarketMonitorService service;

        BackgroundBridge(MarketMonitorService service) {
            this.service = service;
        }

        @JavascriptInterface
        public String getSiftingIoKey() {
            return service.readSiftingIoKey();
        }

        @JavascriptInterface
        public String getMt5BridgeToken() {
            return service.readMt5BridgeToken();
        }

        @JavascriptInterface
        public void notifyTradeEvent(String title, String body, String eventId) {
            service.notifyTradeEvent(title, body, eventId);
        }

        @JavascriptInterface
        public void reportWorkerStatus(String status) {
            if (status == null) return;
            service.reportWorkerStatus(status);
        }
    }
}