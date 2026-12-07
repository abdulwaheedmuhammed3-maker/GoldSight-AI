import { useCallback, useEffect, useState } from "react";
import {
  clearMt5BridgeCredential,
  readMt5BridgeCredential,
  saveMt5BridgeCredential,
} from "../domain/market-data/secure-credentials";

const API = (import.meta.env.VITE_API_BASE_URL || "https://goldsight-ai-api.onrender.com").replace(/\/$/, "");

type Position = {
  ticket?: string;
  symbol?: string;
  type?: string;
  volume?: number;
  price_open?: number;
  price_current?: number;
  stop_loss?: number;
  take_profit?: number;
  profit?: number;
  swap?: number;
};

type BridgeStatus = {
  status: string;
  device_id: string;
  device_name: string;
  last_seen_at?: string | null;
  snapshot?: {
    account_type?: string;
    broker?: string;
    server?: string;
    account_currency?: string;
    balance?: number;
    equity?: number;
    open_positions?: number;
    position_items?: Position[];
  } | null;
};

type ExecutionSettings = {
  ready: boolean;
  execution_enabled: boolean;
  auto_trade_enabled: boolean;
  risk_percent: number;
  account_type?: string | null;
  broker?: string | null;
  open_positions?: number;
  heartbeat_age_seconds?: number | null;
  server_execution_enabled?: boolean;
  live_trading_enabled?: boolean;
};

async function readJson(response: Response) {
  const json = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(json.detail || "TradeSight could not complete the MT5 request.");
  return json;
}

export default function BrokerExecutionSettings() {
  const [token, setToken] = useState("");
  const [status, setStatus] = useState<BridgeStatus | null>(null);
  const [settings, setSettings] = useState<ExecutionSettings | null>(null);
  const [risk, setRisk] = useState("0.5");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  const loadConnection = useCallback(async (deviceToken: string) => {
    const headers = { Authorization: "Bearer " + deviceToken };
    const [bridgeResponse, settingsResponse] = await Promise.all([
      fetch(API + "/api/v1/mt5-bridge/status", { headers, cache: "no-store" }),
      fetch(API + "/api/v1/mt5-bridge/execution-settings", { headers, cache: "no-store" }),
    ]);
    const [bridge, execution] = await Promise.all([readJson(bridgeResponse), readJson(settingsResponse)]);
    setStatus(bridge as BridgeStatus);
    setSettings(execution as ExecutionSettings);
    setRisk(String(execution.risk_percent ?? 0.5));
  }, []);

  useEffect(() => {
    let active = true;
    void readMt5BridgeCredential().then(async saved => {
      if (!saved || !active) return;
      setToken(saved);
      try {
        await loadConnection(saved);
      } catch {
        if (active) setMessage("The saved MT5 token could not be verified. Reconnect the paired terminal.");
      }
    }).catch(() => {
      if (active) setMessage("The saved MT5 token could not be read from secure storage.");
    });
    return () => { active = false; };
  }, [loadConnection]);

  const connect = async () => {
    const clean = token.trim();
    if (clean.length < 40 || busy) {
      setMessage("Paste the full device token created during administrator pairing.");
      return;
    }
    setBusy(true);
    setMessage("");
    try {
      await saveMt5BridgeCredential(clean);
      await loadConnection(clean);
      setMessage("MT5 terminal connected to TradeSight.");
    } catch (error) {
      setStatus(null);
      setSettings(null);
      setMessage(error instanceof Error ? error.message : "Could not connect the MT5 terminal.");
    } finally {
      setBusy(false);
    }
  };

  const disconnect = async () => {
    setBusy(true);
    try {
      await clearMt5BridgeCredential();
      setToken("");
      setStatus(null);
      setSettings(null);
      setMessage("MT5 token removed from this device. The paired terminal token remains active on the server.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not remove the saved MT5 token.");
    } finally {
      setBusy(false);
    }
  };

  const updateSettings = async (changes: Record<string, unknown>, success: string) => {
    if (!token || busy) return;
    setBusy(true);
    setMessage("");
    try {
      const response = await fetch(API + "/api/v1/mt5-bridge/execution-settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
        body: JSON.stringify(changes),
      });
      const updated = await readJson(response);
      setSettings(updated as ExecutionSettings);
      setRisk(String(updated.risk_percent ?? 0.5));
      setMessage(success);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not update MT5 execution settings.");
    } finally {
      setBusy(false);
    }
  };

  const closePosition = async (position: Position) => {
    if (!token || !position.ticket || !position.symbol || busy) return;
    setBusy(true);
    setMessage("");
    try {
      const response = await fetch(API + "/api/v1/mt5-bridge/positions/" + encodeURIComponent(position.ticket) + "/close", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
        body: JSON.stringify({ source_app: "V2", symbol: position.symbol }),
      });
      await readJson(response);
      setMessage("Exit command queued. MT5 will close the selected position if it is still open.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not queue the MT5 position exit.");
    } finally {
      setBusy(false);
    }
  };

  const snapshot = status?.snapshot;
  const positions = snapshot?.position_items ?? [];

  return (
    <section className="surface settings-panel broker-execution-settings" aria-label="MT5 broker execution">
      <div className="section-heading">
        <div>
          <span className="eyebrow">BROKER EXECUTION</span>
          <h2>MetaTrader 5</h2>
          <p>One shared broker connection for TradeSight V1 and V2. Broker orders are disabled until you arm execution here and in the MT5 Expert Advisor.</p>
        </div>
        <span className="demo-account-chip">{settings?.ready ? "READY" : "NOT READY"}</span>
      </div>

      {!status ? (
        <>
          <label className="bridge-token-label" htmlFor="v2-mt5-device-token">Paired MT5 device token</label>
          <input id="v2-mt5-device-token" type="password" autoComplete="off" spellCheck={false}
            value={token} onChange={event => setToken(event.target.value)}
            placeholder="Paste the token generated by the administrator pairing command" />
          <button type="button" className="primary-btn" disabled={busy || token.trim().length < 40} onClick={() => void connect()}>
            {busy ? "Connecting…" : "Connect MT5 terminal"}
          </button>
          <p className="muted">On Android, the token is encrypted with Android Keystore. Browser/PWA sessions retain it in memory only.</p>
        </>
      ) : (
        <>
          <div className="settings-row">
            <div>
              <strong>{snapshot?.broker || "MT5 broker"} · {snapshot?.server || "Server"}</strong>
              <p>{snapshot?.snapshot?.account_type || settings?.account_type || "Unknown"} account · {snapshot?.snapshot?.account_currency || "—"} · {positions.length} open positions</p>
            </div>
            <button type="button" className="secondary-btn" disabled={busy} onClick={() => void loadConnection(token)}>Refresh</button>
          </div>

          <div className="settings-row">
            <div>
              <strong>Broker execution</strong>
              <p>{settings?.execution_enabled ? "ARMED — manual V1/V2 orders may be queued." : "DISARMED — no broker orders will be sent."}</p>
            </div>
            <button type="button" className={settings?.execution_enabled ? "primary-btn" : "secondary-btn"}
              disabled={busy || (!settings?.ready && !settings?.execution_enabled)}
              aria-pressed={Boolean(settings?.execution_enabled)}
              onClick={() => void updateSettings({ execution_enabled: !settings?.execution_enabled },
                settings?.execution_enabled ? "Broker execution disarmed." : "Broker execution armed.")}>
              {busy ? "Saving…" : settings?.execution_enabled ? "Disarm" : "Arm execution"}
            </button>
          </div>

          <div className="settings-row">
            <div>
              <strong>Broker Auto Trade</strong>
              <p>OFF by default. When enabled, eligible validated setups may be queued automatically by V1/V2.</p>
            </div>
            <button type="button" className={settings?.auto_trade_enabled ? "primary-btn" : "secondary-btn"}
              disabled={busy || !settings?.ready || !settings?.execution_enabled}
              aria-pressed={Boolean(settings?.auto_trade_enabled)}
              onClick={() => void updateSettings({ auto_trade_enabled: !settings?.auto_trade_enabled },
                settings?.auto_trade_enabled ? "Broker Auto Trade disabled." : "Broker Auto Trade enabled.")}>
              {busy ? "Saving…" : settings?.auto_trade_enabled ? "Turn OFF" : "Turn ON"}
            </button>
          </div>

          <div className="settings-row">
            <label style={{display:"grid",gap:6,flex:1}}>
              **Maximum risk per broker trade (%)**
              <input type="number" min="0.1" max="5" step="0.1" value={risk}
                onChange={event => setRisk(event.target.value)} />
            </label>
            <button type="button" className="secondary-btn"
              disabled={busy || !Number.isFinite(Number(risk)) || Number(risk) < 0.1 || Number(risk) > 5}
              onClick={() => void updateSettings({ risk_percent: Number(risk) }, "Broker risk limit saved.")}>Save risk</button>
          </div>

          <div className="demo-open-position-list">
            {positions.map((position, index) => (
              <article className="demo-open-position" key={position.ticket || index}>
                <div><strong>{position.symbol} · {position.type}</strong><span>{position.volume} lots</span></div>
                <div><span>Entry {position.price_open ?? "—"}</span><span>Current {position.price_current ?? "—"}</span></div>
                <div><span>SL {position.stop_loss ?? "—"}</span><span>TP {position.take_profit ?? "—"}</span></div>
                <button type="button" className="secondary-btn" disabled={busy || !settings?.execution_enabled}
                  onClick={() => void closePosition(position)}>Exit position</button>
              </article>
            ))}
          </div>
          <button type="button" className="secondary-btn" disabled={busy} onClick={() => void disconnect()}>Disconnect this device</button>
          <p className="muted">Live account execution also requires explicit server permission and AllowLiveTrading in the MT5 EA. Both default OFF.</p>
        </>
      )}
      {message ? <p className="muted" role="status">{message}</p> : null}
    </section>
  );
}
