package com.tradesight.mobile;

import android.util.AtomicFile;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.FileNotFoundException;
import java.nio.charset.StandardCharsets;

/**
 * Atomic app-private recovery copy for the V2 demo account.
 *
 * IndexedDB remains the browser/WebView store. This copy lives in the native
 * application files directory, outside the Chromium WebView profile, so an
 * IndexedDB profile eviction cannot silently erase the demo account.
 */
@CapacitorPlugin(name = "DeviceData")
public final class DeviceDataPlugin extends Plugin {
    private static final String FILE_NAME = "tradesight-v2-demo-account.json";
    private static final int MAX_BYTES = 64 * 1024 * 1024;

    private AtomicFile snapshotFile() {
        File directory = new File(getContext().getFilesDir(), "tradesight-device-data");
        if (!directory.exists() && !directory.mkdirs()) {
            throw new IllegalStateException("Could not create TradeSight's private data directory.");
        }
        return new AtomicFile(new File(directory, FILE_NAME));
    }

    @PluginMethod
    public void loadDemoAccountSnapshot(PluginCall call) {
        try {
            AtomicFile file = snapshotFile();
            byte[] contents;
            try (FileInputStream input = file.openRead();
                 ByteArrayOutputStream output = new ByteArrayOutputStream()) {
                byte[] buffer = new byte[8192];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    output.write(buffer, 0, count);
                    if (output.size() > MAX_BYTES) {
                        throw new IllegalStateException("The saved TradeSight recovery copy is unexpectedly large.");
                    }
                }
                contents = output.toByteArray();
            }

            JSObject result = new JSObject();
            result.put("found", true);
            result.put("contents", new String(contents, StandardCharsets.UTF_8));
            call.resolve(result);
        } catch (FileNotFoundException missing) {
            JSObject result = new JSObject();
            result.put("found", false);
            call.resolve(result);
        } catch (Exception error) {
            call.reject("TradeSight could not read its native demo-account recovery copy: " +
                error.getMessage(), error);
        }
    }

    @PluginMethod
    public void saveDemoAccountSnapshot(PluginCall call) {
        String contents = call.getString("contents");
        if (contents == null || contents.isEmpty()) {
            call.reject("A non-empty demo-account snapshot is required.");
            return;
        }

        byte[] bytes = contents.getBytes(StandardCharsets.UTF_8);
        if (bytes.length > MAX_BYTES) {
            call.reject("The demo-account recovery copy exceeds the 64 MB safety limit.");
            return;
        }

        AtomicFile file;
        FileOutputStream output = null;
        try {
            file = snapshotFile();
            output = file.startWrite();
            output.write(bytes);
            output.flush();
            output.getFD().sync();
            file.finishWrite(output);

            JSObject result = new JSObject();
            result.put("saved", true);
            result.put("bytesWritten", bytes.length);
            call.resolve(result);
        } catch (Exception error) {
            if (output != null) {
                try {
                    snapshotFile().failWrite(output);
                } catch (Exception ignored) {
                    // Keep the original write failure for the caller.
                }
            }
            call.reject("TradeSight could not save its native demo-account recovery copy: " +
                error.getMessage(), error);
        }
    }
}
