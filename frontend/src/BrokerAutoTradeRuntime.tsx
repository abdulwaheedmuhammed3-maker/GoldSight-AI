import { useEffect, useRef, useState } from "react";

const API = (import.meta.env.VITE_API_BASE_URL || "https://goldsight-ai-api.onrender.com").replace(/\/$/, "");

type LiveSignal = {
  status?: string;
  side?: string;
  entry?: number | null;
  stop_loss?: number | null;
  take_profits?: number[];
  timeframe?: string;
  signal_time?: string | null;
  signal_fresh?: boolean;
  confidence?: number | null;
};
type ExecutionSettings = {
  execution_enabled: boolean;
  auto_trade_enabled: boolean;
  terminal_ready: boolean;
};
type Props = {
  authToken: string;
  signal: unknown;
  symbol: string;
  timeframe: string;
};

/** App-level runtime: live Auto Trade remains active while the user changes tabs. */
export default function BrokerAutoTradeRuntime({ authToken, signal, symbol, timeframe }: Props) {
  const liveSignal = signal as LiveSignal;
  const [settings, setSettings] = useState<ExecutionSettings | null>(null);
  const [message, setMessage] = useState("");
  const attempted = useRef(new Set<string>());

  useEffect(() => {
    if (!authToken) {
      setSettings(null);
      return;
    }
    let active = true;
    const refresh = async () => {
      try {
        const response = await fetch(API + "/api/v1/mt5-bridge/execution-settings", {
          headers: { Authorization: "Bearer " + authToken },
          cache: "no-store",
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || "Could not read MT5 Auto Trade settings.");
        if (active) setSettings(result as ExecutionSettings);
      } catch {
        if (active) setSettings(null);
      }
    };
    void refresh();
    const timer = window.setInterval(() => { void refresh(); }, 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [authToken]);

  useEffect(() => {
    if (!authToken || !settings?.execution_enabled || !settings.auto_trade_enabled || !settings.terminal_ready) return;
    const side = String(liveSignal.side || liveSignal.status || "").toUpperCase();
    const entry = Number(liveSignal.entry);
    const stopLoss = Number(liveSignal.stop_loss);
    const targets = Array.isArray(liveSignal.take_profits) ? liveSignal.take_profits.map(Number).filter(value => Number.isFinite(value) && value > 0) : [];
    const signalTime = Date.parse(liveSignal.signal_time || "");
    const age = Date.now() - signalTime;
    if (!["BUY", "SELL"].includes(side) || !Number.isFinite(entry) || entry <= 0 ||
        !Number.isFinite(stopLoss) || stopLoss <= 0 || targets.length < 3 ||
        liveSignal.signal_fresh !== true || !Number.isFinite(signalTime) || age < -5000 || age > 60_000) return;

    const cleanSymbol = String(symbol || "").toUpperCase();
    if (!cleanSymbol) return;
    const key = ("v1-auto:" + [cleanSymbol, timeframe || liveSignal.timeframe || "", side, liveSignal.signal_time].join(":"))
      .replace(/[^A-Za-z0-9._:-]/g, "").slice(0, 120);
    if (attempted.current.has(key)) return;
    attempted.current.add(key);
    setMessage("Auto Trade sent " + cleanSymbol + " " + side + " to Exness MT5…");

    let cancelled = false;
    void (async () => {
      const response = await fetch(API + "/api/v1/mt5-bridge/orders", {
        method: "POST",
        headers: { Authorization: "Bearer " + authToken, "Content-Type": "application/json" },
        body: JSON.stringify({
          symbol: cleanSymbol,
          side,
          timeframe: timeframe || liveSignal.timeframe || "",
          entry,
          stop_loss: stopLoss,
          take_profits: targets.slice(0, 4),
          confidence: liveSignal.confidence ?? 0,
          setup_id: liveSignal.signal_time || key,
          idempotency_key: key,
          automatic: true,
        }),
      });
      const queued = await response.json();
      if (!response.ok) throw new Error(queued.detail || "Exness order was not accepted.");
      for (let attempt = 0; attempt < 30; attempt++) {
        await new Promise(resolve => window.setTimeout(resolve, 2000));
        const resultResponse = await fetch(API + "/api/v1/mt5-bridge/orders?limit=30", {
          headers: { Authorization: "Bearer " + authToken },
          cache: "no-store",
        });
        const result = await resultResponse.json();
        if (!resultResponse.ok) throw new Error(result.detail || "Could not read Exness execution result.");
        const command = (result.orders || []).find((item: any) => item.command_id === queued.command_id);
        if (!command || !["FILLED", "REJECTED", "EXPIRED"].includes(command.status)) continue;
        if (cancelled) return;
        if (command.status === "FILLED") setMessage("Exness confirmed the live " + side + " on " + cleanSymbol + ".");
        else setMessage("Auto Trade not executed: " + (command.result?.reason || command.status));
        return;
      }
      if (!cancelled) setMessage("Auto Trade is waiting for MT5 confirmation. No fill is assumed.");
    })().catch(error => {
      if (!cancelled) setMessage(error instanceof Error ? error.message : "Auto Trade request failed.");
    });
    return () => { cancelled = true; };
  }, [authToken, settings?.execution_enabled, settings?.auto_trade_enabled, settings?.terminal_ready,
      liveSignal.status, liveSignal.side, liveSignal.entry, liveSignal.stop_loss, liveSignal.take_profits?.join(","), liveSignal.signal_time,
      liveSignal.signal_fresh, liveSignal.confidence, liveSignal.timeframe, symbol, timeframe]);

  if (!message || !settings?.auto_trade_enabled) return null;
  return <span className="live-auto-trade-status" role="status" aria-live="polite">{message}</span>;
}
