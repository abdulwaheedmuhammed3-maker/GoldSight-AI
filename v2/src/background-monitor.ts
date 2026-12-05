import { startMarketDataRuntime } from "./domain/market-data/runtime";

declare global {
  interface Window {
    TradeSightNative?: {
      setEngineState?: (state: string) => void;
    };
  }
}

function setState(state: string): void {
  try {
    window.TradeSightNative?.setEngineState?.(state);
  } catch (error) {
    console.error("TradeSight could not update background engine state", error);
  }
}

setState("STARTING");

void startMarketDataRuntime()
  .then(() => {
    setState("RUNNING");
    console.info("TradeSight V2 background engine is running.");
  })
  .catch((error: unknown) => {
    console.error("TradeSight V2 background engine failed to start", error);
    setState("ERROR");
  });

window.addEventListener("pagehide", () => setState("STOPPED"), { once: true });
