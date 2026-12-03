package com.tradesight.app;

import android.content.SharedPreferences;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.security.KeyStore;


@CapacitorPlugin(name = "SecureCredentials")
public final class SecureCredentialsPlugin extends Plugin {
    private static final String PREFS = "tradesight_secure_credentials";
    private static final String KEY_SIFTING = "siftingio_api_key";
    private static final String KEY_ALIAS = "com.tradesight.app.siftingio.aes";

    @PluginMethod
    public void clearSiftingIoKey(PluginCall call) {
        try {
            boolean cleared = getContext().getSharedPreferences(PREFS, android.content.Context.MODE_PRIVATE)
                .edit().remove(KEY_SIFTING).commit();
            if (!cleared) throw new IllegalStateException("Saved credential preferences could not be cleared.");
            KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
            keyStore.load(null);
            if (keyStore.containsAlias(KEY_ALIAS)) keyStore.deleteEntry(KEY_ALIAS);
            JSObject result = new JSObject();
            result.put("cleared", true);
            call.resolve(result);
        } catch (Exception error) {
            call.reject("Could not clear the retired SiftingIO credential (" + error.getClass().getSimpleName() + ").");
        }
    }

}
