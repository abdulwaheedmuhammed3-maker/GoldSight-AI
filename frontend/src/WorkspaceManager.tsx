import { useEffect, useState } from "react";
import { getActiveWorkspaceId, setActiveWorkspaceId, type TradeSightWorkspace } from "./authClient";
import { createLocalWorkspace, v1DeviceData, type LocalWorkspace } from "./deviceDataStore";

type Workspace = TradeSightWorkspace;
type WorkspaceManagerProps = {
  visible: boolean;
  demoRiskPct: number;
  maxOpenTrades: number;
  demoAutoTradeEnabled: boolean;
  demoAutoTradeBusy: boolean;
  demoAutoTradeCanToggle: boolean;
  demoAutoTradeMessage: string;
  onToggleDemoAutoTrade: () => void;
  onSaveDemoRisk: (riskPct: number) => Promise<number>;
  onSaveMaxOpenTrades: (maxOpenTrades: number) => Promise<number>;
};

const toWorkspace = (item: LocalWorkspace): Workspace => ({
  ...item,
  createdAt: new Date(item.createdAt).toISOString(),
});

export default function WorkspaceManager({
  visible, demoRiskPct, maxOpenTrades, demoAutoTradeEnabled, demoAutoTradeBusy,
  demoAutoTradeCanToggle, demoAutoTradeMessage, onToggleDemoAutoTrade,
  onSaveDemoRisk, onSaveMaxOpenTrades,
}: WorkspaceManagerProps) {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [activeId, setActiveId] = useState<string>(() => getActiveWorkspaceId() || "");
  const [newName, setNewName] = useState("");
  const [newStartingBalance, setNewStartingBalance] = useState("300000");
  const [notice, setNotice] = useState("Your workspaces are stored on this device.");
  const [busy, setBusy] = useState(false);
  const [riskDraft, setRiskDraft] = useState(demoRiskPct);
  const [riskDirty, setRiskDirty] = useState(false);
  const [riskSaving, setRiskSaving] = useState(false);
  const [maxOpenDraft, setMaxOpenDraft] = useState(maxOpenTrades);
  const [maxOpenDirty, setMaxOpenDirty] = useState(false);
  const [maxOpenSaving, setMaxOpenSaving] = useState(false);
  const active = workspaces.find(item => item.id === activeId) || workspaces[0];
  const formatRisk = (value: number) => Number(value.toFixed(2)).toString();

  const refreshWorkspaces = async () => {
    const items = (await v1DeviceData.listWorkspaces()).map(toWorkspace);
    if (!items.length) throw new Error("No workspace is saved on this device. Create a new account.");
    setWorkspaces(items);
    const saved = getActiveWorkspaceId() || "";
    const selected = items.some(item => item.id === saved) ? saved : items[0].id;
    setActiveId(selected);
    if (selected !== saved) setActiveWorkspaceId(selected);
    setNotice("Workspace names, settings and demo accounts are saved only on this device.");
  };

  useEffect(() => {
    if (!visible) return;
    let activeEffect = true;
    setBusy(true);
    void refreshWorkspaces().catch(error => {
      if (activeEffect) setNotice(error instanceof Error ? error.message : "Could not read local workspaces.");
    }).finally(() => { if (activeEffect) setBusy(false); });
    return () => { activeEffect = false; };
  }, [visible]);

  useEffect(() => { if (!riskDirty) setRiskDraft(demoRiskPct); }, [demoRiskPct, riskDirty]);
  useEffect(() => { if (!maxOpenDirty) setMaxOpenDraft(maxOpenTrades); }, [maxOpenTrades, maxOpenDirty]);

  const switchWorkspace = (item: Workspace) => {
    setActiveId(item.id);
    setActiveWorkspaceId(item.id);
    setRiskDirty(false);
    setMaxOpenDirty(false);
    setNotice("Switched to " + item.name + ". Loading its local trading account…");
  };

  const updateActive = (patch: Partial<Workspace>) => {
    if (!active) return;
    setWorkspaces(items => items.map(item => item.id === active.id ? { ...item, ...patch } : item));
  };

  const saveWorkspace = async () => {
    if (!active) return;
    setBusy(true);
    try {
      const original = await v1DeviceData.getWorkspace(active.id);
      if (!original) throw new Error("This workspace no longer exists on the device.");
      await v1DeviceData.saveWorkspace({
        ...original, name: active.name, broker: active.broker,
        accountType: active.accountType, symbols: [...active.symbols],
      });
      setNotice("Workspace settings saved on this device.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not save workspace settings.");
    } finally { setBusy(false); }
  };

  const createWorkspace = async () => {
    const name = newName.trim();
    const amount = Number(newStartingBalance);
    if (!name) { setNotice("Enter a workspace name first."); return; }
    if (!Number.isFinite(amount) || amount <= 0 || amount > 1_000_000_000_000) {
      setNotice("Enter a starting balance greater than ₦0 and no more than ₦1 trillion.");
      return;
    }
    setBusy(true);
    try {
      const item = toWorkspace(await createLocalWorkspace(name, amount));
      await refreshWorkspaces();
      switchWorkspace(item);
      setNewName("");
      setNotice("Workspace and separate demo account created on this device.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not create local workspace.");
    } finally { setBusy(false); }
  };

  const deleteWorkspace = async () => {
    if (!active || workspaces.length <= 1) return;
    if (!window.confirm('Delete "' + active.name + '" and permanently remove its local demo account, setups and trades?')) return;
    setBusy(true);
    try {
      await v1DeviceData.deleteWorkspace(active.id);
      const remaining = (await v1DeviceData.listWorkspaces()).map(toWorkspace);
      setWorkspaces(remaining);
      switchWorkspace(remaining[0]);
      setNotice("Workspace and its local trading records deleted.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not delete workspace.");
    } finally { setBusy(false); }
  };

  const toggleSymbol = (symbol: string) => {
    if (!active) return;
    const selected = active.symbols.includes(symbol);
    updateActive({ symbols: selected ? active.symbols.filter(item => item !== symbol) : [...active.symbols, symbol] });
  };

  const saveRisk = async () => {
    if (!Number.isFinite(riskDraft) || riskDraft < 0.25 || riskDraft > 5) {
      setNotice("Choose a demo risk between 0.25% and 5%."); return;
    }
    setRiskSaving(true);
    try {
      const saved = await onSaveDemoRisk(riskDraft);
      setRiskDraft(saved); setRiskDirty(false);
      setNotice("Demo account risk saved locally at " + formatRisk(saved) + "%.");
    } catch (error) { setNotice(error instanceof Error ? error.message : "Could not update demo risk."); }
    finally { setRiskSaving(false); }
  };

  const saveMaxOpen = async () => {
    if (!Number.isInteger(maxOpenDraft) || maxOpenDraft < 1 || maxOpenDraft > 3) {
      setNotice("Choose between 1 and 3 maximum open demo trades."); return;
    }
    setMaxOpenSaving(true);
    try {
      const saved = await onSaveMaxOpenTrades(maxOpenDraft);
      setMaxOpenDraft(saved); setMaxOpenDirty(false);
      setNotice("Maximum open demo trades saved locally at " + saved + ".");
    } catch (error) { setNotice(error instanceof Error ? error.message : "Could not update maximum open demo trades."); }
    finally { setMaxOpenSaving(false); }
  };

  return (
    <section className="workspace-manager">
      <div className="workspace-heading"><div><b>Device workspaces</b><small>Each workspace has its own local demo account and trading history.</small></div></div>
      <div className="workspace-list">
        {workspaces.map(item => (
          <button key={item.id} type="button" className={item.id === active?.id ? "workspace-choice active" : "workspace-choice"} onClick={() => switchWorkspace(item)}>
            <span><b>{item.name}</b><small>{item.accountType} · {item.broker}</small></span>
            <span>{item.id === active?.id ? "Selected" : "Open"}</span>
          </button>
        ))}
      </div>

      {active ? <>
        <section className="workspace-section">
          <div className="workspace-section-heading"><div><b>Workspace details</b><small>Saved in private app storage.</small></div></div>
          <label>Workspace name<input value={active.name} maxLength={48} onChange={event => updateActive({ name: event.target.value })}/></label>
          <label>Broker / feed label<input value={active.broker} maxLength={48} onChange={event => updateActive({ broker: event.target.value })}/></label>
          <label>Account type<select value={active.accountType} onChange={event => updateActive({ accountType: event.target.value as "Demo" | "Live" })}><option>Demo</option><option>Live</option></select></label>
          <button type="button" className="workspace-create-button" disabled={busy} onClick={() => void saveWorkspace()}>Save workspace details</button>
        </section>

        <section className="workspace-section" aria-label="Demo risk">
          <div className="workspace-risk-head"><div><b>Risk per trade</b><small>Applies only to this local demo account.</small></div><strong>{formatRisk(riskDraft)}%</strong></div>
          <input className="workspace-risk-slider" aria-label="Demo risk per trade" type="range" min="0.25" max="5" step="0.25" value={riskDraft} onChange={event => { setRiskDraft(Number(event.target.value)); setRiskDirty(true); }}/>
          <div className="workspace-range-labels"><span>0.25% · Conservative</span><span>5% · Maximum</span></div>
          <button type="button" className="workspace-create-button" disabled={riskSaving || !riskDirty} onClick={() => void saveRisk()}>{riskSaving ? "Saving…" : riskDirty ? "Apply " + formatRisk(riskDraft) + "% risk" : "Risk saved · " + formatRisk(demoRiskPct) + "%"}</button>
        </section>

        <section className="workspace-section" aria-label="Maximum open demo trades">
          <div className="workspace-risk-head"><div><b>Maximum open trades</b><small>Limit for this workspace only.</small></div><strong>{maxOpenDraft}</strong></div>
          <input className="workspace-risk-slider" aria-label="Maximum open demo trades" type="range" min="1" max="3" step="1" value={maxOpenDraft} onChange={event => { setMaxOpenDraft(Number(event.target.value)); setMaxOpenDirty(true); }}/>
          <div className="workspace-range-labels"><span>1 · One position</span><span>3 · Maximum</span></div>
          <button type="button" className="workspace-create-button" disabled={maxOpenSaving || !maxOpenDirty} onClick={() => void saveMaxOpen()}>{maxOpenSaving ? "Saving…" : maxOpenDirty ? "Apply " + maxOpenDraft + " open-trade limit" : "Limit saved · " + maxOpenTrades}</button>
        </section>

        <section className="workspace-section" aria-label="Markets">
          <div className="workspace-section-heading"><div><b>Markets in this workspace</b><small>Choose the instruments shown for this profile.</small></div></div>
          <div className="workspace-markets">
            {(["XAUUSD","BTCUSD","EURUSD","GBPUSD","USDJPY","AUDUSD","USDCAD","USDCHF","NZDUSD","USDNGN","EURGBP"] as const).map(symbol =>
              <button type="button" key={symbol} className={active.symbols.includes(symbol) ? "workspace-market selected" : "workspace-market"} aria-pressed={active.symbols.includes(symbol)} onClick={() => toggleSymbol(symbol)}><span>{active.symbols.includes(symbol) ? "✓" : "+"}</span>{symbol}</button>
            )}
          </div>
        </section>
      </> : null}

      <section className="workspace-create">
        <div><b>Create another workspace</b><small>Each new workspace starts with its own starting balance.</small></div>
        <div className="workspace-create-controls">
          <input aria-label="New workspace name" value={newName} onChange={event => setNewName(event.target.value)} onKeyDown={event => { if (event.key === "Enter") void createWorkspace(); }} placeholder="e.g. Swing trading" maxLength={48}/>
          <input aria-label="New workspace starting balance in NGN" inputMode="decimal" type="number" min="1" max="1000000000000" value={newStartingBalance} onChange={event => setNewStartingBalance(event.target.value)}/>
          <button type="button" className="workspace-create-button" disabled={busy} onClick={() => void createWorkspace()}>{busy ? "Working…" : "＋ Create workspace"}</button>
        </div>
      </section>
      <div className="workspace-footer">
        <p className="workspace-notice" role="status" aria-live="polite">{notice}</p>
        <button type="button" className="workspace-delete" onClick={() => void deleteWorkspace()} disabled={busy || workspaces.length <= 1}>Delete active workspace</button>
      </div>
      <p className="workspace-storage-note"><span aria-hidden="true">ⓘ</span> Workspaces, balances, trades and setup records are saved in this app's private storage. Android Clear storage removes them. Back up before clearing or reinstalling.</p>
      {demoAutoTradeMessage ? <p className="workspace-notice">{demoAutoTradeMessage}</p> : null}
      <button type="button" className="refresh" disabled={!demoAutoTradeCanToggle || demoAutoTradeBusy} onClick={onToggleDemoAutoTrade}>{demoAutoTradeBusy ? "Saving…" : demoAutoTradeEnabled ? "Turn Auto Trade off" : "Turn Auto Trade on"}</button>
    </section>
  );
}
