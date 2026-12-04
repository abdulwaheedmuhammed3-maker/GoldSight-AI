import { useEffect, useState } from "react";
import { demoTradingEngine } from "../domain/market-data/runtime";
import type { DemoAccountSnapshot } from "../domain/trades/demo-trading";

export default function DemoExecutionSettings() {
  const [snapshot, setSnapshot] = useState<DemoAccountSnapshot>(() => demoTradingEngine.getSnapshot());
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  useEffect(() => demoTradingEngine.subscribe(setSnapshot), []);
  const enabled = snapshot.account?.autoTrading ?? false;
  return (
    <section className="surface settings-panel" aria-label="Demo trade execution settings">
      <div className="section-heading">
        <div><span className="eyebrow">DEMO ACCOUNT</span><h2>Trade execution</h2>
          <p>Choose whether validated setups enter the demo account automatically or wait for your approval.</p>
        </div>
      </div>
      <div className="settings-row">
        <div><strong>Automatic demo trading</strong><p>{enabled ? "ON — eligible validated setups can open automatically when a fresh executable quote and risk checks pass." : "OFF — setups wait for you to select Take This Trade."}</p></div>
        <button type="button" className={enabled ? "primary-btn" : "secondary-btn"} disabled={busy || !snapshot.account} aria-pressed={enabled}
          onClick={() => {
            setBusy(true); setMessage("");
            void demoTradingEngine.setAutoTrading(!enabled)
              .then(() => setMessage(!enabled ? "Automatic demo trading enabled." : "Automatic demo trading disabled."))
               .catch((error: unknown) => { console.error("[TradeSight] Demo execution setting update failed.", error); setMessage(""); })
              .finally(() => setBusy(false));
          }}>{busy ? "Saving…" : enabled ? "Turn Auto Trade Off" : "Turn Auto Trade On"}</button>
      </div>
      {!snapshot.account ? <p>Create your demo account below Setup History in the Signals section to configure automatic execution.</p> : null}
      {message ? <p role="status">{message}</p> : null}
      <p className="muted">This setting affects demo trading only. It never places orders with your broker.</p>
    </section>
  );
}
