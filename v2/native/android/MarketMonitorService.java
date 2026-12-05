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
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.util.Log;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import androidx.core.app.NotificationCompat;
import androidx.core.content.ContextCompat;

import java.io.IOException;
import java.io.InputStream;
import java.util.Locale;

public final class MarketMonitorService extends Service {
    public static final String ACTION_START = "com.tradesight.mobile.action.START_MARKET_MONITOR";
    public static final String ACTION_STOP = "com.tradesight.mobile.action.STOP_MARKET_MONITOR";
    public static final String EXTRA_TITLE = "title";
    public static final String EXTRA_BODY = "body";

    private static final String TAG = "TradeSightMonitor";
    private static final String CHANNEL_ID = "tradesight-background-monitor";
    private static final String TRADE_CHANNEL_ID = "tradesight-trade-events";
    private static final int NOTIFICATION_ID = 7321;
    private static final String PREFS = "tradesight_market_monitor";
    private static final String PREF_RUNNING = "running";
    private static final String PREF_STARTED_AT = "started_at";
    private static final String PREF_STOP_REASON = "stop_reason";
    private static final String PREF_ENGINE_STATE = "headless_engine_state";
    private static final String PREF_ENGINE_UPDATED_AT = "headless_engine_updated_at";

    private static volatile boolean serviceRunning = false;
    private static volatile boolean headlessEngineRunning = false;
    private static volatile MarketMonitorService instance;

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private PowerManager.WakeLock wakeLock;
    private WebView backgroundEngine;
    private boolean appForeground = true;

    public static boolean isRunning(Context context) {
        return serviceRunning;
    }

    public static boolean isHeadlessEngineRunning(Context context) {
        return headlessEngineRunning;
    }

    public static long getStartedAt(Context context) {
        return context.getSharedPreferences(PREFS, MODE_PRIVATE).getLong(PREF_STARTED_AT, 0L);
    }

    public static String getStopReason(Context context) {
        return context.getSharedPreferences(PREFS, MODE_PRIVATE).getString(PREF_STOP_REASON, null);
    }

    public static void enterBackground(Context context) {
        MarketMonitorService current = instance;
        if (current == null) return;
        Runnable handoff = () -> {
            current.appForeground = false;
            current.startHeadlessEngine();
        };
        if (Looper.myLooper() == Looper.getMainLooper()) handoff.run();
        else current.mainHandler.post(handoff);
    }

    public static void enterForeground(Context context) {
        MarketMonitorService current = instance;
        if (current == null) return;
        Runnable handoff = () -> {
            current.appForeground = true;
            current.stopHeadlessEngine();
        };
        if (Looper.myLooper() == Looper.getMainLooper()) handoff.run();
        else current.mainHandler.post(handoff);
    }

    @Override
    public void onCreate() {
        super.onCreate();
        instance = this;
        createNotificationChannels();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            stopMonitoring("Stopped by user");
            return START_NOT_STICKY;
        }

        boolean restartedBySystem = intent == null &&
            getSharedPreferences(PREFS, MODE_PRIVATE).getBoolean(PREF_RUNNING, false);

        String title = intent != null ? intent.getStringExtra(EXTRA_TITLE) : null;
        String body = intent != null ? intent.getStringExtra(EXTRA_BODY) : null;
        if (title == null || title.trim().isEmpty()) title = "TradeSight monitoring active";
        if (body == null || body.trim().isEmpty()) body = "Live market analysis continues when TradeSight is in the background.";

        try {
            startAsForegroundService(buildServiceNotification(title, body));
        } catch (RuntimeException error) {
            serviceRunning = false;
            getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putBoolean(PREF_RUNNING, false)
                .putString(PREF_STOP_REASON, "Android refused to start the monitoring service: " + error.getClass().getSimpleName())
                .apply();
            stopSelf();
            return START_NOT_STICKY;
        }

        serviceRunning = true;
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(PREF_RUNNING, true)
            .putLong(PREF_STARTED_AT, System.currentTimeMillis())
            .putString(PREF_STOP_REASON, null)
            .apply();
        acquireWakeLock();

        // START_STICKY restarts can arrive with a null Intent after Android
        // recreates the process. Resume the service-owned engine only when the
        // Activity is not visible; never race the Activity's V2 runtime.
        if (restartedBySystem) {
            appForeground = false;
            mainHandler.postDelayed(this::startHeadlessEngine, 750L);
        }
        return START_STICKY;
    }

    private void startAsForegroundService(Notification notification) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
            );
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }

    private void createNotificationChannels() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null) return;

        NotificationChannel serviceChannel = new NotificationChannel(
            CHANNEL_ID,
            "TradeSight background monitoring",
            NotificationManager.IMPORTANCE_LOW
        );
        serviceChannel.setDescription("Visible while the user-requested V2 background scanner is active.");
        serviceChannel.setShowBadge(false);
        manager.createNotificationChannel(serviceChannel);

        NotificationChannel tradeChannel = new NotificationChannel(
            TRADE_CHANNEL_ID,
            "TradeSight signal and trade alerts",
            NotificationManager.IMPORTANCE_HIGH
        );
        tradeChannel.setDescription("Validated setups, activation, TP1–TP4 and Stop Loss alerts.");
        tradeChannel.enableVibration(true);
        tradeChannel.setShowBadge(true);
        manager.createNotificationChannel(tradeChannel);
    }

    private Notification buildServiceNotification(String title, String body) {
        Intent openAppIntent = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent contentIntent = null;
        if (openAppIntent != null) {
            openAppIntent.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            contentIntent = PendingIntent.getActivity(
                this,
                NOTIFICATION_ID,
                openAppIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
            );
        }

        Intent stopIntent = new Intent(this, MarketMonitorService.class);
        stopIntent.setAction(ACTION_STOP);
        PendingIntent stopPendingIntent = PendingIntent.getService(
            this,
            NOTIFICATION_ID + 1,
            stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );

        NotificationCompat.Builder builder = new NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(getApplicationInfo().icon)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(new NotificationCompat.BigTextStyle().bigText(body))
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .addAction(android.R.drawable.ic_media_pause, "Stop", stopPendingIntent);

        if (contentIntent != null) builder.setContentIntent(contentIntent);
        return builder.build();
    }

    private void updateServiceNotification(String body) {
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager != null && serviceRunning) {
            manager.notify(NOTIFICATION_ID, buildServiceNotification("TradeSight monitoring active", body));
        }
    }

    private void acquireWakeLock() {
        if (wakeLock != null && wakeLock.isHeld()) return;
        PowerManager manager = (PowerManager) getSystemService(POWER_SERVICE);
        if (manager == null) return;
        wakeLock = manager.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "TradeSight:BackgroundSignalEngine");
        // The service uses the declared specialUse type for an ongoing,
        // user-visible monitoring session; it is not a dataSync transfer job.
        wakeLock.acquire();
    }

    private void releaseWakeLock() {
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        wakeLock = null;
    }

    private void startHeadlessEngine() {
        if (!serviceRunning || appForeground || backgroundEngine != null) return;

        try {
            WebView.resumeTimers();
            WebView webView = new WebView(this);
            backgroundEngine = webView;
            WebSettings settings = webView.getSettings();
            settings.setJavaScriptEnabled(true);
            settings.setDomStorageEnabled(true);
            settings.setDatabaseEnabled(true);
            settings.setAllowFileAccess(false);
            settings.setAllowContentAccess(false);
            settings.setBlockNetworkLoads(false);
            settings.setJavaScriptCanOpenWindowsAutomatically(false);
            settings.setSupportMultipleWindows(false);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                webView.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_BOUND, false);
            }

            webView.addJavascriptInterface(this, "TradeSightNative");
            webView.setWebViewClient(new WebViewClient() {
                @Override
                public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                    Uri target = request.getUrl();
                    return !"https".equalsIgnoreCase(target.getScheme()) ||
                        !"localhost".equalsIgnoreCase(target.getHost());
                }

                @Override
                public boolean shouldOverrideUrlLoading(WebView view, String url) {
                    Uri target = Uri.parse(url);
                    return !"https".equalsIgnoreCase(target.getScheme()) ||
                        !"localhost".equalsIgnoreCase(target.getHost());
                }

                @Override
                public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                    return interceptLocalAsset(request.getUrl());
                }

                @Override
                public WebResourceResponse shouldInterceptRequest(WebView view, String url) {
                    return interceptLocalAsset(Uri.parse(url));
                }

                @Override
                public void onReceivedError(
                    WebView view,
                    WebResourceRequest request,
                    android.webkit.WebResourceError error
                ) {
                    if (request.isForMainFrame()) {
                        Log.e(TAG, "Background V2 engine page failed to load: " + error.getDescription());
                        setEngineState("ERROR");
                    }
                }

                @Override
                public void onPageFinished(WebView view, String url) {
                    Log.i(TAG, "Service-owned V2 engine page loaded.");
                }
            });
            webView.setWebChromeClient(new WebChromeClient() {
                @Override
                public boolean onConsoleMessage(android.webkit.ConsoleMessage message) {
                    if (message.messageLevel() == android.webkit.ConsoleMessage.MessageLevel.ERROR) {
                        Log.e(TAG, "V2 background JS: " + message.message());
                    }
                    return true;
                }
            });

            webView.measure(
                android.view.View.MeasureSpec.makeMeasureSpec(1, android.view.View.MeasureSpec.EXACTLY),
                android.view.View.MeasureSpec.makeMeasureSpec(1, android.view.View.MeasureSpec.EXACTLY)
            );
            webView.layout(0, 0, 1, 1);
            webView.loadUrl("https://localhost/background-monitor.html");
            updateServiceNotification("Service-owned V2 scanner is running in the background.");
            Log.i(TAG, "Started service-owned V2 background WebView.");
        } catch (RuntimeException error) {
            Log.e(TAG, "Could not start the V2 background engine.", error);
            setEngineState("ERROR");
            stopHeadlessEngine();
        }
    }

    private WebResourceResponse interceptLocalAsset(Uri uri) {
        if (!"https".equalsIgnoreCase(uri.getScheme()) ||
            !"localhost".equalsIgnoreCase(uri.getHost())) {
            return null;
        }

        String requested = uri.getPath();
        if (requested == null || requested.isEmpty() || "/".equals(requested)) {
            requested = "/background-monitor.html";
        }
        String relative = requested.startsWith("/") ? requested.substring(1) : requested;
        if (relative.contains("..") || relative.isEmpty()) {
            return new WebResourceResponse("text/plain", "UTF-8", 404, "Not Found", null, null);
        }

        String assetPath = "public/" + relative;
        try {
            InputStream stream = getAssets().open(assetPath, AssetManager.ACCESS_STREAMING);
            return new WebResourceResponse(mimeType(relative), "UTF-8", stream);
        } catch (IOException error) {
            return new WebResourceResponse("text/plain", "UTF-8", 404, "Not Found", null, null);
        }
    }

    private String mimeType(String path) {
        String value = path.toLowerCase(Locale.ROOT);
        if (value.endsWith(".html")) return "text/html";
        if (value.endsWith(".js") || value.endsWith(".mjs")) return "application/javascript";
        if (value.endsWith(".css")) return "text/css";
        if (value.endsWith(".json") || value.endsWith(".webmanifest")) return "application/json";
        if (value.endsWith(".svg")) return "image/svg+xml";
        if (value.endsWith(".png")) return "image/png";
        if (value.endsWith(".jpg") || value.endsWith(".jpeg")) return "image/jpeg";
        if (value.endsWith(".woff2")) return "font/woff2";
        if (value.endsWith(".woff")) return "font/woff";
        if (value.endsWith(".ttf")) return "font/ttf";
        if (value.endsWith(".ico")) return "image/x-icon";
        return "application/octet-stream";
    }

    private void stopHeadlessEngine() {
        WebView webView = backgroundEngine;
        backgroundEngine = null;
        headlessEngineRunning = false;
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putString(PREF_ENGINE_STATE, "STOPPED")
            .putLong(PREF_ENGINE_UPDATED_AT, System.currentTimeMillis())
            .apply();
        if (webView != null) {
            try {
                webView.stopLoading();
                webView.loadUrl("about:blank");
                webView.removeJavascriptInterface("TradeSightNative");
                webView.destroy();
            } catch (RuntimeException error) {
                Log.w(TAG, "Background WebView cleanup completed with a platform error.", error);
            }
        }
        if (serviceRunning) updateServiceNotification("Monitoring is ready; the visible app owns live feeds.");
    }

    private void stopMonitoring(String reason) {
        appForeground = true;
        stopHeadlessEngine();
        serviceRunning = false;
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(PREF_RUNNING, false)
            .putString(PREF_STOP_REASON, reason)
            .putString(PREF_ENGINE_STATE, "STOPPED")
            .apply();
        releaseWakeLock();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            stopForeground(STOP_FOREGROUND_REMOVE);
        } else {
            stopForeground(true);
        }
        stopSelf();
    }

    @JavascriptInterface
    public String getSiftingIoKey() {
        try {
            return SecureCredentialsPlugin.readStoredSiftingIoKey(getApplicationContext());
        } catch (Exception error) {
            Log.e(TAG, "Could not read SiftingIO key for background engine.", error);
            return null;
        }
    }

    @JavascriptInterface
    public boolean postNotification(String key, String title, String body, String expandedBody) {
        if (key == null || key.trim().isEmpty() || title == null || body == null) return false;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, android.Manifest.permission.POST_NOTIFICATIONS) !=
                android.content.pm.PackageManager.PERMISSION_GRANTED) {
            return false;
        }
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null || !manager.areNotificationsEnabled()) return false;

        int notificationId = stableNotificationId(key);
        Intent launchIntent = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent contentIntent = null;
        if (launchIntent != null) {
            launchIntent.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            contentIntent = PendingIntent.getActivity(
                this,
                notificationId,
                launchIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
            );
        }

        NotificationCompat.BigTextStyle style = new NotificationCompat.BigTextStyle()
            .bigText(expandedBody == null || expandedBody.isEmpty() ? body : expandedBody);
        NotificationCompat.Builder builder = new NotificationCompat.Builder(this, TRADE_CHANNEL_ID)
            .setSmallIcon(getApplicationInfo().icon)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(style)
            .setCategory(NotificationCompat.CATEGORY_EVENT)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setOnlyAlertOnce(true);
        if (contentIntent != null) builder.setContentIntent(contentIntent);
        manager.notify(notificationId, builder.build());
        return true;
    }

    @JavascriptInterface
    public void setEngineState(String state) {
        String normalized = state == null ? "UNKNOWN" : state.trim().toUpperCase(Locale.ROOT);
        boolean running = "RUNNING".equals(normalized) || "STARTING".equals(normalized);
        headlessEngineRunning = running;
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putString(PREF_ENGINE_STATE, normalized)
            .putLong(PREF_ENGINE_UPDATED_AT, System.currentTimeMillis())
            .apply();
        if (running) updateServiceNotification("Service-owned V2 scanner and TP/SL monitoring are active.");
        else if ("ERROR".equals(normalized)) updateServiceNotification("Background engine could not start. Open TradeSight to retry.");
    }

    private static int stableNotificationId(String value) {
        int hash = 0x811c9dc5;
        for (int index = 0; index < value.length(); index++) {
            hash ^= value.charAt(index);
            hash *= 0x01000193;
        }
        return (hash & 0x7fffffff) % 1_900_000_000 + 1;
    }

    @Override
    public void onDestroy() {
        appForeground = true;
        stopHeadlessEngine();
        serviceRunning = false;
        instance = null;
        releaseWakeLock();
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(PREF_RUNNING, false)
            .putString(PREF_ENGINE_STATE, "STOPPED")
            .apply();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
