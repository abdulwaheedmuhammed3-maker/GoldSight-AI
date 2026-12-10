import { useEffect, useState } from 'react'

type Workspace = {
  id: string
  name: string
  broker: string
  accountType: 'Demo' | 'Live'
  symbols: string[]
  createdAt: string
}

const STORAGE_KEY = 'tradesight-workspaces-v1'
const defaults: Workspace[] = [
  { id: 'personal', name: 'Personal Trading', broker: 'Exness', accountType: 'Demo', symbols: ['XAUUSD', 'BTCUSD'], createdAt: new Date().toISOString() },
]

function safeGet(key: string): string | null {
  try { return window.localStorage.getItem(key) } catch { return null }
}

function safeSet(key: string, value: string): void {
  try { window.localStorage.setItem(key, value) } catch { /* storage may be disabled or full */ }
}

function isWorkspace(value: unknown): value is Workspace {
  if (!value || typeof value !== 'object') return false
  const item = value as Partial<Workspace>
  return typeof item.id === 'string' && item.id.length > 0
    && typeof item.name === 'string'
    && typeof item.broker === 'string'
    && (item.accountType === 'Demo' || item.accountType === 'Live')
    && Array.isArray(item.symbols) && item.symbols.every(symbol => typeof symbol === 'string')
    && typeof item.createdAt === 'string'
}

function readWorkspaces(): Workspace[] {
  try {
    const parsed: unknown = JSON.parse(safeGet(STORAGE_KEY) || 'null')
    if (Array.isArray(parsed)) {
      const valid = parsed.filter(isWorkspace)
      if (valid.length) return valid
    }
  } catch { /* use starter workspace */ }
  safeSet(STORAGE_KEY, JSON.stringify(defaults))
  return defaults
}

type WorkspaceManagerProps = {
  demoRiskPct: number
  maxOpenTrades: number
  demoAutoTradeEnabled: boolean
  demoAutoTradeBusy: boolean
  demoAutoTradeCanToggle: boolean
  demoAutoTradeMessage: string
  onToggleDemoAutoTrade: () => void
  onSaveDemoRisk: (riskPct: number) => Promise<number>
  onSaveMaxOpenTrades: (maxOpenTrades: number) => Promise<number>
}

export default function WorkspaceManager({ demoRiskPct, maxOpenTrades, demoAutoTradeEnabled, demoAutoTradeBusy, demoAutoTradeCanToggle, demoAutoTradeMessage, onToggleDemoAutoTrade, onSaveDemoRisk, onSaveMaxOpenTrades }: WorkspaceManagerProps) {
  const [workspaces, setWorkspaces] = useState<Workspace[]>(readWorkspaces)
  const [activeId, setActiveId] = useState(() => safeGet('tradesight-active-workspace-v1') || 'personal')
  const [newName, setNewName] = useState('')
  const [notice, setNotice] = useState('')
  const [riskDraft, setRiskDraft] = useState(demoRiskPct)
  const [riskDirty, setRiskDirty] = useState(false)
  const [riskSaving, setRiskSaving] = useState(false)
  const [maxOpenDraft, setMaxOpenDraft] = useState(maxOpenTrades)
  const [maxOpenDirty, setMaxOpenDirty] = useState(false)
  const [maxOpenSaving, setMaxOpenSaving] = useState(false)
  const active = workspaces.find(item => item.id === activeId) || workspaces[0]
  const formatRisk = (value: number) => Number(value.toFixed(2)).toString()

  useEffect(() => {
    if (!riskDirty) setRiskDraft(demoRiskPct)
  }, [demoRiskPct, riskDirty])

  useEffect(() => {
    if (!maxOpenDirty) setMaxOpenDraft(maxOpenTrades)
  }, [maxOpenTrades, maxOpenDirty])

  useEffect(() => {
    safeSet(STORAGE_KEY, JSON.stringify(workspaces))
    if (active) safeSet('tradesight-active-workspace-v1', active.id)
  }, [workspaces, active])

  const updateActive = (patch: Partial<Workspace>) => {
    setWorkspaces(items => items.map(item => item.id === active.id ? { ...item, ...patch } : item))
  }
  const createWorkspace = () => {
    const name = newName.trim()
    if (!name) { setNotice('Enter a workspace name first.'); return }
    const workspace: Workspace = {
      id: crypto.randomUUID(), name, broker: 'Not connected', accountType: 'Demo',
      symbols: ['XAUUSD'], createdAt: new Date().toISOString(),
    }
    setWorkspaces(items => [...items, workspace])
    setActiveId(workspace.id)
    setNewName('')
    setNotice('Workspace created on this device.')
  }
  const deleteWorkspace = () => {
    if (workspaces.length === 1) { setNotice('Keep at least one workspace.'); return }
    if (!window.confirm(`Delete "${active.name}" from this device? Its local workspace preferences will be lost.`)) return
    const remaining = workspaces.filter(item => item.id !== active.id)
    setWorkspaces(remaining)
    setActiveId(remaining[0].id)
    setNotice('Workspace removed from this device.')
  }
  const toggleSymbol = (symbol: string) => {
    const selected = active.symbols.includes(symbol)
    updateActive({ symbols: selected ? active.symbols.filter(item => item !== symbol) : [...active.symbols, symbol] })
  }
  const saveDemoRisk = async () => {
    if (!Number.isFinite(riskDraft) || riskDraft < 0.25 || riskDraft > 5) {
      setNotice('Choose a demo risk between 0.25% and 5%.')
      return
    }
    setRiskSaving(true)
    setNotice('')
    try {
      const savedRiskPct = await onSaveDemoRisk(riskDraft)
      setRiskDraft(savedRiskPct)
      setRiskDirty(false)
      setNotice('Demo account risk saved at ' + savedRiskPct.toFixed(2).replace(/0+$/,'').replace(/\.$/,'') + '% per trade.')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not update demo account risk.')
    } finally {
      setRiskSaving(false)
    }
  }

  const saveMaxOpenTrades = async () => {
    if (!Number.isInteger(maxOpenDraft) || maxOpenDraft < 1 || maxOpenDraft > 3) {
      setNotice('Choose between 1 and 3 maximum open demo trades.')
      return
    }
    setMaxOpenSaving(true)
    setNotice('')
    try {
      const savedLimit = await onSaveMaxOpenTrades(maxOpenDraft)
      setMaxOpenDraft(savedLimit)
      setMaxOpenDirty(false)
      setNotice('Maximum open demo trades saved at ' + savedLimit + '.')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not update the maximum open trades.')
    } finally {
      setMaxOpenSaving(false)
    }
  }

  return <section className="panel workspace-panel" aria-labelledby="workspace-title">
    <div className="workspace-heading">
      <div className="workspace-heading-copy">
        <p className="eyebrow">DEMO ACCOUNT CONTROLS</p>
        <h2 id="workspace-title">Risk, exposure & workspaces</h2>
        <p className="muted">Set your demo risk per trade and maximum simultaneous positions, then organise your trading profiles.</p>
      </div>
      <span className="workspace-count">{workspaces.length} {workspaces.length === 1 ? 'WORKSPACE' : 'WORKSPACES'}</span>
    </div>

    <section className="workspace-section" aria-label="Choose active workspace">
      <div className="workspace-section-heading"><div><b>Your environments</b><small>Select the profile you want to work in.</small></div></div>
      <div className="workspace-switcher">
        {workspaces.map(item => <button type="button" key={item.id} className={item.id === active.id ? 'workspace-choice active' : 'workspace-choice'} aria-pressed={item.id === active.id} onClick={() => { setActiveId(item.id); setNotice(`Switched to ${item.name}.`) }}>
          <span className="workspace-choice-icon" aria-hidden="true">▦</span>
          <span className="workspace-choice-text"><b>{item.name}</b><small>{item.broker} · {item.accountType === 'Demo' ? 'Trading account' : 'Real account'}</small></span>
          {item.id === active.id && <span className="workspace-active-mark">ACTIVE</span>}
        </button>)}
      </div>
    </section>

    <section className="workspace-section" aria-label="Workspace profile">
      <div className="workspace-section-heading"><div><b>Workspace profile</b><small>Set the broker and preferences for this environment.</small></div></div>
      <div className="workspace-fields">
        <label className="workspace-field workspace-field-wide"><span>Workspace name</span><input id="workspace-name" value={active.name} onChange={event => updateActive({name:event.target.value})} maxLength={48} placeholder="Name this workspace" /></label>
        <label className="workspace-field"><span>Broker</span><select id="workspace-broker" value={active.broker} onChange={event => updateActive({broker:event.target.value})}><option>Not connected</option><option>Exness</option><option>Headway</option><option>Other</option></select></label>
        <label className="workspace-field"><span>Account type</span><select id="workspace-account" value={active.accountType} onChange={event => updateActive({accountType:event.target.value as Workspace['accountType']})}><option value="Demo">Trading account</option><option value="Live">Real account</option></select></label>
      </div>
    </section>

    <section className="workspace-section workspace-auto-trading" aria-label="Demo Auto Trading settings">
      <div className="workspace-risk-head workspace-auto-trading-head">
        <div>
          <b>Demo Auto Trading</b>
          <small>{demoAutoTradeEnabled ? "ON · Validated setups open automatically in your simulated account." : "OFF · Setups wait for your manual approval."}</small>
        </div>
        <button
          type="button"
          className={demoAutoTradeEnabled ? "workspace-auto-toggle is-on" : "workspace-auto-toggle is-off"}
          aria-pressed={demoAutoTradeEnabled}
          aria-label={demoAutoTradeEnabled ? "Turn Demo Auto Trading off" : "Turn Demo Auto Trading on"}
          disabled={demoAutoTradeBusy || !demoAutoTradeCanToggle}
          onClick={onToggleDemoAutoTrade}
        >
          <span className="workspace-auto-toggle-track" aria-hidden="true"><i /></span>
          <span>{demoAutoTradeBusy ? "Saving…" : demoAutoTradeEnabled ? "ON" : "OFF"}</span>
        </button>
      </div>
      {!demoAutoTradeCanToggle ? <small className="workspace-auto-trading-note">Create your demo account before enabling automatic entries.</small> : null}
      {demoAutoTradeMessage ? <p className="workspace-auto-trading-message" role="status" aria-live="polite">{demoAutoTradeMessage}</p> : null}
    </section>

    <section className="workspace-section" aria-label="Demo account risk settings">
      <div className="workspace-risk-head">
        <div>
          <b>Demo risk per trade</b>
          <small>Account-wide setting · applied to automatic and manual demo entries</small>
          <small className="workspace-saved-risk">Currently saved on the trading account: <strong>{formatRisk(demoRiskPct)}%</strong></small>
        </div>
        <strong>{formatRisk(riskDraft)}%</strong>
      </div>
      <input className="workspace-risk-slider" id="workspace-risk" aria-label="Demo risk per trade" type="range" min="0.25" max="5" step="0.25" value={riskDraft} onChange={event => { setRiskDraft(Number(event.target.value)); setRiskDirty(true) }} />
      <div className="workspace-range-labels"><span>0.25% · Conservative</span><span>5% · Maximum</span></div>
      <p className="workspace-helper">Choose a risk, then tap Apply to save it to the shared trading account. The Trade dashboard and new automatic/manual entries use the saved value. Forex lot sizes are calculated within this budget; fixed XAUUSD 0.01 and BTCUSD 0.03 volumes are rejected when they exceed it.</p>
      <button type="button" className="workspace-create-button" disabled={riskSaving || !riskDirty || !demoAutoTradeCanToggle} onClick={() => void saveDemoRisk()}>{riskSaving ? 'Applying…' : riskDirty ? 'Apply ' + formatRisk(riskDraft) + '% risk setting' : 'Risk saved · ' + formatRisk(demoRiskPct) + '%'}</button>
    </section>

    <section className="workspace-section" aria-label="Maximum open demo trades">
      <div className="workspace-risk-head">
        <div>
          <b>Maximum open trades</b>
          <small>Demo account-wide limit · applies to automatic and manual entries</small>
          <small className="workspace-saved-risk">Currently saved: <strong>{maxOpenTrades} {maxOpenTrades === 1 ? 'trade' : 'trades'}</strong></small>
        </div>
        <strong>{maxOpenDraft}</strong>
      </div>
      <input className="workspace-risk-slider" id="workspace-max-open-trades" aria-label="Maximum open demo trades" type="range" min="1" max="3" step="1" value={maxOpenDraft} onChange={event => { setMaxOpenDraft(Number(event.target.value)); setMaxOpenDirty(true) }} />
      <div className="workspace-range-labels"><span>1 · One position</span><span>3 · Maximum</span></div>
      <p className="workspace-helper">TradeSight will not open more than this number of simultaneous demo positions. Existing positions are not closed if you lower the limit; new entries wait until open positions fall below the selected limit.</p>
      <button type="button" className="workspace-create-button" disabled={maxOpenSaving || !maxOpenDirty || !demoAutoTradeCanToggle} onClick={() => void saveMaxOpenTrades()}>{maxOpenSaving ? 'Applying…' : maxOpenDirty ? 'Apply ' + maxOpenDraft + ' open-trade limit' : 'Limit saved · ' + maxOpenTrades}</button>
    </section>

    <section className="workspace-section" aria-label="Markets">
      <div className="workspace-section-heading"><div><b>Markets in this workspace</b><small>Choose the instruments shown for this profile.</small></div></div>
      <div className="workspace-markets">
        {(['XAUUSD','BTCUSD','EURUSD','GBPUSD','USDJPY','AUDUSD','USDCAD','USDCHF','NZDUSD','USDNGN','EURGBP'] as const).map(symbol => <button type="button" key={symbol} className={active.symbols.includes(symbol) ? 'workspace-market selected' : 'workspace-market'} aria-pressed={active.symbols.includes(symbol)} onClick={() => toggleSymbol(symbol)}><span>{active.symbols.includes(symbol) ? '✓' : '+'}</span>{symbol}</button>)}
      </div>
    </section>

    <section className="workspace-create">
      <div><b>Create another workspace</b><small>Add a separate profile for another account or strategy.</small></div>
      <div className="workspace-create-controls"><input aria-label="New workspace name" value={newName} onChange={event => setNewName(event.target.value)} onKeyDown={event => { if (event.key === 'Enter') createWorkspace() }} placeholder="e.g. Long-term account" maxLength={48} /><button type="button" className="workspace-create-button" onClick={createWorkspace}>＋ Create workspace</button></div>
    </section>

    <div className="workspace-footer">
      <p className="workspace-notice" role="status">{notice}</p>
      <button type="button" className="workspace-delete" onClick={deleteWorkspace} disabled={workspaces.length === 1}>Delete active workspace</button>
    </div>
    <p className="workspace-storage-note"><span aria-hidden="true">ⓘ</span> Workspaces are currently stored on this device only. Cloud sync, login ownership, signals, notifications and trade histories are not connected yet.</p>
  </section>
}
