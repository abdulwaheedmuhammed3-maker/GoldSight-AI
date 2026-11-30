package com.tradesight.mobile;

import android.app.Activity;
import android.content.ContentResolver;
import android.content.Intent;
import android.net.Uri;

import androidx.activity.result.ActivityResult;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.ActivityCallback;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.io.OutputStream;
import java.nio.charset.StandardCharsets;

/**
 * Saves encrypted TradeSight backups through Android's Storage Access Framework.
 * The user explicitly chooses the destination (for example, Downloads or Drive).
 */
@CapacitorPlugin(name = "BackupFile")
public final class BackupFilePlugin extends Plugin {

    @PluginMethod
    public void save(PluginCall call) {
        String fileName = call.getString("fileName");
        String contents = call.getString("contents");
        if (fileName == null || fileName.trim().isEmpty() || contents == null) {
            call.reject("A backup filename and encrypted backup contents are required.");
            return;
        }

        String safeFileName = fileName.replaceAll("[\\\\/:*?\"<>|]", "_");
        Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("application/json");
        intent.putExtra(Intent.EXTRA_TITLE, safeFileName);
        startActivityForResult(call, intent, "saveResult");
    }

    @ActivityCallback
    private void saveResult(PluginCall call, ActivityResult result) {
        if (call == null) return;

        if (result.getResultCode() != Activity.RESULT_OK || result.getData() == null ||
            result.getData().getData() == null) {
            JSObject cancelled = new JSObject();
            cancelled.put("saved", false);
            cancelled.put("cancelled", true);
            call.resolve(cancelled);
            return;
        }

        String contents = call.getString("contents");
        Uri destination = result.getData().getData();
        if (contents == null || destination == null) {
            call.reject("Android did not return a valid backup destination.");
            return;
        }

        try {
            ContentResolver resolver = getContext().getContentResolver();
            try (OutputStream output = resolver.openOutputStream(destination, "wt")) {
                if (output == null) throw new IllegalStateException("Android could not open the selected destination.");
                output.write(contents.getBytes(StandardCharsets.UTF_8));
                output.flush();
            }

            JSObject saved = new JSObject();
            saved.put("saved", true);
            saved.put("cancelled", false);
            saved.put("fileName", call.getString("fileName", "tradesight-backup.json"));
            saved.put("bytesWritten", contents.getBytes(StandardCharsets.UTF_8).length);
            call.resolve(saved);
        } catch (Exception error) {
            call.reject("TradeSight could not save the backup to the selected location: " +
                error.getMessage(), error);
        }
    }
}
