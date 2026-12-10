import { useEffect, useState } from 'react'
import { authenticatedFetch, API_BASE_URL, setActiveWorkspaceId, getActiveWorkspaceId, type TradeSightWorkspace } from './authClient'

type Workspace = TradeSightWorkspace
type WorkspaceManagerProps = {
  visible: boolean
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

async function requestJson(path: string, init?: RequestInit): Promise<any> {
  const response = await authenticatedFetch(API_BASE_URL + path, {
    cache: 'no-store',
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
  })
  const json = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(json.detail || 'Workspace request failed.')
  return json
}

export default function WorkspaceManager({
  visible, demoRiskPct, maxOpenTrades, demoAutoTradeEnabled, demoAutoTradeBusy,
  demoAutoTradeCanToggle, demoAutoTradeMessage, onToggleDemoAutoTrade,
  onSaveDemoRisk, onSaveMaxOpenTrades,
}: WorkspaceManagerProps) {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [activeId, setActiveId] = useState<string>(() => getActiveWorkspaceId() || '')
  const [newName, setNewName] = useState('')
  const [newStartingBalance, setNewStartingBalance] = useState('300000')
  const [notice, setNotice] = useState('Open Profile to load your cloud workspaces.')
  const [busy, setBusy] = useState(false)
  const [riskDraft, setRiskDraft] = useState(demoRiskPct)
  const [riskDirty, setRiskDirty] = useState(false)
  const [riskSaving, setRiskSaving] = useState(false)
  const [maxOpenDraft, setMaxOpenDraft] = useState(maxOpenTrades)
  const [maxOpenDirty, setMaxOpenDirty] = useState(false)
  const [maxOpenSaving, setMaxOpenSaving] = useState(false)
  const active = workspaces.find(item => item.id === activeId) || workspaces[0]
  const formatRisk = (value: number) => Number(value.toFixed(2)).toString()

  const refreshWorkspaces = async () => {
    const result = await requestJson('/api/v1/auth/workspaces')
    const items = Array.isArray(result.items) ? result.items as Workspace[] : []
    if (!items.length) throw new Error('No workspace is attached to this account.')
    setWorkspaces(items)
    const saved = getActiveWorkspaceId() || '' || ''
    const selected = items.some(item => item.id === saved) ? saved : items[0].id
    setActiveId(selected)
    if (selected !== saved) setActiveWorkspaceId(selected)
    setNotice('Workspace data is saved to your TradeSight account and syncs across devices.')
  }

  useEffect(() => {
    // The Profile panel stays mounted while hidden. Avoid its network request
    // until the user actually opens Profile.
    if (!visible) return
    let activeEffect = true
    setNotice('Loading your cloud workspaces…')
    void requestJson('/api/v1/auth/workspaces').then(result => {
      if (!activeEffect) return
      const items = Array.isArray(result.items) ? result.items as Workspace[] : []
      setWorkspaces(items)
      const saved = getActiveWorkspaceId() || ''
      const selected = items.some(item => item.id === saved) ? saved : items[0]?.id || ''
      setActiveId(selected)
      if (selected && selected !== saved) setActiveWorkspaceId(selected)
      setNotice(items.length ? 'Workspace data is saved to your TradeSight account and syncs across devices.' : 'Create a workspace to get started.')
    }).catch(error => {
      if (activeEffect) setNotice(error instanceof Error ? error.message : 'Could not load workspaces.')
    })
    return () => { activeEffect = false }
  }, [visible])

  useEffect(() => { if (!riskDirty) setRiskDraft(demoRiskPct) }, [demoRiskPct, riskDirty])
  useEffect(() => { if (!maxOpenDirty) setMaxOpenDraft(maxOpenTrades) }, [maxOpenTrades, maxOpenDirty])

  const switchWorkspace = (item: Workspace) => {
    setActiveId(item.id)
    setActiveWorkspaceId(item.id)
    setRiskDirty(false)
    setMaxOpenDirty(false)
    setNotice('Switched to ' + item.name + '. Loading its independent trading account…')
  }

  const updateActive = (patch: Partial<Workspace>) => {
    if (!active) return
    setWorkspaces(items => items.map(item => item.id === active.id ? { ...item, ...patch } : item))
  }

  const saveWorkspace = async () => {
    if (!active) return
    setBusy(true)
    setNotice('')
    try {
      const saved = await requestJson('/api/v1/auth/workspaces/' + encodeURIComponent(active.id), {
        method: 'PATCH',
        body: JSON.stringify({
          name: active.name, broker: active.broker,
          accountType: active.accountType, symbols: active.symbols,
        }),
      })
      setWorkspaces(items => items.map(item => item.id === active.id ? saved : item))
      setNotice('Workspace settings saved to your account.')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not save workspace settings.')
    } finally { setBusy(false) }
  }

  const createWorkspace = async () => {
    const name = newName.trim()
    const amount = Number(newStartingBalance)
    if (!name) { setNotice('Enter a workspace name first.'); return }
    if (!Number.isFinite(amount) || amount <= 0 || amount > 1_000_000_000_000) {
      setNotice('Enter a starting balance greater than ₦0 and no more than ₦1 trillion.')
      return
    }
    setBusy(true)
    setNotice('')
    try {
      const item = await requestJson('/api/v1/auth/workspaces', {
        method: 'POST',
        body: JSON.stringify({ name, starting_balance: amount }),
      })
      await refreshWorkspaces()
      switchWorkspace(item)
      setNewName('')
      setNotice('Workspace and its separate demo account created successfully.')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not create workspace.')
    } finally { setBusy(false) }
  }

  const deleteWorkspace = async () => {
    if (!active || workspaces.length <= 1) return
    if (!window.confirm('Delete "' + active.name + '" and remove it from your account? Its demo trades and balance will no longer be available.')) return
    setBusy(true)
    try {
      await requestJson('/api/v1/auth/workspaces/' + encodeURIComponent(active.id), { method: 'DELETE' })
      const remaining = workspaces.filter(item => item.id !== active.id)
      setWorkspaces(remaining)
      switchWorkspace(remaining[0])
      setNotice('Workspace deleted.')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not delete workspace.')
    } finally { setBusy(false) }
  }

  const toggleSymbol = (symbol: string) => {
    if (!active) return
    const selected = active.symbols.includes(symbol)
    updateActive({ symbols: selected ? active.symbols.filter(item => item !== symbol) : [...active.symbols, symbol] })
  }

  const saveDemoRisk = async () => {
    if (!Number.isFinite(riskDraft) || riskDraft < 0.25 || riskDraft > 5) {
      setNotice('Choose a demo risk between 0.25% and 5%.')
      return
    }
    setRiskSaving(true)
    try {
      const saved = await onSaveDemoRisk(riskDraft)
      setRiskDraft(saved); setRiskDirty(false)
      setNotice('Demo account risk saved at ' + formatRisk(saved) + '%.')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not update demo risk.')
    } finally { setRiskSaving(false) }
  }

  const saveMaxOpenTrades = async () => {
    if (!Number.isInteger(maxOpenDraft) || maxOpenDraft < 1 || maxOpenDraft > 3) {
      setNotice('Choose between 1 and 3 maximum open demo trades.')
      return
    }
    setMaxOpenSaving(true)
    try {
      const saved = await onSaveMaxOpenTrades(maxOpenDraft)
      setMaxOpenDraft(saved); setMaxOpenDirty(false)
      setNotice('Maximum open demo trades saved at ' + saved + '.')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not update the open-trade limit.')
    } finally { setMaxOpenSaving(false) }
  }

  return <section className="panel workspace-panel" aria-labelledby="workspace-title">
    <div className="workspace-heading">
      <div className="workspace-heading-copy">
        <p className="eyebrow">YOUR TRADING ENVIRONMENTS</p>
        <h2 id="workspace-title">Workspaces & risk controls</h2>
        <p className="muted">Every workspace has its own balance, positions, pending orders, settings and trade history.</p>
      </div>
      <span className="workspace-count">{workspaces.length} {workspaces.length === 1 ? 'WORKSPACE' : 'WORKSPACES'}</span>
    </div>

    <section className="workspace-section" aria-label="Choose active workspace">
      <div className="workspace-section-heading"><div><b>Your workspaces</b><small>Switching changes the entire trading account.</small></div></div>
      <div className="workspace-switcher">
        {workspaces.map(item => <button type="button" key={item.id} className={item.id === active?.id ? 'workspace-choice active' : 'workspace-choice'} aria-pressed={item.id === active?.id} onClick={() => switchWorkspace(item)}>
          <span className="workspace-choice-icon" aria-hidden="true">▦</span>
          <span className="workspace-choice-text"><b>{item.name}</b><small>{item.broker} · {item.accountType === 'Demo' ? 'Demo account' : 'Live profile'}</small></span>
          {item.id === active?.id && <span className="workspace-active-mark">ACTIVE</span>}
        </button>)}
      </div>
    </section>

    {active && <>
      <section className="workspace-section" aria-label="Workspace profile">
        <div className="workspace-section-heading"><div><b>Workspace profile</b><small>These preferences are stored online with this workspace.</small></div></div>
        <div className="workspace-fields">
          <label className="workspace-field workspace-field-wide"><span>Workspace name</span><input value={active.name} onChange={event => updateActive({ name: event.target.value })} maxLength={48} /></label>
          <label className="workspace-field"><span>Broker</span><select value={active.broker} onChange={event => updateActive({ broker: event.target.value })}><option>Not connected</option><option>Exness</option><option>Headway</option><option>Other</option></select></label>
          <label className="workspace-field"><span>Account type</span><select value={active.accountType} onChange={event => updateActive({ accountType: event.target.value as Workspace['accountType'] })}><option value="Demo">Demo account</option><option value="Live">Live profile</option></select></label>
        </div>
        <button type="button" className="workspace-create-button" disabled={busy} onClick={() => void saveWorkspace()}>Save workspace settings</button>
      </section>

      <section className="workspace-section workspace-auto-trading" aria-label="Demo Auto Trading settings">
        <div className="workspace-risk-head workspace-auto-trading-head">
          <div><b>Demo Auto Trading</b><small>{demoAutoTradeEnabled ? 'ON · Validated setups can open automatically.' : 'OFF · Setups wait for manual approval.'}</small></div>
          <button type="button" className={demoAutoTradeEnabled ? 'workspace-auto-toggle is-on' : 'workspace-auto-toggle is-off'} aria-pressed={demoAutoTradeEnabled} disabled={demoAutoTradeBusy || !demoAutoTradeCanToggle} onClick={onToggleDemoAutoTrade}>
            <span className="workspace-auto-toggle-track" aria-hidden="true"><i /></span>
            <span>{demoAutoTradeBusy ? 'Saving…' : demoAutoTradeEnabled ? 'ON' : 'OFF'}</span>
          </button>
        </div>
        {!demoAutoTradeCanToggle ? <small className="workspace-auto-trading-note">Create a demo account before enabling automatic entries.</small> : null}
        {demoAutoTradeMessage ? <p className="workspace-auto-trading-message" role="status">{demoAutoTradeMessage}</p> : null}
      </section>

      <section className="workspace-section" aria-label="Demo account risk settings">
        <div className="workspace-risk-head"><div><b>Demo risk per trade</b><small>Applies only to this workspace account.</small><small className="workspace-saved-risk">Saved: <strong>{formatRisk(demoRiskPct)}%</strong></small></div><strong>{formatRisk(riskDraft)}%</strong></div>
        <input className="workspace-risk-slider" aria-label="Demo risk per trade" type="range" min="0.25" max="5" step="0.25" value={riskDraft} onChange={event => { setRiskDraft(Number(event.target.value)); setRiskDirty(true) }} />
        <div className="workspace-range-labels"><span>0.25% · Conservative</span><span>5% · Maximum</span></div>
        <button type="button" className="workspace-create-button" disabled={riskSaving || !riskDirty} onClick={() => void saveDemoRisk()}>{riskSaving ? 'Applying…' : riskDirty ? 'Apply ' + formatRisk(riskDraft) + '% risk' : 'Risk saved · ' + formatRisk(demoRiskPct) + '%'}</button>
      </section>

      <section className="workspace-section" aria-label="Maximum open demo trades">
        <div className="workspace-risk-head"><div><b>Maximum open trades</b><small>Separate limit for this workspace account.</small><small className="workspace-saved-risk">Saved: <strong>{maxOpenTrades}</strong></small></div><strong>{maxOpenDraft}</strong></div>
        <input className="workspace-risk-slider" aria-label="Maximum open demo trades" type="range" min="1" max="3" step="1" value={maxOpenDraft} onChange={event => { setMaxOpenDraft(Number(event.target.value)); setMaxOpenDirty(true) }} />
        <div className="workspace-range-labels"><span>1 · One position</span><span>3 · Maximum</span></div>
        <button type="button" className="workspace-create-button" disabled={maxOpenSaving || !maxOpenDirty} onClick={() => void saveMaxOpenTrades()}>{maxOpenSaving ? 'Applying…' : maxOpenDirty ? 'Apply ' + maxOpenDraft + ' open-trade limit' : 'Limit saved · ' + maxOpenTrades}</button>
      </section>

      <section className="workspace-section" aria-label="Markets">
        <div className="workspace-section-heading"><div><b>Markets in this workspace</b><small>Choose the instruments shown for this profile.</small></div></div>
        <div className="workspace-markets">
          {(['XAUUSD','BTCUSD','EURUSD','GBPUSD','USDJPY','AUDUSD','USDCAD','USDCHF','NZDUSD','USDNGN','EURGBP'] as const).map(symbol => <button type="button" key={symbol} className={active.symbols.includes(symbol) ? 'workspace-market selected' : 'workspace-market'} aria-pressed={active.symbols.includes(symbol)} onClick={() => toggleSymbol(symbol)}><span>{active.symbols.includes(symbol) ? '✓' : '+'}</span>{symbol}</button>)}
        </div>
      </section>
    </>}

    <section className="workspace-create">
      <div><b>Create another workspace</b><small>Each new workspace starts with its own demo balance.</small></div>
      <div className="workspace-create-controls">
        <input aria-label="New workspace name" value={newName} onChange={event => setNewName(event.target.value)} onKeyDown={event => { if (event.key === 'Enter') void createWorkspace() }} placeholder="e.g. Swing trading" maxLength={48} />
        <input aria-label="New workspace starting balance in NGN" inputMode="decimal" type="number" min="1" max="1000000000000" value={newStartingBalance} onChange={event => setNewStartingBalance(event.target.value)} />
        <button type="button" className="workspace-create-button" disabled={busy} onClick={() => void createWorkspace()}>{busy ? 'Working…' : '＋ Create workspace'}</button>
      </div>
    </section>
    <div className="workspace-footer">
      <p className="workspace-notice" role="status" aria-live="polite">{notice}</p>
      <button type="button" className="workspace-delete" onClick={() => void deleteWorkspace()} disabled={busy || workspaces.length <= 1}>Delete active workspace</button>
    </div>
    <p className="workspace-storage-note"><span aria-hidden="true">ⓘ</span> Workspace accounts and trading history are stored separately on TradeSight servers and follow your account across devices. No nested workspaces.</p>
  </section>
}
