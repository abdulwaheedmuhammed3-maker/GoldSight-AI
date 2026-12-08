package com.tradesight.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.text.ParseException;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class TradeSightBackgroundMonitorService extends Service {
    public static final String ACTION_START = "com.tradesight.app.SERVER_MONITOR_START";
    public static final String ACTION_STOP = "com.tradesight.app.SERVER_MONITOR_STOP";

    private static final String API_URL = "https://goldsight-ai-api.onrender.com/api/v1/setups/recorder-status";
    private static final String CHANNEL_ID = "tradesight-v1-background-monitor";
    private static final int NOTIFICATION_ID = 7341;
    private static final long POLL_INTERVAL_MS = 60_000L;
    private static final long FRESH_SCAN_LIMIT_SECONDS = 180L;
    private static final long WAKE_LOCK_TIMEOUT_MS = 5L * 60L * 60L * 1000L + 50L * 60L * 1000L;
    private static final String PREFS = "tradesight_v1_background_monitor";
    private static final String KEY_BACKEND_STATUS = "backend_status";
    private static final String KEY_MESSAGE = "message";
    private static final String KEY_LAST_POLL_AT = "last_poll_at";
    private static final String KEY_LAST_CHECKED_AT = "last_checked_at";
    private static final String KEY_SERVICE_STOP_REASON = "service_stop_reason";

    private static volatile boolean serviceRunning;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final ExecutorService networkExecutor = Executors.newSingleThreadExecutor(r -> {
        Thread thread = new Thread(r, "tradesight-v1-server-monitor");
        thread.setDaemon(true);
        return thread;
    });
    private PowerManager.WakeLock wakeLock;

    private final Runnable pollRunnable = this::pollRecorder;

    public static boolean isRunning() {
        return serviceRunning;
    }

    public static JSONObject status(Context context) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS, MODE_PRIVATE);
        JSONObject result = new JSONObject();
        try {
            result.put("running", serviceRunning);
            result.put("backendStatus", prefs.getString(KEY_BACKEND_STATUS, "UNKNOWN"));
            result.put("message", prefs.getString(KEY_MESSAGE, "Server recorder status has not been checked yet."));
            result.put("lastPollAt", prefs.getString(KEY_LAST_POLL_AT, ""));
            result.put("lastCheckedAt", prefs.getString(KEY_LAST_CHECKED_AT, ""));
            result.put("stopReason", prefs.getString(KEY_SERVICE_STOP_REASON, ""));
        } catch (Exception ignored) {
            // JSONObject.put is not expected to fail for these primitive values.
        }
        return result;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createNotificationChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? ACTION_START : intent.getAction();
        if (ACTION_STOP.equals(action)) {
            stopMonitoring("Stopped by user.");
            return START_NOT_STICKY;
        }

        if (!startAsForeground()) {
            stopSelf(startId);
            return START_NOT_STICKY;
        }

        serviceRunning = true;
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putString(KEY_BACKEND_STATUS, "CHECKING")
            .putString(KEY_MESSAGE, "Checking the existing TradeSight server scanner…")
            .putString(KEY_SERVICE_STOP_REASON, "")
            .apply();
        acquireWakeLock();

        mainHandler.removeCallbacks(pollRunnable);
        mainHandler.post(pollRunnable);
        return START_STICKY;
    }

    private boolean startAsForeground() {
        try {
            Notification notification = buildNotification(
                "TradeSight background monitoring",
                "Connecting to the server scanner…"
            );
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
                );
            } else {
                startForeground(NOTIFICATION_ID, notification);
            }
            return true;
        } catch (RuntimeException error) {
            serviceRunning = false;
            getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putString(KEY_BACKEND_STATUS, "OFFLINE")
                .putString(KEY_MESSAGE, "Android could not start background monitoring: " + error.getClass().getSimpleName())
                .putString(KEY_SERVICE_STOP_REASON, error.getClass().getSimpleName())
                .apply();
            return false;
        }
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null) return;
        NotificationChannel channel = new NotificationChannel(
            CHANNEL_ID,
            "TradeSight background monitoring",
            NotificationManager.IMPORTANCE_LOW
        );
        channel.setDescription("Persistent status of the existing TradeSight server-side market scanner.");
        channel.setShowBadge(false);
        channel.enableVibration(false);
        channel.setSound(null, null);
        manager.createNotificationChannel(channel);
    }

    private Notification buildNotification(String title, String body) {
        Intent openIntent = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent contentIntent = null;
        if (openIntent != null) {
            openIntent.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            contentIntent = PendingIntent.getActivity(
                this,
                NOTIFICATION_ID,
                openIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
            );
        }

        Intent stopIntent = new Intent(this, TradeSightBackgroundMonitorService.class);
        stopIntent.setAction(ACTION_STOP);
        PendingIntent stopPendingIntent = PendingIntent.getService(
            this,
            NOTIFICATION_ID + 1,
            stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );

        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
            ? new Notification.Builder(this, CHANNEL_ID)
            : new Notification.Builder(this);

        builder.setSmallIcon(getApplicationInfo().icon)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(new Notification.BigTextStyle().bigText(body))
            .setCategory(Notification.CATEGORY_SERVICE)
            .setPriority(Notification.PRIORITY_LOW)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Stop monitoring", stopPendingIntent);
        if (contentIntent != null) builder.setContentIntent(contentIntent);
        return builder.build();
    }

    private void acquireWakeLock() {
        if (wakeLock != null && wakeLock.isHeld()) return;
        PowerManager manager = (PowerManager) getSystemService(POWER_SERVICE);
        if (manager == null) return;
        wakeLock = manager.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "TradeSight:V1ServerMonitor");
        wakeLock.acquire(WAKE_LOCK_TIMEOUT_MS);
    }

    private void pollRecorder() {
        if (!serviceRunning) return;
        networkExecutor.execute(() -> {
            String backendStatus;
            String message;
            String lastPollAt = "";
            String lastCheckedAt = Long.toString(System.currentTimeMillis());
            try {
                HttpURLConnection connection = (HttpURLConnection) new URL(API_URL).openConnection();
                connection.setRequestMethod("GET");
                connection.setConnectTimeout(12_000);
                connection.setReadTimeout(12_000);
                connection.setUseCaches(false);
                connection.setRequestProperty("Accept", "application/json");
                connection.setRequestProperty("Cache-Control", "no-cache");
                try {
                    int responseCode = connection.getResponseCode();
                    InputStream stream = responseCode >= 200 && responseCode < 300
                        ? connection.getInputStream() : connection.getErrorStream();
                    StringBuilder body = new StringBuilder();
                    if (stream != null) {
                        try (BufferedReader reader = new BufferedReader(new InputStreamReader(stream, "UTF-8"))) {
                            String line;
                            while ((line = reader.readLine()) != null) body.append(line);
                        }
                    }
                    if (responseCode < 200 || responseCode >= 300) {
                        throw new IllegalStateException("Server returned HTTP " + responseCode);
                    }

                    JSONObject payload = new JSONObject(body.toString());
                    boolean enabled = payload.optBoolean("enabled", false);
                    boolean running = payload.optBoolean("running", false);
                    boolean historyReady = payload.optBoolean("history_store_initialized", false);
                    lastPollAt = payload.optString("last_poll_at", "");
                    long ageSeconds = ageSeconds(lastPollAt);

                    if (!enabled || !historyReady) {
                        backendStatus = "DEGRADED";
                        message = "Server responded, but persistent setup storage is not ready.";
                    } else if (!running) {
                        backendStatus = "STOPPED";
                        message = "Server is reachable, but its market scanner is not running.";
                    } else if (ageSeconds < 0 || ageSeconds > FRESH_SCAN_LIMIT_SECONDS) {
                        backendStatus = "STALE";
                        message = ageSeconds < 0
                            ? "Server scanner timestamp is invalid."
                            : "Server scanner has not completed a scan recently (" + ageSeconds + "s ago).";
                    } else {
                        backendStatus = "RUNNING";
                        message = "Server scanner is running. Last completed scan: " + ageSeconds + "s ago.";
                    }
                } finally {
                    connection.disconnect();
                }
            } catch (Exception error) {
                backendStatus = "OFFLINE";
                message = "Could not reach the TradeSight server scanner: " + error.getClass().getSimpleName();
            }

            final String finalBackendStatus = backendStatus;
            final String finalMessage = message;
            final String finalLastPollAt = lastPollAt;
            final String finalLastCheckedAt = lastCheckedAt;
            mainHandler.post(() -> {
                if (!serviceRunning) return;
                getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                    .putString(KEY_BACKEND_STATUS, finalBackendStatus)
                    .putString(KEY_MESSAGE, finalMessage)
                    .putString(KEY_LAST_POLL_AT, finalLastPollAt)
                    .putString(KEY_LAST_CHECKED_AT, finalLastCheckedAt)
                    .apply();
                NotificationManager manager = getSystemService(NotificationManager.class);
                if (manager != null) {
                    manager.notify(NOTIFICATION_ID, buildNotification(
                        "TradeSight background monitoring · " + finalBackendStatus,
                        finalMessage
                    ));
                }
                mainHandler.removeCallbacks(pollRunnable);
                mainHandler.postDelayed(pollRunnable, POLL_INTERVAL_MS);
            });
        });
    }

    private long ageSeconds(String isoTimestamp) {
        if (isoTimestamp == null || isoTimestamp.length() < 19) return -1L;
        try {
            String timestamp = isoTimestamp.substring(0, 19);
            SimpleDateFormat parser = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US);
            parser.setLenient(false);
            parser.setTimeZone(TimeZone.getTimeZone("UTC"));
            Date parsed = parser.parse(timestamp);
            if (parsed == null) return -1L;
            return Math.max(0L, (System.currentTimeMillis() - parsed.getTime()) / 1000L);
        } catch (ParseException error) {
            return -1L;
        }
    }

    private void stopMonitoring(String reason) {
        serviceRunning = false;
        mainHandler.removeCallbacks(pollRunnable);
        releaseWakeLock();
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putString(KEY_BACKEND_STATUS, "UNKNOWN")
            .putString(KEY_MESSAGE, "Android background monitoring is stopped.")
            .putString(KEY_SERVICE_STOP_REASON, reason)
            .apply();
        stopForeground(true);
        stopSelf();
    }

    private void releaseWakeLock() {
        if (wakeLock == null) return;
        try {
            if (wakeLock.isHeld()) wakeLock.release();
        } catch (RuntimeException ignored) {
            // The system may already have reclaimed the wake lock.
        }
        wakeLock = null;
    }

    @Override
    public void onTimeout(int startId, int fgsType) {
        stopMonitoring("Android's foreground-service time limit was reached. Start monitoring again from TradeSight.");
    }

    @Override
    public void onDestroy() {
        serviceRunning = false;
        mainHandler.removeCallbacks(pollRunnable);
        releaseWakeLock();
        networkExecutor.shutdownNow();
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putString(KEY_BACKEND_STATUS, "UNKNOWN")
            .putString(KEY_MESSAGE, "Android background monitoring is stopped.")
            .apply();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
