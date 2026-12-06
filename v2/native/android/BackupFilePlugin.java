package com.tradesight.mobile;

import android.app.Activity;
import android.content.ContentResolver;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;

import androidx.activity.result.ActivityResult;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.ActivityCallback;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

/**
 * Saves encrypted TradeSight backups through Android's Storage Access Framework.
 * It reads the selected document back and checks the provider-reported size
 * before reporting a successful save.
 */
@CapacitorPlugin(name = "BackupFile")
public final class BackupFilePlugin extends Plugin {

    @PluginMethod
    public void save(PluginCall call) {
        String fileName = call.getString("fileName");
        String contents = call.getString("contents");
        if (fileName == null || fileName.trim().isEmpty() || contents == null || contents.isEmpty()) {
            call.reject("A backup filename and non-empty encrypted backup contents are required.");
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
        if (contents == null || contents.isEmpty() || destination == null) {
            call.reject("Android did not return a valid backup destination or encrypted contents were empty.");
            return;
        }

        try {
            ContentResolver resolver = getContext().getContentResolver();
            byte[] expectedBytes = contents.getBytes(StandardCharsets.UTF_8);

            try (OutputStream output = resolver.openOutputStream(destination, "wt")) {
                if (output == null) throw new IllegalStateException("Android could not open the selected destination.");
                output.write(expectedBytes);
                output.flush();
            }

            byte[] verifiedBytes;
            try (InputStream input = resolver.openInputStream(destination);
                 ByteArrayOutputStream buffer = new ByteArrayOutputStream()) {
                if (input == null) throw new IllegalStateException("Android could not read the saved backup back for verification.");
                byte[] chunk = new byte[8192];
                int count;
                while ((count = input.read(chunk)) != -1) {
                    buffer.write(chunk, 0, count);
                }
                verifiedBytes = buffer.toByteArray();
            }

            if (verifiedBytes.length == 0 || !Arrays.equals(expectedBytes, verifiedBytes)) {
                throw new IllegalStateException(
                    "The saved file content did not match. Expected " +
                    expectedBytes.length + " bytes but read back " + verifiedBytes.length + " bytes."
                );
            }

            // Some Android document providers can return a readable stream while
            // still reporting a zero-byte document in Downloads. Check the actual
            // metadata too, so the app never labels that placeholder as a complete
            // backup. A missing SIZE column is reported separately and does not
            // invalidate a byte-for-byte content read-back.
            long providerSizeBytes = -1L;
            try (Cursor cursor = resolver.query(
                destination,
                new String[] { OpenableColumns.SIZE },
                null,
                null,
                null
            )) {
                if (cursor != null && cursor.moveToFirst()) {
                    int sizeColumn = cursor.getColumnIndex(OpenableColumns.SIZE);
                    if (sizeColumn >= 0 && !cursor.isNull(sizeColumn)) {
                        providerSizeBytes = cursor.getLong(sizeColumn);
                    }
                }
            }

            if (providerSizeBytes >= 0 && providerSizeBytes != expectedBytes.length) {
                throw new IllegalStateException(
                    "Android storage reports " + providerSizeBytes +
                    " bytes, but TradeSight wrote and read back " + expectedBytes.length +
                    " bytes. The selected storage provider did not save the file size correctly. " +
                    "Choose Downloads or another local device folder."
                );
            }

            JSObject saved = new JSObject();
            saved.put("saved", true);
            saved.put("cancelled", false);
            saved.put("fileName", call.getString("fileName", "tradesight-backup.json"));
            saved.put("bytesWritten", verifiedBytes.length);
            saved.put("providerSizeBytes", providerSizeBytes);
            saved.put("providerSizeAvailable", providerSizeBytes >= 0);
            saved.put("verified", true);
            call.resolve(saved);
        } catch (Exception error) {
            call.reject("TradeSight could not verify the backup at the selected location: " +
                error.getMessage(), error);
        }
    }
}
