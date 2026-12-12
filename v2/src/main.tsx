import React from "react";
import ReactDOM from "react-dom/client";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "@fontsource/dm-sans/600.css";
import "@fontsource/dm-sans/700.css";
import "@fontsource/dm-sans/800.css";
import "@fontsource/manrope/400.css";
import "@fontsource/manrope/500.css";
import "@fontsource/manrope/600.css";
import "@fontsource/manrope/700.css";
import "@fontsource/manrope/800.css";
import App from "./App";
import {
  pauseMarketDataRuntime,
  resumeMarketDataRuntime,
  startMarketDataRuntime,
} from "./domain/market-data/runtime";
import {
  getNativeMarketMonitorStatus,
  stopNativeBackgroundWorker,
  startNativeBackgroundWorker,
} from "./native/market-monitor";
import "./styles.css";

const rootElement = document.getElementById("root");
if (!rootElement) {
  throw new Error("TradeSight root element was not found.");
}

let lifecycleTransition: Promise<void> = Promise.resolve();

function handleVisibilityChange(): void {
  lifecycleTransition = lifecycleTransition.then(async () => {
    if (document.visibilityState === "hidden") {
      const status = await getNativeMarketMonitorStatus().catch(() => null);
      if (!status?.running) return;

      // Release the foreground runtime's provider sockets before the service
      // creates its headless runtime. This is essential for SiftingIO accounts
      // with a single-connection allowance.
      pauseMarketDataRuntime();
      const workerStarting = status.workerStatus === "STARTING" || status.workerStatus === "INITIALIZING";
      if (!status.workerRunning && !workerStarting) {
        try {
          if (status.workerStatus === "FAILED" || status.workerStatus === "ERROR" ||
              status.workerStatus === "RENDERER_STOPPED") {
            await stopNativeBackgroundWorker();
          }
          await startNativeBackgroundWorker();
        } catch (error) {
          await resumeMarketDataRuntime();
          console.error("TradeSight could not hand monitoring to Android.", error);
        }
      }
      return;
    }

    const status = await getNativeMarketMonitorStatus().catch(() => null);
    const workerMayBeActive = Boolean(status &&
      status.workerStatus !== "STOPPED" &&
      status.workerStatus !== "SERVICE_STOPPED" &&
      status.workerStatus !== "UNAVAILABLE");
    if (status?.running && (status.workerRunning || workerMayBeActive)) {
      await stopNativeBackgroundWorker().catch((error: unknown) => {
        console.error("TradeSight could not stop the background worker cleanly.", error);
      });
    }
    await resumeMarketDataRuntime();
  }).catch((error: unknown) => {
    console.error("TradeSight app lifecycle handoff failed.", error);
  });
}

document.addEventListener("visibilitychange", handleVisibilityChange);
window.addEventListener("pageshow", handleVisibilityChange);

async function requestDurableLocalStorage(): Promise<void> {
  // IndexedDB is still used for the full local workspace. Ask Chromium for
  // persistent-origin treatment where supported; Android's native demo
  // snapshot remains the second copy for the account and positions.
  if (!("storage" in navigator) || typeof navigator.storage.persist !== "function") return;
  try {
    const alreadyPersistent = typeof navigator.storage.persisted === "function"
      ? await navigator.storage.persisted()
      : false;
    if (!alreadyPersistent) {
      const granted = await navigator.storage.persist();
      if (!granted) console.warn("TradeSight browser storage was not granted persistent status.");
    }
  } catch (error) {
    // StorageManager.persist() is not implemented by every WebView version.
    console.warn("TradeSight could not request persistent browser storage.", error);
  }
}

void requestDurableLocalStorage();

async function initializeForegroundRuntime(): Promise<void> {
  // If Android recreated the Activity while the service worker survived, stop
  // that worker first so the visible app never competes for live provider feeds.
  const status = await getNativeMarketMonitorStatus().catch(() => null);
  const workerMayBeActive = Boolean(status &&
    status.workerStatus !== "STOPPED" &&
    status.workerStatus !== "SERVICE_STOPPED" &&
    status.workerStatus !== "UNAVAILABLE");
  if (status?.running && (status.workerRunning || workerMayBeActive)) await stopNativeBackgroundWorker();
  await startMarketDataRuntime();
}

void initializeForegroundRuntime();

if (import.meta.env.PROD && "serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    const serviceWorkerUrl = import.meta.env.BASE_URL + "sw.js";
    void navigator.serviceWorker.register(serviceWorkerUrl, {
      scope: import.meta.env.BASE_URL,
    }).catch((error: unknown) => {
      console.warn("TradeSight offline app shell registration failed", error);
    });
  });
}

ReactDOM.createRoot(rootElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
