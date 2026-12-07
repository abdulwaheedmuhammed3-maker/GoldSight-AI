import { useEffect, useState, useSyncExternalStore } from "react";
import { isMarketSessionOpen } from "../domain/market-data/market-session";
import { isSnapshotQuote } from "../domain/market-data/types";
import { quoteStore, outcomeMonitor } from "../domain/market-data/runtime";
import { isSetupActive } from "../domain/signals/setup-history";
import {
  getLiveBrokerState,
  subscribeLiveBroker,
  submitLiveOrder,
  waitForLiveCommand,
} from "../domain/trades/live-execution";

/** Global runtime: Auto Trade remains active even when the user leaves Signals. */
export default function LiveAutoTradeRuntime() {
  const [outcomes, setOutcomes] = useState(() => outcomeMonitor.getSnapshot());
  const broker = useSyncExternalStore(subscribeLiveBroker, getLiveBrokerState, getLiveBrokerState);
  const [lastMessage, setLastMessage] = useState("");
  const attempted = useState(() => new Set<string>())[0];

  useEffect(() => outcomeMonitor.subscribe(setOutcomes), []);

  useEffect(() => {
    const settings = broker.settings;
    if (!settings?.execution_enabled || !settings.auto_trade_enabled || !settings.terminal_ready) return;

    for (const setup of outcomes.setups) {
      if (!isSetupActive(setup) || setup.triggeredAtMs == null) continue;
      const signal = setup.signal;
      const age = Date.now() - setup.triggeredAtMs;
      if (age < -5_000 || age > 60_000) continue;
      if (!isMarketSessionOpen(signal.instrumentId, Date.now())) continue;

      const quoteState = quoteStore.getSnapshot(signal.instrumentId);
      const quote = quoteState.quote;
      if (!quote || quoteState.freshness !== "LIVE" || isSnapshotQuote(quote)) continue;
      if (Date.now() - quote.sourceTimeMs > 30_000) continue;

      const idempotencyKey = ("v2-auto:" + signal.id).replace(/[^A-Za-z0-9._:-]/g, "").slice(0, 120);
      if (attempted.has(idempotencyKey)) continue;
      attempted.add(idempotencyKey);
      setLastMessage("Auto Trade sent " + signal.instrumentId + " " + signal.side + " to Exness MT5…");

      void submitLiveOrder({
        symbol: signal.instrumentId,
        side: signal.side,
        timeframe: signal.timeframe,
        entry: signal.entry,
        stop_loss: signal.stopLoss,
        take_profits: [signal.takeProfits.tp1, signal.takeProfits.tp2, signal.takeProfits.tp3, signal.takeProfits.tp4],
        confidence: signal.confidence,
        setup_id: signal.id,
        idempotency_key: idempotencyKey,
        automatic: true,
      }).then(async (command) => {
        const result = await waitForLiveCommand(command.command_id);
        if (result?.status === "FILLED") {
          setLastMessage("Exness confirmed " + signal.instrumentId + " " + signal.side + " live order.");
        } else if (result?.status === "REJECTED" || result?.status === "EXPIRED") {
          setLastMessage("Auto Trade not executed: " + (result.result?.reason || result.status));
        } else {
          setLastMessage("Auto Trade awaiting terminal confirmation. No fill has been assumed.");
        }
      }).catch((error: unknown) => {
        setLastMessage(error instanceof Error ? error.message : "Auto Trade request failed.");
      });
    }
  }, [broker.settings?.execution_enabled, broker.settings?.auto_trade_enabled, broker.settings?.terminal_ready, outcomes]);

  if (!lastMessage || !broker.settings?.auto_trade_enabled) return null;
  return <span className="live-auto-trade-status" role="status" aria-live="polite">{lastMessage}</span>;
}
