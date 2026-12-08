package com.tradesight.app;

import android.content.Context;
import android.content.SharedPreferences;

import androidx.work.Constraints;
import androidx.work.ExistingPeriodicWorkPolicy;
import androidx.work.ExistingWorkPolicy;
import androidx.work.NetworkType;
import androidx.work.OneTimeWorkRequest;
import androidx.work.PeriodicWorkRequest;
import androidx.work.WorkManager;
import androidx.work.Worker;
import androidx.work.WorkerParameters;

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
import java.util.concurrent.TimeUnit;

/**
 * Low-frequency status checks for the existing server-side recorder.
 *
 * WorkManager owns the schedule so V1 does not keep a CPU wake lock or a
 * long-running dataSync foreground service merely to poll a health endpoint.
 * The backend remains responsible for market scanning and demo management.
 */
public final class TradeSightBackgroundMonitorWorker extends Worker {
    public static final String PERIODIC_WORK_NAME = "tradesight-v1-server-monitor-periodic";
    private static final String IMMEDIATE_WORK_NAME = "tradesight-v1-server-monitor-immediate";
    private static final String API_URL = "https://goldsight-ai-api.onrender.com/api/v1/setups/recorder-status";
    private static final String PREFS = "tradesight_v1_background_monitor";
    private static final String KEY_ENABLED = "enabled";
    private static final String KEY_API_URL = "api_url";
    private static final String KEY_BACKEND_STATUS = "backend_status";
    private static final String KEY_MESSAGE = "message";
    private static final String KEY_LAST_POLL_AT = "last_poll_at";
    private static final String KEY_LAST_CHECKED_AT = "last_checked_at";
    private static final String KEY_STOP_REASON = "service_stop_reason";
    private static final long FRESH_SCAN_LIMIT_SECONDS = 180L;
    private static final long PERIOD_MINUTES = 15L;

    public TradeSightBackgroundMonitorWorker(Context context, WorkerParameters parameters) {
        super(context, parameters);
    }

    private static SharedPreferences preferences(Context context) {
        return context.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private static Constraints networkConstraints() {
        return new Constraints.Builder()
            .setRequiredNetworkType(NetworkType.CONNECTED)
            .build();
    }

    /** Enable a first check immediately and a persistent, battery-aware 15-minute schedule. */
    public static void enable(Context context, String apiBaseUrl) {
        Context appContext = context.getApplicationContext();
        String normalizedBaseUrl = apiBaseUrl.replaceAll("/+$", "");
        String recorderStatusUrl = normalizedBaseUrl + "/api/v1/setups/recorder-status";
        preferences(appContext).edit()
            .putString(KEY_API_URL, recorderStatusUrl)
            .putBoolean(KEY_ENABLED, true)
            .putString(KEY_BACKEND_STATUS, "CHECKING")
            .putString(KEY_MESSAGE, "Background checks are scheduled. Android will run them when network and power conditions allow.")
            .putString(KEY_STOP_REASON, "")
            .apply();

        WorkManager manager = WorkManager.getInstance(appContext);
        PeriodicWorkRequest periodic = new PeriodicWorkRequest.Builder(
            TradeSightBackgroundMonitorWorker.class, PERIOD_MINUTES, TimeUnit.MINUTES
        ).setConstraints(networkConstraints()).build();
        manager.enqueueUniquePeriodicWork(
            PERIODIC_WORK_NAME,
            ExistingPeriodicWorkPolicy.KEEP,
            periodic
        );

        OneTimeWorkRequest immediate = new OneTimeWorkRequest.Builder(
            TradeSightBackgroundMonitorWorker.class
        ).setConstraints(networkConstraints()).build();
        manager.enqueueUniqueWork(IMMEDIATE_WORK_NAME, ExistingWorkPolicy.REPLACE, immediate);
    }

    /** Disable future checks and cancel any queued or currently running monitor work. */
    public static void disable(Context context) {
        Context appContext = context.getApplicationContext();
        preferences(appContext).edit()
            .putBoolean(KEY_ENABLED, false)
            .putString(KEY_BACKEND_STATUS, "UNKNOWN")
            .putString(KEY_MESSAGE, "Android background monitoring is stopped.")
            .putString(KEY_STOP_REASON, "Stopped by user.")
            .apply();

        WorkManager manager = WorkManager.getInstance(appContext);
        manager.cancelUniqueWork(PERIODIC_WORK_NAME);
        manager.cancelUniqueWork(IMMEDIATE_WORK_NAME);
    }

    public static JSONObject status(Context context) {
        SharedPreferences prefs = preferences(context);
        JSONObject result = new JSONObject();
        try {
            result.put("running", prefs.getBoolean(KEY_ENABLED, false));
            result.put("backendStatus", prefs.getString(KEY_BACKEND_STATUS, "UNKNOWN"));
            result.put("message", prefs.getString(KEY_MESSAGE, "Background checks have not run yet."));
            result.put("lastPollAt", prefs.getString(KEY_LAST_POLL_AT, ""));
            result.put("lastCheckedAt", prefs.getString(KEY_LAST_CHECKED_AT, ""));
            result.put("stopReason", prefs.getString(KEY_STOP_REASON, ""));
        } catch (Exception ignored) {
            // JSONObject.put is not expected to fail for these primitive values.
        }
        return result;
    }

    @Override
    public Result doWork() {
        Context context = getApplicationContext();
        SharedPreferences prefs = preferences(context);
        if (!prefs.getBoolean(KEY_ENABLED, false)) return Result.success();

        String lastPollAt = prefs.getString(KEY_LAST_POLL_AT, "");
        String backendStatus;
        String message;

        HttpURLConnection connection = null;
        try {
            String apiUrl = prefs.getString(KEY_API_URL, API_URL);
            connection = (HttpURLConnection) new URL(apiUrl).openConnection();
            connection.setRequestMethod("GET");
            connection.setConnectTimeout(12_000);
            connection.setReadTimeout(12_000);
            connection.setUseCaches(false);
            connection.setRequestProperty("Accept", "application/json");
            connection.setRequestProperty("Cache-Control", "no-cache");

            int responseCode = connection.getResponseCode();
            if (responseCode < 200 || responseCode >= 300) {
                throw new IllegalStateException("Server returned HTTP " + responseCode);
            }

            StringBuilder body = new StringBuilder();
            try (InputStream stream = connection.getInputStream();
                 BufferedReader reader = new BufferedReader(new InputStreamReader(stream, "UTF-8"))) {
                String line;
                while ((line = reader.readLine()) != null) body.append(line);
            }

            JSONObject payload = new JSONObject(body.toString());
            boolean enabled = payload.optBoolean("enabled", false);
            boolean running = payload.optBoolean("running", false);
            boolean historyReady = payload.optBoolean("history_store_initialized", false);
            String receivedLastPollAt = payload.optString("last_poll_at", "");
            if (!receivedLastPollAt.isEmpty()) lastPollAt = receivedLastPollAt;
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
        } catch (Exception error) {
            backendStatus = "OFFLINE";
            message = "Could not reach the TradeSight server scanner: " + error.getClass().getSimpleName();
        } finally {
            if (connection != null) connection.disconnect();
        }

        // A stop action may race a currently executing worker. Never restore an
        // enabled-looking status after the user has explicitly stopped monitoring.
        if (!prefs.getBoolean(KEY_ENABLED, false)) return Result.success();

        prefs.edit()
            .putString(KEY_BACKEND_STATUS, backendStatus)
            .putString(KEY_MESSAGE, message)
            .putString(KEY_LAST_POLL_AT, lastPollAt)
            .putString(KEY_LAST_CHECKED_AT, nowIso())
            .apply();
        return Result.success();
    }

    private static long ageSeconds(String isoTimestamp) {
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

    private static String nowIso() {
        SimpleDateFormat formatter = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        formatter.setTimeZone(TimeZone.getTimeZone("UTC"));
        return formatter.format(new Date());
    }
}
