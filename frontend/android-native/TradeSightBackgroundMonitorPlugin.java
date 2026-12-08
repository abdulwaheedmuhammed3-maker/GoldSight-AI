package com.tradesight.app;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

@CapacitorPlugin(name = "TradeSightBackgroundMonitor")
public final class TradeSightBackgroundMonitorPlugin extends Plugin {
    @PluginMethod
    public void start(PluginCall call) {
        try {
            String apiBaseUrl = call.getString("apiBaseUrl");
            if (apiBaseUrl == null || !(apiBaseUrl.startsWith("https://") || apiBaseUrl.startsWith("http://"))) {
                call.reject("A valid TradeSight API base URL is required for background checks.");
                return;
            }
            TradeSightBackgroundMonitorWorker.enable(getContext(), apiBaseUrl);
            call.resolve(status());
        } catch (RuntimeException error) {
            call.reject("Could not schedule V1 Android background checks: " + error.getMessage(), error);
        }
    }

    @PluginMethod
    public void stop(PluginCall call) {
        try {
            TradeSightBackgroundMonitorWorker.disable(getContext());
            call.resolve(status());
        } catch (RuntimeException error) {
            call.reject("Could not stop V1 Android background checks: " + error.getMessage(), error);
        }
    }

    @PluginMethod
    public void getStatus(PluginCall call) {
        call.resolve(status());
    }

    private JSObject status() {
        JSObject result = new JSObject();
        org.json.JSONObject nativeStatus = TradeSightBackgroundMonitorWorker.status(getContext());
        result.put("running", nativeStatus.optBoolean("running", false));
        result.put("backendStatus", nativeStatus.optString("backendStatus", "UNKNOWN"));
        result.put("message", nativeStatus.optString("message", "Background checks have not run yet."));
        result.put("lastPollAt", nativeStatus.optString("lastPollAt", ""));
        result.put("lastCheckedAt", nativeStatus.optString("lastCheckedAt", ""));
        result.put("stopReason", nativeStatus.optString("stopReason", ""));
        return result;
    }
}
