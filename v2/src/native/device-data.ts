import { Capacitor, registerPlugin } from "@capacitor/core";
import type { DemoAccountSnapshot } from "../domain/trades/demo-trading";

interface NativeDeviceDataPlugin {
  loadDemoAccountSnapshot(): Promise<{
    found: boolean;
    contents?: string;
  }>;
  saveDemoAccountSnapshot(options: {
    contents: string;
  }): Promise<{
    saved: boolean;
    bytesWritten: number;
  }>;
}

const NativeDeviceData = registerPlugin<NativeDeviceDataPlugin>("DeviceData");

const SNAPSHOT_FORMAT = "tradesight-v2-demo-account";
const SNAPSHOT_VERSION = 1;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Read the app-private Android recovery copy. This is deliberately separate
 * from WebView IndexedDB and is never sent to a backend.
 */
export async function loadNativeDemoAccountSnapshot(): Promise<DemoAccountSnapshot | null> {
  if (!Capacitor.isNativePlatform()) return null;

  const stored = await NativeDeviceData.loadDemoAccountSnapshot();
  if (!stored.found) return null;
  if (typeof stored.contents !== "string" || stored.contents.length === 0) {
    throw new Error("The native TradeSight demo-account recovery copy is empty.");
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(stored.contents);
  } catch {
    throw new Error("The native TradeSight demo-account recovery copy is damaged. It has been left untouched.");
  }

  if (
    !isRecord(parsed) ||
    parsed.format !== SNAPSHOT_FORMAT ||
    parsed.version !== SNAPSHOT_VERSION ||
    !isRecord(parsed.snapshot) ||
    !Array.isArray(parsed.snapshot.positions)
  ) {
    throw new Error("The native TradeSight demo-account recovery copy has an unsupported format. It has been left untouched.");
  }

  return {
    account: isRecord(parsed.snapshot.account)
      ? parsed.snapshot.account as unknown as DemoAccountSnapshot["account"]
      : null,
    positions: parsed.snapshot.positions as DemoAccountSnapshot["positions"],
  };
}

export async function saveNativeDemoAccountSnapshot(snapshot: DemoAccountSnapshot): Promise<void> {
  if (!Capacitor.isNativePlatform()) return;

  const contents = JSON.stringify({
    format: SNAPSHOT_FORMAT,
    version: SNAPSHOT_VERSION,
    savedAtMs: Date.now(),
    snapshot,
  });
  const result = await NativeDeviceData.saveDemoAccountSnapshot({ contents });
  if (!result.saved || result.bytesWritten !== new TextEncoder().encode(contents).byteLength) {
    throw new Error("TradeSight could not verify its native demo-account recovery copy.");
  }
}
