import { useEffect, useState } from "react";

const API = (import.meta.env.VITE_API_BASE_URL || "https://goldsight-ai-api.onrender.com").replace(/\/$/, "");
type Settings = {
  server_execution_available: boolean;
  live_trading_available: boolean;
  execution_enabled: boolean;
  auto_trade_enabled: boolean;
  risk_percent: number;
  max_open_positions: number;
  account_type?: string;
  terminal_ready: boolean;
  readiness_message?: string | null;
};

export default function BrokerExecutionSettings({ authToken = "" }: { authToken?: string }) {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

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
        if (!response.ok) throw new Error(result.detail || "Could not load Exness execution settings.");
        if (active) {
          setSettings(result);
          setError("");
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load Exness execution settings.");
      }
    };
    void refresh();
    const timer = window.setInterval(() => { void refresh(); }, 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [authToken]);

  const update = async (changes: Partial<Settings>) => {
    if (!authToken || !settings) return;
    setBusy(true);
    setError("");
    try {
      const response = await fetch(API + "/api/v1/mt5-bridge/execution-settings", {
        method: "PUT",
        headers: { Authorization: "Bearer " + authToken, "Content-Type": "application/json" },
        body: JSON.stringify({
          execution_enabled: changes.execution_enabled ?? settings.execution_enabled,
          auto_trade_enabled: changes.auto_trade_enabled ?? settings.auto_trade_enabled,
          risk_percent: changes.risk_percent ?? settings.risk_percent,
          max_open_positions: changes.max_open_positions ?? settings.max_open_positions,
        }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not save Exness execution settings.");
      setSettings(result);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not save Exness execution settings.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="settings-group live-execution-settings">
      <span>Exness MT5 execution controls</span>
      {!authToken ? (
        <p className="muted">Connect your paired Exness MT5 terminal under Trade → MT5 Connection. These controls become available after the device is paired.</p>
      ) : !settings ? (
        <p className="muted">Loading broker execution settings…</p>
      ) : (
        <>
          <p className="muted">These limits govern orders TradeSight sends through your paired Exness MT5 terminal (Exness Demo or Real, subject to the separate live-account safety lock). Risk is calculated by MT5 from account equity and the setup stop-loss. Orders remain OFF until all terminal and server checks pass.</p>
          <div className="live-execution-settings-grid">
            <label>Risk per trade
              <select value={settings.risk_percent} disabled={busy || !settings.server_execution_available} onChange={event => void update({ risk_percent: Number(event.target.value) })}>
                {[0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4, 5].map(value => <option key={value} value={value}>{value}%</option>)}
              </select>
              <small className="muted">Maximum 5% of MT5 account equity per order.</small>
            </label>
            <label>Maximum open positions
              <select value={settings.max_open_positions} disabled={busy || !settings.server_execution_available} onChange={event => void update({ max_open_positions: Number(event.target.value) })}>
                {[1, 2, 3].map(value => <option key={value} value={value}>{value} {value === 1 ? "position" : "positions"}</option>)}
              </select>
              <small className="muted">Account-wide cap, including positions opened manually in MT5.</small>
            </label>
            <div><span>Broker execution</span>
              <button type="button" className={settings.execution_enabled ? "refresh selected" : "refresh"} disabled={busy || !settings.server_execution_available || (!settings.execution_enabled && !settings.terminal_ready)} aria-pressed={settings.execution_enabled} onClick={() => void update({ execution_enabled: !settings.execution_enabled, auto_trade_enabled: settings.execution_enabled ? false : settings.auto_trade_enabled })}>
                {settings.execution_enabled ? "Turn OFF" : "Turn ON"}
              </button>
            </div>
            <div><span>Auto Trade</span>
              <button type="button" className={settings.auto_trade_enabled ? "refresh selected" : "refresh"} disabled={busy || !settings.execution_enabled || !settings.terminal_ready} aria-pressed={settings.auto_trade_enabled} onClick={() => void update({ auto_trade_enabled: !settings.auto_trade_enabled })}>
                {settings.auto_trade_enabled ? "Turn OFF" : "Turn ON"}
              </button>
            </div>
          </div>
          {!settings.server_execution_available ? <p className="bridge-error">Order routing is disabled on the TradeSight server.</p> : null}
          {settings.readiness_message ? <p className="muted">{settings.readiness_message}</p> : null}
          {settings.account_type === "REAL" && !settings.live_trading_available ? <p className="bridge-error">Real-money order execution is server-locked. Account monitoring remains available.</p> : null}
        </>
      )}
      {error ? <p className="bridge-error" role="alert">{error}</p> : null}
    </section>
  );
}
