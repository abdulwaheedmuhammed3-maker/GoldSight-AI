import { startMarketDataRuntime } from "./domain/market-data/runtime";
import type { BackgroundMarketBridge } from "./domain/market-data/secure-credentials";

function requireBackgroundBridge(): BackgroundMarketBridge {
  const bridge = window.TradeSightBackground;
  if (!bridge) throw new Error("TradeSight native background bridge is unavailable.");
  return bridge;
}

const bridge = requireBackgroundBridge();

// Capacitor LocalNotifications belongs to the visible Activity WebView. This
// Notification shim routes the same V2 setup/TP/SL alerts through Android's
// native NotificationManager while the dedicated worker WebView is active.
class BackgroundNotification {
  static readonly permission = "granted";

  constructor(title: string, options?: NotificationOptions) {
    bridge.notifyTradeEvent(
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
let heartbeatTimer: number | null = null;

void startMarketDataRuntime()
  .then(() => {
    bridge.reportWorkerStatus("RUNNING");
    bridge.reportWorkerHeartbeat();
    // Native Android restarts this WebView if these heartbeats stop.
    heartbeatTimer = window.setInterval(() => bridge.reportWorkerHeartbeat(), 10_000);
  })
  .catch((error: unknown) => {
    if (heartbeatTimer !== null) window.clearInterval(heartbeatTimer);
    bridge.reportWorkerStatus("FAILED");
    console.error("TradeSight background market engine could not start.", error);
  });

window.addEventListener("error", () => bridge.reportWorkerStatus("ERROR"));
window.addEventListener("unhandledrejection", () => bridge.reportWorkerStatus("ERROR"));
