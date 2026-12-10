package com.tradesight.app;

import android.content.Context;
import android.os.Build;
import android.os.CancellationSignal;
import android.hardware.biometrics.BiometricPrompt;
import android.hardware.biometrics.BiometricManager;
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
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

@CapacitorPlugin(name = "SecureCredentials")
public final class SecureCredentialsPlugin extends Plugin {
    private static final String PREFS = "tradesight_secure_credentials";
    private static final String KEY_SIFTING = "siftingio_api_key";
    private static final String SIFTING_KEY_ALIAS = "com.tradesight.app.siftingio.aes";

    private static final String DEMO_CIPHERTEXT = "demo_write_token_ciphertext_v1";
    private static final String DEMO_IV = "demo_write_token_iv_v1";
    private static final String DEMO_KEY_ALIAS = "com.tradesight.app.demo.write.aes.v1";
    private static final String ANDROID_KEYSTORE = "AndroidKeyStore";
    private static final String BIOMETRIC_ENABLED = "tradesight_biometric_unlock_enabled_v1";
    private volatile boolean biometricAuthenticated = false;

    private boolean hasAvailableBiometricAuthenticator() {
        // FingerprintManager was removed from current Android SDK surfaces.
        // BiometricManager is the platform-supported availability API from Android 10.
        if (Build.VERSION.SDK_INT < 29) return false;
        BiometricManager manager = getContext().getSystemService(BiometricManager.class);
        if (manager == null) return false;
        if (Build.VERSION.SDK_INT >= 30) {
            return manager.canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_STRONG)
                == BiometricManager.BIOMETRIC_SUCCESS;
        }
        return manager.canAuthenticate() == BiometricManager.BIOMETRIC_SUCCESS;
    }

    @PluginMethod
    public void isBiometricUnlockEnabled(PluginCall call) {
        boolean enabled = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getBoolean(BIOMETRIC_ENABLED, false);
        JSObject result = new JSObject();
        result.put("enabled", enabled);
        result.put("available", Build.VERSION.SDK_INT >= 29 && hasAvailableBiometricAuthenticator());
        call.resolve(result);
    }

    @PluginMethod
    public void setBiometricUnlockEnabled(PluginCall call) {
        boolean enabled = call.getBoolean("enabled", false);
        if (enabled && (Build.VERSION.SDK_INT < 29 || !hasAvailableBiometricAuthenticator())) {
            call.reject("This device does not have an enrolled fingerprint supported by TradeSight.");
            return;
        }
        boolean saved = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putBoolean(BIOMETRIC_ENABLED, enabled).commit();
        if (!saved) {
            call.reject("TradeSight could not save the fingerprint preference.");
            return;
        }
        if (!enabled) biometricAuthenticated = false;
        JSObject result = new JSObject();
        result.put("enabled", enabled);
        call.resolve(result);
    }

    @PluginMethod
    public void authenticateBiometric(PluginCall call) {
        if (Build.VERSION.SDK_INT < 29 || !hasAvailableBiometricAuthenticator()) {
            call.reject("No enrolled fingerprint is available on this Android device.");
            return;
        }
        try {
            BiometricPrompt prompt = new BiometricPrompt.Builder(getContext())
                .setTitle("Unlock TradeSight")
                .setSubtitle("Confirm your identity with your fingerprint")
                .setDescription("Your PIN remains available as a fallback.")
                .setNegativeButton("Use PIN", getContext().getMainExecutor(),
                    (dialog, which) -> {
                        biometricAuthenticated = false;
                        call.reject("Fingerprint unlock was cancelled.");
                    })
                .build();
            CancellationSignal cancellation = new CancellationSignal();
            prompt.authenticate(cancellation, getContext().getMainExecutor(),
                new BiometricPrompt.AuthenticationCallback() {
                    @Override
                    public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                        biometricAuthenticated = true;
                        JSObject response = new JSObject();
                        response.put("authenticated", true);
                        call.resolve(response);
                    }

                    @Override
                    public void onAuthenticationError(int errorCode, CharSequence errString) {
                        biometricAuthenticated = false;
                        call.reject("Fingerprint verification failed. Use your PIN to sign in.");
                    }
                });
        } catch (Exception error) {
            biometricAuthenticated = false;
            call.reject("Android could not start fingerprint unlock (" + error.getClass().getSimpleName() + ").");
        }
    }

    private SecretKey getOrCreateDemoKey() throws Exception {
        KeyStore keyStore = KeyStore.getInstance(ANDROID_KEYSTORE);
        keyStore.load(null);
        if (keyStore.containsAlias(DEMO_KEY_ALIAS)) {
            return (SecretKey) keyStore.getKey(DEMO_KEY_ALIAS, null);
        }

        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE);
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

    @PluginMethod
    public void getDemoWriteToken(PluginCall call) {
        try {
            android.content.SharedPreferences prefs = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            if (prefs.getBoolean(BIOMETRIC_ENABLED, false) && !biometricAuthenticated) {
                call.reject("Fingerprint verification is required before reading the saved TradeSight session.");
                return;
            }
            String ciphertext = prefs.getString(DEMO_CIPHERTEXT, null);
            String encodedIv = prefs.getString(DEMO_IV, null);
            String token = "";
            if (ciphertext != null && encodedIv != null) {
                byte[] iv = Base64.decode(encodedIv, Base64.NO_WRAP);
                byte[] encrypted = Base64.decode(ciphertext, Base64.NO_WRAP);
                Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
                cipher.init(Cipher.DECRYPT_MODE, getOrCreateDemoKey(), new GCMParameterSpec(128, iv));
                token = new String(cipher.doFinal(encrypted), StandardCharsets.UTF_8);
            }
            JSObject result = new JSObject();
            result.put("token", token);
            call.resolve(result);
        } catch (Exception error) {
            // A restored device, invalidated Keystore entry or corrupt ciphertext must
            // not permanently lock the user out. Remove only this encrypted token and
            // allow the app to request the key again on its next authenticated call.
            try {
                boolean cleared = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                    .edit().remove(DEMO_CIPHERTEXT).remove(DEMO_IV).commit();
                if (!cleared) throw new IllegalStateException("Could not clear the unreadable encrypted token.");
                KeyStore keyStore = KeyStore.getInstance(ANDROID_KEYSTORE);
                keyStore.load(null);
                if (keyStore.containsAlias(DEMO_KEY_ALIAS)) keyStore.deleteEntry(DEMO_KEY_ALIAS);
                JSObject result = new JSObject();
                result.put("token", "");
                result.put("recovered", true);
                call.resolve(result);
            } catch (Exception cleanupError) {
                call.reject("Could not recover secure TradeSight access storage (" + cleanupError.getClass().getSimpleName() + ").");
            }
        }
    }

    @PluginMethod
    public void setDemoWriteToken(PluginCall call) {
        try {
            String token = call.getString("token");
            if (token == null || token.trim().isEmpty()) {
                call.reject("A non-empty TradeSight access key is required.");
                return;
            }
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, getOrCreateDemoKey());
            byte[] encrypted = cipher.doFinal(token.getBytes(StandardCharsets.UTF_8));
            android.content.SharedPreferences prefs = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            boolean saved = prefs.edit()
                .putString(DEMO_CIPHERTEXT, Base64.encodeToString(encrypted, Base64.NO_WRAP))
                .putString(DEMO_IV, Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP))
                .commit();
            if (!saved) throw new IllegalStateException("Encrypted credential could not be saved.");
            JSObject result = new JSObject();
            result.put("saved", true);
            call.resolve(result);
        } catch (Exception error) {
            call.reject("Could not encrypt and save the TradeSight access key (" + error.getClass().getSimpleName() + ").");
        }
    }

    @PluginMethod
    public void clearDemoWriteToken(PluginCall call) {
        try {
            boolean cleared = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit().remove(DEMO_CIPHERTEXT).remove(DEMO_IV).commit();
            if (!cleared) throw new IllegalStateException("Encrypted credential preferences could not be cleared.");
            biometricAuthenticated = false;
            KeyStore keyStore = KeyStore.getInstance(ANDROID_KEYSTORE);
            keyStore.load(null);
            if (keyStore.containsAlias(DEMO_KEY_ALIAS)) keyStore.deleteEntry(DEMO_KEY_ALIAS);
            JSObject result = new JSObject();
            result.put("cleared", true);
            call.resolve(result);
        } catch (Exception error) {
            call.reject("Could not clear the TradeSight access key (" + error.getClass().getSimpleName() + ").");
        }
    }

    /** One-time migration cleanup for keys saved by older V1 builds. */
    @PluginMethod
    public void clearSiftingIoKey(PluginCall call) {
        try {
            boolean cleared = getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit().remove(KEY_SIFTING).commit();
            if (!cleared) throw new IllegalStateException("Saved credential preferences could not be cleared.");
            KeyStore keyStore = KeyStore.getInstance(ANDROID_KEYSTORE);
            keyStore.load(null);
            if (keyStore.containsAlias(SIFTING_KEY_ALIAS)) keyStore.deleteEntry(SIFTING_KEY_ALIAS);
            JSObject result = new JSObject();
            result.put("cleared", true);
            call.resolve(result);
        } catch (Exception error) {
            call.reject("Could not clear the retired SiftingIO credential (" + error.getClass().getSimpleName() + ").");
        }
    }
}
