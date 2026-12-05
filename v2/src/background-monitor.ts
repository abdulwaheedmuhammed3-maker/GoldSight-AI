import { startMarketDataRuntime } from "./domain/market-data/runtime";

interface BackgroundMarketBridge {
  getSiftingIoKey(): string | null;
  notifyTradeEvent(title: string, body: string, eventId: string): void;
  reportWorkerStatus(status: string): void;
}

declare global {
  interface Window {
    TradeSightBackground?: BackgroundMarketBridge;
  }
}

const bridge = window.TradeSightBackground;
if (!bridge) {
  throw new Error("TradeSight native background bridge is unavailable.");
}

// Capacitor LocalNotifications belongs to the visible Activity WebView. This
// Notification shim routes the same V2 setup/TP/SL alerts through Android's
// native NotificationManager while the dedicated worker WebView is active.
class BackgroundNotification {
  static readonly permission = "granted";

  constructor(title: string, options?: NotificationOptions) {
    bridge?.notifyTradeEvent(
      title,
      options?.body ?? "",
      options?.tag ?? title,
    );
  }
}

Object.defineProperty(window, "Notification", {
  configurable: true,
  writable: false,
  value: BackgroundNotification,
});

bridge.reportWorkerStatus("INITIALIZING");
void startMarketDataRuntime()
  .then(() => bridge.reportWorkerStatus("RUNNING"))
  .catch((error: unknown) => {
    bridge.reportWorkerStatus("FAILED");
    console.error("TradeSight background market engine could not start.", error);
  });

window.addEventListener("error", () => bridge.reportWorkerStatus("ERROR"));
window.addEventListener("unhandledrejection", () => bridge.reportWorkerStatus("ERROR"));
