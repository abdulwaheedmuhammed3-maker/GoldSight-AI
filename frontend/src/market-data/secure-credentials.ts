import { Capacitor, registerPlugin } from "@capacitor/core";

interface SecureCredentialsPlugin {
  clearSiftingIoKey(options?: Record<string, never>): Promise<{ cleared: boolean }>;
  getDemoWriteToken(options?: Record<string, never>): Promise<{ token: string }>;
  setDemoWriteToken(options: { token: string }): Promise<{ saved: boolean }>;
  clearDemoWriteToken(options?: Record<string, never>): Promise<{ cleared: boolean }>;
}

const SecureCredentials = registerPlugin<SecureCredentialsPlugin>("SecureCredentials");

function isAndroidSecureStore(): boolean {
  return Capacitor.isNativePlatform() && Capacitor.getPlatform() === "android";
}

/** Read the shared demo key from Android Keystore-backed encrypted storage. */
export async function readDemoWriteToken(): Promise<string | null> {
  if (!isAndroidSecureStore()) return null;
  const result = await SecureCredentials.getDemoWriteToken({});
  return typeof result.token === "string" && result.token.length > 0 ? result.token : null;
}

/** Store the shared demo key encrypted with a non-exportable Android Keystore key. */
export async function saveDemoWriteToken(token: string): Promise<void> {
  if (!isAndroidSecureStore()) return;
  const result = await SecureCredentials.setDemoWriteToken({ token });
  if (!result.saved) throw new Error("Android did not confirm secure storage of the TradeSight access key.");
}

/** Remove the encrypted demo key and its Android Keystore key. */
export async function clearDemoWriteToken(): Promise<void> {
  if (!isAndroidSecureStore()) return;
  const result = await SecureCredentials.clearDemoWriteToken({});
  if (!result.cleared) throw new Error("Android did not confirm removal of the TradeSight access key.");
}

/** One-time migration cleanup for keys saved by older V1 builds. */
export async function clearSiftingIoCredential(): Promise<void> {
  if (!isAndroidSecureStore()) return;
  const result = await SecureCredentials.clearSiftingIoKey({});
  if (!result.cleared) throw new Error("Android did not confirm removal of the retired SiftingIO key.");
}
