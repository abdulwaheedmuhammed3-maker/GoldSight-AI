package com.tradesight.mobile;

import android.content.Intent;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

@CapacitorPlugin(name = "MarketMonitor")
public final class MarketMonitorPlugin extends Plugin {

    // Capacitor plugin calls may run off the UI thread. Keep worker WebView
    // lifecycle operations serialized on Android's main looper.
    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    @PluginMethod
    public void start(PluginCall call) {
        String title = call.getString("title", "TradeSight monitoring active");
        String body = call.getString("body", "Background market engine is ready when TradeSight is minimized.");

        Intent intent = new Intent(getContext(), MarketMonitorService.class);
        intent.setAction(MarketMonitorService.ACTION_START);
        intent.putExtra(MarketMonitorService.EXTRA_TITLE, title);
        intent.putExtra(MarketMonitorService.EXTRA_BODY, body);

        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                getContext().startForegroundService(intent);
            } else {
                getContext().startService(intent);
            }
            Handler handler = new Handler(Looper.getMainLooper());
            handler.postDelayed(() -> {
                if (MarketMonitorService.isRunning(getContext())) {
                    call.resolve(status());
                } else {
                    call.reject("Android did not confirm that background monitoring started.");
                }
            }, 200);
        } catch (RuntimeException error) {
            call.reject("Could not start the Android monitoring service: " + error.getMessage(), error);
        }
    }

    @PluginMethod
    public void startWorker(PluginCall call) {
        mainHandler.post(() -> {
            if (!MarketMonitorService.isRunning(getContext())) {
                call.reject("Start background monitoring before minimizing TradeSight.");
                return;
            }
            MarketMonitorService service = MarketMonitorService.getInstance();
            if (service == null) {
                call.reject("Android's monitoring service is not available.");
                return;
            }
            try {
                service.startWorkerNow();
                call.resolve(status());
            } catch (RuntimeException error) {
                call.reject("Could not start the background market engine: " + error.getMessage(), error);
            }
        });
    }

    @PluginMethod
    public void stopWorker(PluginCall call) {
        mainHandler.post(() -> {
            MarketMonitorService service = MarketMonitorService.getInstance();
            if (service == null) {
                call.resolve(status());
                return;
            }
            try {
                service.stopWorkerNow();
                call.resolve(status());
            } catch (RuntimeException error) {
                call.reject("Could not stop the background market engine: " + error.getMessage(), error);
            }
        });
    }

    @PluginMethod
    public void stop(PluginCall call) {
        Intent intent = new Intent(getContext(), MarketMonitorService.class);
        intent.setAction(MarketMonitorService.ACTION_STOP);
        try {
            getContext().startService(intent);
        } catch (RuntimeException ignored) {
            getContext().stopService(new Intent(getContext(), MarketMonitorService.class));
        }
        call.resolve(status());
    }

    @PluginMethod
    public void getStatus(PluginCall call) {
        call.resolve(status());
    }

    private JSObject status() {
        JSObject result = new JSObject();
        result.put("running", MarketMonitorService.isRunning(getContext()));
        long startedAt = MarketMonitorService.getStartedAt(getContext());
        result.put("startedAtMs", startedAt > 0 ? startedAt : null);
        result.put("stopReason", MarketMonitorService.getStopReason(getContext()));
        result.put("workerRunning", MarketMonitorService.isWorkerRunning(getContext()));
        result.put("workerStatus", MarketMonitorService.getWorkerStatus(getContext()));
        return result;
    }
}