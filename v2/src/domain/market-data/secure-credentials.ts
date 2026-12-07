import { Capacitor, registerPlugin } from "@capacitor/core";

export interface BackgroundMarketBridge {
  getSiftingIoKey(): string | null;
  getMt5BridgeToken(): string | null;
  notifyTradeEvent(title: string, body: string, eventId: string): void;
  reportWorkerStatus(status: string): void;
}

declare global {
  interface Window {
    TradeSightBackground?: BackgroundMarketBridge;
  }
}

interface SecureCredentialsPlugin {
  saveSiftingIoKey(options: { apiKey: string }): Promise<{ saved: boolean }>;
  getSiftingIoKey(): Promise<{ apiKey: string | null }>;
  clearSiftingIoKey(): Promise<{ cleared: boolean }>;
  saveMt5BridgeToken(options: { token: string }): Promise<{ saved: boolean }>;
  getMt5BridgeToken(): Promise<{ token: string | null }>;
  clearMt5BridgeToken(): Promise<{ cleared: boolean }>;
}

const SecureCredentials = registerPlugin<SecureCredentialsPlugin>("SecureCredentials");

let memoryMt5BridgeToken: string | null = null;

/** Secure credential persistence is available only in the native Android app. */
export function canPersistMarketCredentials(): boolean {
  return Capacitor.isNativePlatform() && Capacitor.getPlatform() === "android";
}

export async function saveSiftingIoCredential(apiKey: string): Promise<void> {
  if (!canPersistMarketCredentials()) {
    throw new Error("Secure key storage is available in the installed Android app only.");
  }
  const result = await SecureCredentials.saveSiftingIoKey({ apiKey });
  if (!result.saved) throw new Error("Android did not confirm that the SiftingIO key was saved.");
}

export async function readSiftingIoCredential(): Promise<string | null> {
  if (!canPersistMarketCredentials()) {
    // The isolated Android background WebView receives the same Keystore-backed
    // credential through its private, packaged-content-only native bridge.
    return typeof window !== "undefined"
      ? window.TradeSightBackground?.getSiftingIoKey() ?? null
      : null;
  }
  const result = await SecureCredentials.getSiftingIoKey();
  return typeof result.apiKey === "string" && result.apiKey.trim()
    ? result.apiKey
    : null;
}

export async function clearSiftingIoCredential(): Promise<void> {
  if (!canPersistMarketCredentials()) return;
  await SecureCredentials.clearSiftingIoKey();
}

/** Store the paired MT5 token in Android Keystore; browser sessions keep it in memory only. */
export async function saveMt5BridgeCredential(token: string): Promise<void> {
  const clean = token.trim();
  if (clean.length < 40) throw new Error("A valid paired MT5 bridge token is required.");
  memoryMt5BridgeToken = clean;
  if (!canPersistMarketCredentials()) return;
  const result = await SecureCredentials.saveMt5BridgeToken({ token: clean });
  if (!result.saved) throw new Error("Android did not confirm that the MT5 bridge token was saved.");
}

export async function readMt5BridgeCredential(): Promise<string | null> {
  if (!canPersistMarketCredentials()) {
    return typeof window !== "undefined"
      ? window.TradeSightBackground?.getMt5BridgeToken() ?? memoryMt5BridgeToken
      : memoryMt5BridgeToken;
  }
  const result = await SecureCredentials.getMt5BridgeToken();
  const token = typeof result.token === "string" ? result.token.trim() : "";
  return token.length >= 40 ? token : null;
}

export async function clearMt5BridgeCredential(): Promise<void> {
  memoryMt5BridgeToken = null;
  if (!canPersistMarketCredentials()) return;
  await SecureCredentials.clearMt5BridgeToken();
}
