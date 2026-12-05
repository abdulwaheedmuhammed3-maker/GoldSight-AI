package com.tradesight.app;

import android.content.Context;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.Arrays;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;


@CapacitorPlugin(name = "SecureCredentials")
public final class SecureCredentialsPlugin extends Plugin {
    private static final String PREFS = "tradesight_secure_credentials";
    private static final String KEY_SIFTING = "siftingio_api_key";
    private static final String KEY_DEMO_SESSION = "demo_session_token";
    private static final String KEY_ALIAS = "com.tradesight.app.siftingio.aes";
    private static final String DEMO_KEY_ALIAS = "com.tradesight.app.demo-session.aes";
    private static final int GCM_IV_LENGTH = 12;
    private static final int GCM_TAG_BITS = 128;

    @PluginMethod
    public void clearSiftingIoKey(PluginCall call) {
        try {
            boolean cleared = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE)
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

    @PluginMethod
    public void saveDemoSessionToken(PluginCall call) {
        try {
            String token = call.getString("token");
            if (token == null || token.trim().isEmpty() || token.length() > 2048) {
                call.reject("A valid demo session token is required.");
                return;
            }
            byte[] encrypted = encryptDemoToken(token);
            String stored = Base64.encodeToString(encrypted, Base64.NO_WRAP);
            boolean saved = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit().putString(KEY_DEMO_SESSION, stored).commit();
            if (!saved) throw new IllegalStateException("Encrypted session could not be saved.");
            JSObject result = new JSObject();
            result.put("saved", true);
            call.resolve(result);
        } catch (Exception error) {
            call.reject("Could not securely save the demo session (" + error.getClass().getSimpleName() + ").");
        }
    }

    @PluginMethod
    public void getDemoSessionToken(PluginCall call) {
        try {
            String stored = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .getString(KEY_DEMO_SESSION, null);
            JSObject result = new JSObject();
            if (stored == null || stored.isEmpty()) {
                result.put("token", "");
                call.resolve(result);
                return;
            }
            String token = decryptDemoToken(Base64.decode(stored, Base64.NO_WRAP));
            result.put("token", token);
            call.resolve(result);
        } catch (Exception error) {
            // A broken or invalidated Android Keystore key must not block app startup.
            getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit().remove(KEY_DEMO_SESSION).commit();
            try {
                KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
                keyStore.load(null);
                if (keyStore.containsAlias(DEMO_KEY_ALIAS)) keyStore.deleteEntry(DEMO_KEY_ALIAS);
            } catch (Exception ignored) {
                // Leave the app usable; the next secure save will report if the key remains unavailable.
            }
            JSObject result = new JSObject();
            result.put("token", "");
            call.resolve(result);
        }
    }

    @PluginMethod
    public void clearDemoSessionToken(PluginCall call) {
        try {
            boolean cleared = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit().remove(KEY_DEMO_SESSION).commit();
            KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
            keyStore.load(null);
            if (keyStore.containsAlias(DEMO_KEY_ALIAS)) keyStore.deleteEntry(DEMO_KEY_ALIAS);
            JSObject result = new JSObject();
            result.put("cleared", cleared);
            call.resolve(result);
        } catch (Exception error) {
            call.reject("Could not clear the secure demo session (" + error.getClass().getSimpleName() + ").");
        }
    }

    private SecretKey getOrCreateDemoKey() throws Exception {
        KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
        keyStore.load(null);
        if (keyStore.containsAlias(DEMO_KEY_ALIAS)) {
            return (SecretKey) keyStore.getKey(DEMO_KEY_ALIAS, null);
        }

        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec.Builder(
            DEMO_KEY_ALIAS,
            KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setRandomizedEncryptionRequired(true)
            .build());
        return generator.generateKey();
    }

    private byte[] encryptDemoToken(String token) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, getOrCreateDemoKey());
        byte[] iv = cipher.getIV();
        byte[] ciphertext = cipher.doFinal(token.getBytes(StandardCharsets.UTF_8));
        byte[] output = Arrays.copyOf(iv, iv.length + ciphertext.length);
        System.arraycopy(ciphertext, 0, output, iv.length, ciphertext.length);
        return output;
    }

    private String decryptDemoToken(byte[] encrypted) throws Exception {
        if (encrypted == null || encrypted.length <= GCM_IV_LENGTH) {
            throw new IllegalArgumentException("Invalid encrypted demo session.");
        }
        byte[] iv = Arrays.copyOfRange(encrypted, 0, GCM_IV_LENGTH);
        byte[] ciphertext = Arrays.copyOfRange(encrypted, GCM_IV_LENGTH, encrypted.length);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, getOrCreateDemoKey(), new GCMParameterSpec(GCM_TAG_BITS, iv));
        return new String(cipher.doFinal(ciphertext), StandardCharsets.UTF_8);
    }
}
