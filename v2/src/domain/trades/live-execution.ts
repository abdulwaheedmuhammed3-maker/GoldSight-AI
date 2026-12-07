const API = (import.meta.env.VITE_API_BASE_URL || "https://goldsight-ai-api.onrender.com").replace(/\/$/, "");

export interface LiveBrokerPosition {
  ticket?: string;
  symbol?: string;
  type?: "BUY" | "SELL" | string;
  volume?: number;
  price_open?: number;
  price_current?: number;
  stop_loss?: number;
  take_profit?: number;
  trade_targets?: number[];
  profit?: number;
  swap?: number;
  time?: number;
  reached_targets?: number[];
}

export interface LiveBrokerSnapshot {
  account_type?: string;
  broker?: string;
  server?: string;
  account_login?: string;
  account_currency?: string;
  leverage?: number;
  connected?: boolean;
  open_positions?: number;
  balance?: number;
  equity?: number;
  free_margin?: number;
  received_at?: string;
  position_items?: LiveBrokerPosition[];
  recent_closed_trades?: Array<Record<string, unknown>>;
}

export interface LiveExecutionSettings {
  server_execution_available: boolean;
  live_trading_available: boolean;
  execution_enabled: boolean;
  auto_trade_enabled: boolean;
  risk_percent: number;
  max_open_positions: number;
  account_type?: string;
  broker?: string;
  terminal_connected: boolean;
  order_execution_enabled_in_terminal: boolean;
  terminal_ready: boolean;
  readiness_message?: string | null;
}

export interface LiveOrderCommand {
  command_id: string;
  action: "OPEN" | "CLOSE";
  status: "PENDING" | "CLAIMED" | "FILLED" | "REJECTED" | "EXPIRED";
  result?: { reason?: string; broker_order_ticket?: string; position_ticket?: string };
  created_at?: string;
}

export interface LivePositionPoint {
  sampled_at: string;
  price_current: number;
  profit: number;
  swap: number;
}

export interface LiveBrokerState {
  connected: boolean;
  deviceName: string | null;
  snapshot: LiveBrokerSnapshot | null;
  settings: LiveExecutionSettings | null;
  lastError: string | null;
  lastUpdatedAt: number | null;
}

const emptyState: LiveBrokerState = {
  connected: false,
  deviceName: null,
  snapshot: null,
  settings: null,
  lastError: null,
  lastUpdatedAt: null,
};
let state: LiveBrokerState = emptyState;
let deviceToken = "";
let pollTimer: number | null = null;
const listeners = new Set<() => void>();

function publish(next: LiveBrokerState) {
  state = next;
  for (const listener of listeners) listener();
}
function authHeaders(json = false): HeadersInit {
  return {
    Authorization: "Bearer " + deviceToken,
    ...(json ? { "Content-Type": "application/json" } : {}),
  };
}
async function parseResponse(response: Response) {
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || payload.message || "MT5 request failed.");
  return payload;
}

export function subscribeLiveBroker(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
export function getLiveBrokerState(): LiveBrokerState {
  return state;
}
export function hasLiveBrokerToken(): boolean {
  return deviceToken.length >= 40;
}
export function getLiveBrokerToken(): string {
  return deviceToken;
}

export async function connectLiveBroker(token: string): Promise<LiveBrokerState> {
  const clean = token.trim();
  if (clean.length < 40) throw new Error("Enter the complete TradeSight MT5 device token.");
  const statusResponse = await fetch(API + "/api/v1/mt5-bridge/status", {
    headers: { Authorization: "Bearer " + clean },
    cache: "no-store",
  });
  const status = await parseResponse(statusResponse);
  const settingsResponse = await fetch(API + "/api/v1/mt5-bridge/execution-settings", {
    headers: { Authorization: "Bearer " + clean },
    cache: "no-store",
  });
  const settings = await parseResponse(settingsResponse) as LiveExecutionSettings;
  deviceToken = clean;
  const next: LiveBrokerState = {
    connected: true,
    deviceName: status.device_name || null,
    snapshot: status.snapshot || null,
    settings,
    lastError: null,
    lastUpdatedAt: Date.now(),
  };
  publish(next);
  return next;
}

export async function refreshLiveBroker(): Promise<LiveBrokerState> {
  if (!hasLiveBrokerToken()) return state;
  try {
    const [statusResponse, settingsResponse] = await Promise.all([
      fetch(API + "/api/v1/mt5-bridge/status", { headers: authHeaders(), cache: "no-store" }),
      fetch(API + "/api/v1/mt5-bridge/execution-settings", { headers: authHeaders(), cache: "no-store" }),
    ]);
    const [status, settings] = await Promise.all([
      parseResponse(statusResponse),
      parseResponse(settingsResponse),
    ]);
    const next: LiveBrokerState = {
      ...state,
      connected: true,
      deviceName: status.device_name || state.deviceName,
      snapshot: status.snapshot || null,
      settings: settings as LiveExecutionSettings,
      lastError: null,
      lastUpdatedAt: Date.now(),
    };
    publish(next);
    return next;
  } catch (error) {
    const next = { ...state, lastError: error instanceof Error ? error.message : "MT5 refresh failed." };
    publish(next);
    return next;
  }
}

export async function saveLiveExecutionSettings(
  changes: Partial<Pick<LiveExecutionSettings, "execution_enabled" | "auto_trade_enabled" | "risk_percent" | "max_open_positions">>,
): Promise<LiveExecutionSettings> {
  if (!hasLiveBrokerToken() || !state.settings) throw new Error("Connect Exness MT5 before changing execution settings.");
  const current = state.settings;
  const response = await fetch(API + "/api/v1/mt5-bridge/execution-settings", {
    method: "PUT",
    headers: authHeaders(true),
    body: JSON.stringify({
      execution_enabled: changes.execution_enabled ?? current.execution_enabled,
      auto_trade_enabled: changes.auto_trade_enabled ?? current.auto_trade_enabled,
      risk_percent: changes.risk_percent ?? current.risk_percent,
      max_open_positions: changes.max_open_positions ?? current.max_open_positions,
    }),
  });
  const settings = await parseResponse(response) as LiveExecutionSettings;
  publish({ ...state, settings, lastError: null, lastUpdatedAt: Date.now() });
  return settings;
}

export async function submitLiveOrder(input: {
  symbol: string;
  side: "BUY" | "SELL";
  timeframe: string;
  entry: number;
  stop_loss: number;
  take_profits: number[];
  confidence?: number;
  setup_id: string;
  idempotency_key: string;
  automatic?: boolean;
}): Promise<LiveOrderCommand> {
  if (!hasLiveBrokerToken()) throw new Error("Connect Exness MT5 first.");
  if (!state.settings?.server_execution_available || !state.settings?.terminal_ready) throw new Error("The Exness MT5 terminal is not ready to close positions.");
  const response = await fetch(API + "/api/v1/mt5-bridge/orders", {
    method: "POST",
    headers: authHeaders(true),
    body: JSON.stringify(input),
  });
  return parseResponse(response) as Promise<LiveOrderCommand>;
}

export async function closeLivePosition(position: LiveBrokerPosition): Promise<LiveOrderCommand> {
  if (!hasLiveBrokerToken() || !position.ticket || !position.symbol) throw new Error("The broker position is missing its ticket or symbol.");
  if (!state.settings?.execution_enabled) throw new Error("Broker execution is OFF in Settings.");
  const response = await fetch(
    API + "/api/v1/mt5-bridge/positions/" + encodeURIComponent(position.ticket) + "/close",
    {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({
        symbol: position.symbol,
        idempotency_key: ("v2-close:" + position.ticket + ":" + Date.now()).slice(0, 120),
      }),
    },
  );
  return parseResponse(response) as Promise<LiveOrderCommand>;
}

export async function waitForLiveCommand(commandId: string): Promise<LiveOrderCommand | null> {
  if (!hasLiveBrokerToken()) return null;
  for (let attempt = 0; attempt < 30; attempt += 1) {
    await new Promise((resolve) => window.setTimeout(resolve, 2_000));
    const response = await fetch(API + "/api/v1/mt5-bridge/orders?limit=30", {
      headers: authHeaders(),
      cache: "no-store",
    });
    const result = await parseResponse(response);
    const command = (result.orders || []).find((item: LiveOrderCommand) => item.command_id === commandId) as LiveOrderCommand | undefined;
    if (command && ["FILLED", "REJECTED", "EXPIRED"].includes(command.status)) {
      await refreshLiveBroker();
      return command;
    }
  }
  return null;
}

export async function getLivePositionHistory(ticket: string): Promise<LivePositionPoint[]> {
  if (!hasLiveBrokerToken()) return [];
  const response = await fetch(
    API + "/api/v1/mt5-bridge/positions/" + encodeURIComponent(ticket) + "/history?limit=300",
    { headers: authHeaders(), cache: "no-store" },
  );
  const result = await parseResponse(response);
  return Array.isArray(result.points) ? result.points as LivePositionPoint[] : [];
}

export function disconnectLiveBroker() {
  stopLiveBrokerPolling();
  deviceToken = "";
  publish(emptyState);
}

export function startLiveBrokerPolling(): () => void {
  if (pollTimer !== null) return () => stopLiveBrokerPolling();
  pollTimer = window.setInterval(() => {
    if (hasLiveBrokerToken()) void refreshLiveBroker();
  }, 5_000);
  if (hasLiveBrokerToken()) void refreshLiveBroker();
  return () => stopLiveBrokerPolling();
}

export function stopLiveBrokerPolling() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
}
