import { Capacitor, registerPlugin } from "@capacitor/core";

export interface BackupFileSaveResult {
  saved: boolean;
  cancelled: boolean;
  fileName?: string;
  bytesWritten?: number;
}

interface BackupFilePlugin {
  save(options: { fileName: string; contents: string }): Promise<BackupFileSaveResult>;
}

const NativeBackupFile = registerPlugin<BackupFilePlugin>("BackupFile");

/** True when the app can show Android's native Create Document dialog. */
export function canSaveBackupToDevice(): boolean {
  return Capacitor.isNativePlatform() && Capacitor.getPlatform() === "android";
}

/**
 * Write an encrypted backup using Android's Storage Access Framework.
 * The user chooses the destination, such as Downloads or a cloud drive.
 */
export async function saveBackupToDevice(
  fileName: string,
  contents: string,
): Promise<BackupFileSaveResult> {
  if (!canSaveBackupToDevice()) {
    throw new Error("Native backup saving is available in the Android APK only.");
  }
  return NativeBackupFile.save({ fileName, contents });
}
