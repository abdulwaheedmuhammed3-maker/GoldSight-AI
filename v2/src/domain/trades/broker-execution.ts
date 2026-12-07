import type { TradingSignal } from "../signals/signal-engine";
import { readMt5BridgeCredential } from "../market-data/secure-credentials";

const API = (import.meta.env.VITE_API_BASE_URL || "https://goldsight-ai-api.onrender.com").replace(/\/$/, "");
const autoCheckAt = new Map<string, number>();
const autoChecksInFlight = new Set<string>();
const autoQueued = new Set<string>();

type BrokerSettings = {
  execution_enabled: boolean;
  auto_trade_enabled: boolean;
  risk_percent: number;
};

async function readSettings(token: string): Promise<BrokerSettings> {
  const response = await fetch(API + "/api/v1/mt5-bridge/execution-settings", {
    headers: { Authorization: "Bearer " + token },
    cache: "no-store",
  });
  const json = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(json.detail || "MT5 execution settings could not be verified.");
  return json as BrokerSettings;
}

async function submitOrder(signal: TradingSignal, token: string, riskPercent: number): Promise<string> {
  const response = await fetch(API + "/api/v1/mt5-bridge/orders", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
    body: JSON.stringify({
      source_app: "V2",
      signal_id: "V2:" + signal.id,
      symbol: signal.instrumentId,
      side: signal.side,
      timeframe: signal.timeframe,
      volume: 0.01,
      entry: signal.entry,
      stop_loss: signal.stopLoss,
      take_profits: [signal.takeProfits.tp1, signal.takeProfits.tp2, signal.takeProfits.tp3, signal.takeProfits.tp4],
      risk_percent: riskPercent,
    }),
  });
  const json = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(json.detail || "TradeSight could not queue this MT5 order.");
  return json.status === "duplicate"
    ? "This setup already has an MT5 order request. Check broker positions and order history."
    : "Order queued. MT5 will verify the live broker quote and risk before sending it.";
}

/** Manual V2 order submission. The terminal still validates the live broker tick and actual cash risk. */
export async function queueManualMt5Signal(signal: TradingSignal): Promise<string> {
  const token = await readMt5BridgeCredential();
  if (!token) throw new Error("Connect your paired MT5 terminal in Settings first.");
  const settings = await readSettings(token);
  if (!settings.execution_enabled) throw new Error("Arm broker execution in TradeSight Settings first.");
  return submitOrder(signal, token, settings.risk_percent);
}

/** Auto mode is separately opted in on the paired device and remains OFF by default. */
export async function queueAutomaticMt5Signal(signal: TradingSignal): Promise<void> {
  const id = signal.id;
  if (autoQueued.has(id) || autoChecksInFlight.has(id)) return;
  const last = autoCheckAt.get(id) ?? 0;
  if (Date.now() - last < 10_000) return;
  autoChecksInFlight.add(id);
  autoCheckAt.set(id, Date.now());
  try {
    const token = await readMt5BridgeCredential();
    if (!token) return;
    const settings = await readSettings(token);
    if (!settings.execution_enabled || !settings.auto_trade_enabled) return;
    await submitOrder(signal, token, settings.risk_percent);
    autoQueued.add(id);
  } catch (error) {
    console.warn("TradeSight V2 broker auto execution was not queued.", error);
  } finally {
    autoChecksInFlight.delete(id);
  }
}
