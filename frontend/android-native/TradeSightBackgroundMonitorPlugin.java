package com.tradesight.app;

import android.content.Intent;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

@CapacitorPlugin(name = "TradeSightBackgroundMonitor")
public final class TradeSightBackgroundMonitorPlugin extends Plugin {
    @PluginMethod
    public void start(PluginCall call) {
        Intent intent = new Intent(getContext(), TradeSightBackgroundMonitorService.class);
        intent.setAction(TradeSightBackgroundMonitorService.ACTION_START);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                getContext().startForegroundService(intent);
            } else {
                getContext().startService(intent);
            }
            new Handler(Looper.getMainLooper()).postDelayed(() -> {
                if (TradeSightBackgroundMonitorService.isRunning()) {
                    call.resolve(status());
                } else {
                    call.reject("Android did not confirm that V1 background monitoring started.");
                }
            }, 300);
        } catch (RuntimeException error) {
            call.reject("Could not start V1 Android background monitoring: " + error.getMessage(), error);
        }
    }

    @PluginMethod
    public void stop(PluginCall call) {
        Intent intent = new Intent(getContext(), TradeSightBackgroundMonitorService.class);
        intent.setAction(TradeSightBackgroundMonitorService.ACTION_STOP);
        try {
            getContext().startService(intent);
            new Handler(Looper.getMainLooper()).postDelayed(() -> call.resolve(status()), 200);
        } catch (RuntimeException error) {
            getContext().stopService(new Intent(getContext(), TradeSightBackgroundMonitorService.class));
            call.resolve(status());
        }
    }

    @PluginMethod
    public void getStatus(PluginCall call) {
        call.resolve(status());
    }

    private JSObject status() {
        JSObject result = new JSObject();
        org.json.JSONObject nativeStatus = TradeSightBackgroundMonitorService.status(getContext());
        result.put("running", TradeSightBackgroundMonitorService.isRunning());
        result.put("backendStatus", nativeStatus.optString("backendStatus", "UNKNOWN"));
        result.put("message", nativeStatus.optString("message", "Server recorder status has not been checked yet."));
        result.put("lastPollAt", nativeStatus.optString("lastPollAt", ""));
        result.put("lastCheckedAt", nativeStatus.optString("lastCheckedAt", ""));
        result.put("stopReason", nativeStatus.optString("stopReason", ""));
        return result;
    }
}
