import { startMarketDataRuntime, stopMarketDataRuntime } from "../domain/market-data/runtime";
import {
  enterNativeBackgroundMode,
  enterNativeForegroundMode,
  getNativeMarketMonitorStatus,
} from "./market-monitor";

let installed = false;
let transition = Promise.resolve();

function queueVisibilityTransition(): void {
  const background = document.visibilityState === "hidden";
  transition = transition.then(async () => {
    const status = await getNativeMarketMonitorStatus();
    if (!status.running) {
      // No explicit monitoring session: preserve normal foreground behaviour.
      if (!background) await startMarketDataRuntime();
      return;
    }

    if (background) {
      // Close the Activity-owned feed sockets before the service opens its
      // separate V2 runtime; this is important for SiftingIO's connection cap.
      stopMarketDataRuntime();
      await enterNativeBackgroundMode();
      return;
    }

    // Destroy the service-owned WebView before reconnecting in the Activity.
    await enterNativeForegroundMode();
    await startMarketDataRuntime();
  }).catch((error: unknown) => {
    console.error("TradeSight could not hand market monitoring between app and service", error);
  });
}

/**
 * Install the visibility handoff once. The native service is opt-in and
 * user-visible; when it is active, a second WebView owned by the service
 * runs the exact V2 scanner while the Activity is backgrounded.
 */
export function installNativeBackgroundHandover(): void {
  if (installed) return;
  installed = true;

  if (typeof document === "undefined") {
    void startMarketDataRuntime();
    return;
  }

  document.addEventListener("visibilitychange", queueVisibilityTransition);

  transition = transition.then(async () => {
    const status = await getNativeMarketMonitorStatus();
    if (status.running) await enterNativeForegroundMode();
    await startMarketDataRuntime();
  }).catch((error: unknown) => {
    console.error("TradeSight V2 runtime initialization failed", error);
  });
}
