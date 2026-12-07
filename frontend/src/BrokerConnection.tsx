import { useEffect, useMemo, useState } from 'react'
import { readDataCache, writeDataCache } from './dataCache'

const API = 'https://goldsight-ai-api.onrender.com'

type Position = {
  ticket?: string; symbol?: string; type?: string; volume?: number
  price_open?: number; price_current?: number; stop_loss?: number
  take_profit?: number; profit?: number; swap?: number; time?: number
  trade_targets?: number[]; reached_targets?: number[]
}
type Snapshot = {
  account_type?: string
  broker?: string
  server?: string
  account_login?: string
  account_currency?: string
  leverage?: number
  terminal?: string
  terminal_build?: string
  connected?: boolean
  open_positions?: number
  balance?: number
  equity?: number
  free_margin?: number
  received_at?: string
  position_items?: Position[]
  recent_closed_trades?: Array<{
    ticket?: string; symbol?: string; type?: string; volume?: number
    price?: number; profit?: number; swap?: number; commission?: number; time?: number
  }>
}
type BridgeStatus = {
  status: string
  device_id: string
  device_name: string
  created_at?: string
  last_seen_at?: string | null
  snapshot?: Snapshot | null
  read_only: boolean
  order_execution_enabled: boolean
  cached?: boolean
  client_checked_at?: string
}
type ExecutionSettings = {
  server_execution_available: boolean
  live_trading_available: boolean
  execution_enabled: boolean
  auto_trade_enabled: boolean
  risk_percent: number
  max_open_positions: number
  account_type?: string
  broker?: string
  terminal_connected: boolean
  order_execution_enabled_in_terminal: boolean
  terminal_ready: boolean
  readiness_message?: string | null
}
type LiveSignal = {
  status?: string
  side?: string
  entry?: number | null
  stop_loss?: number | null
  take_profits?: number[]
  timeframe?: string | null
  signal_time?: string | null
  confidence?: number | null
  signal_fresh?: boolean
}
type PricePoint = { sampled_at: string; price_current: number; profit: number; swap: number }
type BrokerConnectionProps = {
  authToken?: string
  signal?: LiveSignal
  symbol?: string
  timeframe?: string
  onAuthenticated?: (token: string, status: BridgeStatus) => void
  onDisconnect?: () => void
}

function money(value?: number, currency?: string) {
  if (value == null || !Number.isFinite(value)) return '—'
  return (currency ? currency + ' ' : '') + value.toLocaleString('en-NG', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}
function tradeTime(value?: number) {
  if (!value || !Number.isFinite(value)) return '—'
  return new Intl.DateTimeFormat('en-NG', { timeZone: 'Africa/Lagos', dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value * 1000))
}
function dateLabel(value?: string | null) {
  if (!value) return 'No heartbeat received yet'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? 'Unknown' : new Intl.DateTimeFormat('en-NG', {
    timeZone: 'Africa/Lagos', dateStyle: 'medium', timeStyle: 'short',
  }).format(date) + ' WAT'
}
function sparkline(points: PricePoint[]) {
  if (points.length < 2) return ''
  const values = points.map(point => point.price_current)
  const low = Math.min(...values), high = Math.max(...values)
  const range = high - low || 1
  return values.map((value, index) => {
    const x = 2 + index * 96 / Math.max(1, values.length - 1)
    const y = 27 - (value - low) * 23 / range
    return (index ? 'L' : 'M') + x.toFixed(1) + ' ' + y.toFixed(1)
  }).join(' ')
}
async function parseResponse(response: Response) {
  const raw = await response.text()
  let result: any = {}
  try { result = raw ? JSON.parse(raw) : {} } catch { result = { detail: raw || 'The API returned an empty response.' } }
  if (!response.ok) throw new Error(result.detail || result.message || `TradeSight API returned HTTP ${response.status}.`)
  return result
}
function requestError(error: unknown) {
  if (error instanceof Error) return error.message
  return 'Unknown browser network error.'
}
async function checkApiReachability() {
  let response: Response
  try {
    response = await fetch(API + '/api/v1/health', { cache: 'no-store', mode: 'cors' })
  } catch (error) {
    throw new Error(`Stage 1/3 — API reachability failed at ${API}/api/v1/health: ${requestError(error)}. The browser could not reach the TradeSight API.`)
  }
  if (!response.ok) {
    throw new Error(`Stage 1/3 — API reachability returned HTTP ${response.status} from ${API}/api/v1/health.`)
  }
  return parseResponse(response)
}
async function fetchSettings(token: string): Promise<ExecutionSettings> {
  if (!token.trim()) throw new Error('A paired MT5 device token is required to load execution settings.')
  const response = await fetch(API + '/api/v1/mt5-bridge/execution-settings', {
    headers: { Authorization: 'Bearer ' + token },
    cache: 'no-store',
  })
  return parseResponse(response) as Promise<ExecutionSettings>
}
async function fetchBridgeStatus(token: string): Promise<BridgeStatus> {
  if (!token.trim()) throw new Error('A paired MT5 device token is required to load terminal status.')
  const response = await fetch(API + '/api/v1/mt5-bridge/status', {
    headers: { Authorization: 'Bearer ' + token },
    cache: 'no-store',
  })
  return await parseResponse(response) as BridgeStatus
}

export default function BrokerConnection({ authToken = '', signal, symbol = '', timeframe = '', onAuthenticated, onDisconnect }: BrokerConnectionProps) {
  const [token, setToken] = useState(authToken)
  const [status, setStatus] = useState<BridgeStatus | null>(() => {
    const saved = readDataCache<BridgeStatus | null>('goldsight-mt5-bridge-snapshot-v1', null)
    return saved ? { ...saved, status: 'CACHED', cached: true } : null
  })
  const [settings, setSettings] = useState<ExecutionSettings | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [showToken, setShowToken] = useState(false)
  const [history, setHistory] = useState<Record<string, PricePoint[]>>({})
  const [pendingAction, setPendingAction] = useState(false)

  const snapshot = status?.snapshot
  const heartbeatTime = status?.last_seen_at || snapshot?.received_at || null
  const recent = !status?.cached && heartbeatTime ? Date.now() - new Date(heartbeatTime).getTime() < 90000 : false
  const positions = snapshot?.position_items || []
  const signalSide = String(signal?.side || signal?.status || '').toUpperCase()
  const signalTargets = Array.isArray(signal?.take_profits) ? signal!.take_profits!.map(Number) : []
  const signalReady = ['BUY', 'SELL'].includes(signalSide) &&
    Number.isFinite(Number(signal?.entry)) && Number(signal?.entry) > 0 &&
    Number.isFinite(Number(signal?.stop_loss)) && Number(signal?.stop_loss) > 0 &&
    signalTargets.length >= 3 && signalTargets.slice(0, 4).every(value => Number.isFinite(value) && value > 0)
  const activePnl = positions.reduce((sum, item) => sum + (item.profit || 0) + (item.swap || 0), 0)
  const liveToken = authToken || token
  const riskOptions = useMemo(() => [0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4, 5], [])
  const positionLimitOptions = useMemo(() => [1, 2, 3], [])

  const refreshStatus = async (clean = liveToken) => {
    if (!clean) return
    const result = await fetchBridgeStatus(clean)
    const refreshed = { ...result, client_checked_at: new Date().toISOString() }
    setStatus(refreshed)
    writeDataCache('goldsight-mt5-bridge-snapshot-v1', refreshed)
    return refreshed
  }

  const refreshSettings = async (clean = liveToken): Promise<ExecutionSettings> => {
    if (!clean) throw new Error('A paired MT5 device token is required to load execution settings.')
    const refreshed = await fetchSettings(clean)
    setSettings(refreshed)
    return refreshed
  }

  const connect = async () => {
    const clean = token.trim()
    if (clean.length < 40) {
      setError('Paste the full device token created during administrator pairing.')
      return
    }
    setBusy(true); setError(''); setMessage('')
    try {
      await checkApiReachability()
      let refreshed: BridgeStatus | undefined
      try {
        refreshed = await refreshStatus(clean)
      } catch (err) {
        throw new Error(`Stage 2/3 — API is reachable, but MT5 device verification failed: ${requestError(err)}. If this says "Failed to fetch", the browser's Authorization preflight or the backend connection is failing.`)
      }
      let execution: ExecutionSettings
      try {
        execution = await refreshSettings(clean)
      } catch (err) {
        throw new Error(`Stage 3/3 — MT5 device status succeeded, but execution settings failed: ${requestError(err)}.`)
      }
      setToken(clean)
      onAuthenticated?.(clean, refreshed!)
      setMessage(execution?.terminal_ready
        ? 'Exness MT5 terminal linked. Live execution remains separately armed in TradeSight Settings.'
        : 'Terminal linked. ' + (execution?.readiness_message || 'Complete the terminal setup before enabling orders.'))
    } catch (err) {
      if (!status) setStatus(null)
      setError(err instanceof Error ? err.message : 'Connection check failed. Saved bridge data is retained.')
    } finally { setBusy(false) }
  }

  const disconnect = () => {
    setStatus(null); setSettings(null); setToken(''); setError(''); setMessage('')
    onDisconnect?.()
    try { window.localStorage.removeItem('goldsight-mt5-bridge-snapshot-v1') } catch {}
  }

  useEffect(() => {
    if (authToken && authToken !== token) setToken(authToken)
  }, [authToken, token])

  useEffect(() => {
    if (!authToken) return
    let active = true
    let statusBusy = false
    let settingsBusy = false
    const refresh = () => {
      // Refresh the broker snapshot as well as execution settings. The snapshot
      // owns last_seen_at, open positions, floating P/L and broker account data.
      if (!statusBusy) {
        statusBusy = true
        void fetchBridgeStatus(authToken)
          .then(value => {
            if (!active) return
            const refreshed = { ...value, client_checked_at: new Date().toISOString() }
            setStatus(refreshed)
            writeDataCache('goldsight-mt5-bridge-snapshot-v1', refreshed)
          })
          .catch(() => undefined)
          .finally(() => { statusBusy = false })
      }
      if (!settingsBusy) {
        settingsBusy = true
        void fetchSettings(authToken)
          .then(value => { if (active) setSettings(value) })
          .catch(() => undefined)
          .finally(() => { settingsBusy = false })
      }
    }
    refresh()
    const timer = window.setInterval(refresh, 5000)
    return () => { active = false; window.clearInterval(timer) }
  }, [authToken])

  useEffect(() => {
    const sync = () => {
      const latest = readDataCache<BridgeStatus | null>('goldsight-mt5-bridge-snapshot-v1', null)
      if (!latest) return
      setStatus(current => JSON.stringify(current) === JSON.stringify(latest) ? current : latest)
    }
    const timer = window.setInterval(sync, 3000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    const clean = liveToken
    if (!clean || !positions.length) {
      setHistory({})
      return
    }
    let active = true
    const loadHistory = async () => {
      const entries = await Promise.all(positions.map(async position => {
        const ticket = String(position.ticket || '')
        if (!ticket) return [ticket, []] as const
        try {
          const response = await fetch(API + '/api/v1/mt5-bridge/positions/' + encodeURIComponent(ticket) + '/history?limit=300', {
            headers: { Authorization: 'Bearer ' + clean }, cache: 'no-store',
          })
          const result = await parseResponse(response)
          return [ticket, Array.isArray(result.points) ? result.points as PricePoint[] : []] as const
        } catch { return [ticket, []] as const }
      }))
      if (active) setHistory(Object.fromEntries(entries.filter(([ticket]) => ticket)))
    }
    void loadHistory()
    const timer = window.setInterval(() => { void loadHistory() }, 10000)
    return () => { active = false; window.clearInterval(timer) }
  }, [liveToken, positions.map(position => position.ticket).join(',')])

  const saveSettings = async (next: Partial<ExecutionSettings>) => {
    if (!liveToken || !settings) return
    setBusy(true); setError(''); setMessage('')
    try {
      const response = await fetch(API + '/api/v1/mt5-bridge/execution-settings', {
        method: 'PUT',
        headers: { Authorization: 'Bearer ' + liveToken, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          execution_enabled: next.execution_enabled ?? settings.execution_enabled,
          auto_trade_enabled: next.auto_trade_enabled ?? settings.auto_trade_enabled,
          risk_percent: next.risk_percent ?? settings.risk_percent,
          max_open_positions: next.max_open_positions ?? settings.max_open_positions,
        }),
      })
      const updated = await parseResponse(response) as ExecutionSettings
      setSettings(updated)
      setMessage('Broker execution settings saved.')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not update broker execution settings.')
    } finally { setBusy(false) }
  }

  const waitForCommand = async (commandId: string, actionLabel: string) => {
    setPendingAction(true)
    setMessage(actionLabel + ' queued. Waiting for Exness MT5 confirmation…')
    try {
      for (let attempt = 0; attempt < 30; attempt++) {
        await new Promise(resolve => window.setTimeout(resolve, 2000))
        const response = await fetch(API + '/api/v1/mt5-bridge/orders?limit=30', {
          headers: { Authorization: 'Bearer ' + liveToken }, cache: 'no-store',
        })
        const result = await parseResponse(response)
        const command = (result.orders || []).find((item: any) => item.command_id === commandId)
        if (!command) continue
        if (command.status === 'FILLED') {
          setMessage(actionLabel + ' confirmed by Exness MT5. Broker ticket: ' + (command.result?.broker_order_ticket || 'confirmed'))
          await refreshStatus()
          return
        }
        if (command.status === 'REJECTED' || command.status === 'EXPIRED') {
          setMessage(actionLabel + ' not executed: ' + (command.result?.reason || command.status))
          return
        }
      }
      setMessage(actionLabel + ' is still awaiting MT5 confirmation. Keep the Exness terminal running; no fill is assumed.')
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'The order status could not be refreshed.')
    } finally { setPendingAction(false) }
  }

  const takeLiveTrade = async () => {
    if (!liveToken || !signalReady || !settings?.execution_enabled || pendingAction) return
    const cleanSymbol = String(symbol || '').toUpperCase()
    const keyBase = [cleanSymbol, timeframe || signal?.timeframe || '', signalSide, signal?.signal_time || signal?.entry || ''].join(':')
    const idempotencyKey = ('v1-manual:' + keyBase).replace(/[^A-Za-z0-9._:-]/g, '').slice(0, 120)
    setPendingAction(true); setMessage('')
    try {
      const response = await fetch(API + '/api/v1/mt5-bridge/orders', {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + liveToken, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          symbol: cleanSymbol,
          side: signalSide,
          timeframe: String(timeframe || signal?.timeframe || ''),
          entry: Number(signal?.entry),
          stop_loss: Number(signal?.stop_loss),
          take_profits: signalTargets.slice(0, 4),
          confidence: signal?.confidence ?? 0,
          setup_id: signal?.signal_time || keyBase,
          idempotency_key: idempotencyKey,
          automatic: false,
        }),
      })
      const queued = await parseResponse(response)
      setPendingAction(false)
      await waitForCommand(String(queued.command_id), 'Live trade')
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Trade request could not be submitted.')
      setPendingAction(false)
    }
  }

  const closePosition = async (position: Position) => {
    if (!liveToken || !settings?.server_execution_available || !settings?.terminal_ready || !position.ticket || !position.symbol || pendingAction) return
    setPendingAction(true); setMessage('')
    try {
      const response = await fetch(API + '/api/v1/mt5-bridge/positions/' + encodeURIComponent(String(position.ticket)) + '/close', {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + liveToken, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          symbol: position.symbol,
          idempotency_key: ('close:' + position.ticket + ':' + Date.now()).slice(0, 120),
        }),
      })
      const queued = await parseResponse(response)
      setPendingAction(false)
      await waitForCommand(String(queued.command_id), 'Close request')
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Close request could not be submitted.')
      setPendingAction(false)
    }
  }

  const executionPanel = settings ? <div className="bridge-execution-settings">
    <div className="bridge-section-heading"><strong>External MT5 auto-trading controls</strong><span className={settings.server_execution_available && settings.terminal_ready ? 'bridge-good' : 'bridge-waiting'}>{settings.server_execution_available && settings.terminal_ready ? 'READY TO ARM' : 'NOT ARMED'}</span></div>
    <p className="muted">Orders are sent from TradeSight to the paired Exness MT5 terminal. Broker fills—not signal prices—determine your actual position and P/L.</p>
    {!settings.server_execution_available ? <p className="bridge-error">Live order routing is disabled on the TradeSight server. The app cannot switch this on by itself.</p> : null}
    {settings.readiness_message ? <p className="muted">{settings.readiness_message}</p> : null}
    <div className="bridge-settings-grid">
      <div><span>Risk per trade</span>
        <select aria-label="Risk per live trade" value={settings.risk_percent} disabled={busy || !settings.server_execution_available} onChange={event => void saveSettings({ risk_percent: Number(event.target.value) })}>
          {riskOptions.map(value => <option key={value} value={value}>{value}%</option>)}
        </select>
      </div>
      <div><span>Maximum open positions</span>
        <select aria-label="Maximum open MT5 positions" value={settings.max_open_positions} disabled={busy || !settings.server_execution_available} onChange={event => void saveSettings({ max_open_positions: Number(event.target.value) })}>
          {positionLimitOptions.map(value => <option key={value} value={value}>{value} {value === 1 ? 'position' : 'positions'}</option>)}
        </select>
        <small className="muted">Includes positions opened manually on MT5.</small>
      </div>
      <div><span>Broker execution</span>
        <button type="button" className={settings.execution_enabled ? 'refresh selected' : 'refresh'} disabled={busy || !settings.server_execution_available || (!settings.execution_enabled && !settings.terminal_ready)} aria-pressed={settings.execution_enabled} onClick={() => void saveSettings({ execution_enabled: !settings.execution_enabled, auto_trade_enabled: settings.execution_enabled ? false : settings.auto_trade_enabled })}>
          {settings.execution_enabled ? 'Turn OFF' : 'Turn ON'}
        </button>
      </div>
      <div><span>Automatic live trading</span>
        <button type="button" className={settings.auto_trade_enabled ? 'refresh selected' : 'refresh'} disabled={busy || !settings.execution_enabled || !settings.terminal_ready} aria-pressed={settings.auto_trade_enabled} onClick={() => void saveSettings({ auto_trade_enabled: !settings.auto_trade_enabled })}>
          {settings.auto_trade_enabled ? 'Turn OFF' : 'Turn ON'}
        </button>
      </div>
    </div>
    {settings.account_type === 'REAL' && !settings.live_trading_available ? <p className="bridge-error">Real-account order execution is still locked by the server. Account monitoring remains available.</p> : null}
    {signalReady && !settings.auto_trade_enabled ? <button type="button" className="bridge-primary" disabled={!settings.execution_enabled || !settings.terminal_ready || pendingAction} onClick={() => void takeLiveTrade()}>{pendingAction ? 'Processing…' : 'Take Live Trade · ' + cleanSymbolLabel(symbol, signalSide)}</button> : null}
    {settings.auto_trade_enabled ? <p className="muted">Auto Trade is ON. Fresh validated signals are sent to Exness MT5 and remain unconfirmed until the terminal reports a broker fill.</p> : null}
  </div> : null

  return <section className="panel broker-connection-panel">
    <div className="panel-head">
      <div><p className="eyebrow">EXNESS MT5 · LIVE POSITIONS</p><h2>MT5 connection &amp; auto trading</h2><p className="muted">Connect your terminal, control external execution and monitor broker-confirmed positions.</p></div>
      <span className={status ? (recent && snapshot?.connected ? 'bridge-state online' : 'bridge-state waiting') : 'bridge-state offline'}>{status?.cached ? 'LAST SAVED' : status ? (recent && snapshot?.connected ? 'CONNECTED' : 'PAIRED') : 'NOT PAIRED'}</span>
    </div>

    {!status || status.cached ? <>
      <div className="bridge-explainer">
        <b>Connect your Exness MT5 terminal</b>
        <p>Pair the terminal through the secure backend process, then paste its one-time TradeSight device token. The token is kept in memory only; broker passwords are never requested.</p>
      </div>
      <label className="bridge-token-label" htmlFor="bridge-device-token">TradeSight device token</label>
      <div className="bridge-token-row">
        <input id="bridge-device-token" type={showToken ? 'text' : 'password'} autoComplete="off" spellCheck={false} value={token} onChange={event => setToken(event.target.value)} placeholder="Paste your paired MT5 device token" />
        <button type="button" onClick={() => setShowToken(value => !value)}>{showToken ? 'Hide' : 'Show'}</button>
      </div>
      <button type="button" className="bridge-primary" disabled={busy || !token.trim()} onClick={() => void connect()}>{busy ? 'Checking terminal…' : 'Connect Exness MT5'}</button>
      {error && <p className="bridge-error" role="alert">{error}</p>}
      {status?.cached && <p className="muted">The saved snapshot is for reference only. Re-enter your device token to reconnect and manage positions.</p>}
      <ol className="bridge-steps">
        <li>Configure the TradeSight MT5 bridge administrator key and persistent PostgreSQL on the backend.</li>
        <li>Generate a paired device token and attach the TradeSightBridge Expert Advisor to your Exness MT5 terminal.</li>
        <li>Enable remote telemetry in the EA. Keep order execution disabled until the risk and account checks are configured.</li>
      </ol>
    </> : <>
      <div className="bridge-summary">
        <div><span>BROKER</span><strong>{snapshot?.broker || '—'}</strong></div>
        <div><span>ACCOUNT TYPE</span><strong>{snapshot?.account_type || '—'}</strong></div>
        <div><span>OPEN POSITIONS</span><strong>{snapshot?.open_positions ?? '—'}</strong></div>
        <div><span>FLOATING P/L</span><strong className={activePnl >= 0 ? 'bridge-good' : 'bridge-bad'}>{money(activePnl, snapshot?.account_currency)}</strong></div>
        {snapshot?.balance != null && <div><span>BALANCE</span><strong>{money(snapshot.balance, snapshot.account_currency)}</strong></div>}
        {snapshot?.equity != null && <div><span>EQUITY</span><strong>{money(snapshot.equity, snapshot.account_currency)}</strong></div>}
      </div>

      {executionPanel}

      <div className="bridge-detail-section">
        <div className="bridge-section-heading"><strong>Open Exness positions ({positions.length})</strong><span>Broker-confirmed</span></div>
        {!positions.length ? <p className="muted">No open positions are currently reported by Exness MT5.</p> :
          <div className="bridge-record-list">{positions.map((position, index) => {
            const points = history[String(position.ticket || '')] || []
            const pnl = (position.profit || 0) + (position.swap || 0)
            const targetHits = new Set(position.reached_targets || [])
            return <article className="bridge-record" key={position.ticket || index}>
              <div className="bridge-record-head"><strong>{position.symbol || 'Unknown symbol'} · {position.type || '—'}</strong><span>{position.volume ?? '—'} lots</span></div>
              <div className="bridge-record-grid">
                <span>Entry <b>{position.price_open ?? '—'}</b></span><span>Current <b>{position.price_current ?? '—'}</b></span>
                <span>Stop loss <b>{position.stop_loss || 'Not set'}</b></span><span>Final target <b>{position.take_profit || 'Not set'}</b></span>
                <span>Floating P/L <b className={pnl >= 0 ? 'bridge-good' : 'bridge-bad'}>{money(pnl, snapshot?.account_currency)}</b></span>
                <span>Opened <b>{tradeTime(position.time)}</b></span>
              </div>
              <div className="bridge-live-chart">
                <svg viewBox="0 0 100 30" role="img" aria-label={(position.symbol || 'Position') + ' live price movement'}>
                  <path d={sparkline(points)} fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
                <span>{points.length ? points.length + ' broker price samples · 5-second updates' : 'Collecting broker price history…'}</span>
              </div>
              <div className="bridge-target-progress">{[1, 2, 3].map(target => <span key={target} className={targetHits.has(target) ? 'hit' : ''}>TP{target} {position.trade_targets?.[target - 1] ?? '—'}{targetHits.has(target) ? ' ✓' : ''}</span>)}</div>
              {settings?.server_execution_available && settings?.terminal_ready ? <button type="button" className="bridge-secondary danger" disabled={pendingAction || !position.ticket} onClick={() => void closePosition(position)}>{pendingAction ? 'Processing…' : 'Close position'}</button> : null}
            </article>
          })}</div>}
      </div>

      <details className="bridge-detail-section bridge-collapsible">
        <summary><span>Recent closing deals ({snapshot?.recent_closed_trades?.length || 0})</span><span className="bridge-collapse-indicator" aria-hidden="true" /></summary>
        {!snapshot?.recent_closed_trades?.length ? <p className="muted">No closing-deal history received yet.</p> :
          <div className="bridge-record-list">{snapshot.recent_closed_trades.map((trade, index) => <article className="bridge-record" key={trade.ticket || index}>
            <div className="bridge-record-head"><strong>{trade.symbol || 'Unknown symbol'} · {trade.type || '—'}</strong><span>{trade.volume ?? '—'} lots</span></div>
            <div className="bridge-record-grid">
              <span>Close price <b>{trade.price ?? '—'}</b></span>
              <span>Net result <b className={(trade.profit || 0) + (trade.swap || 0) + (trade.commission || 0) >= 0 ? 'bridge-good' : 'bridge-bad'}>{money((trade.profit || 0) + (trade.swap || 0) + (trade.commission || 0), snapshot?.account_currency)}</b></span>
              <span>Closed <b>{tradeTime(trade.time)}</b></span>
            </div>
          </article>)}</div>}
      </details>
      <p className="bridge-last-seen">Last terminal update: {dateLabel(heartbeatTime)} · App refresh every 5 seconds</p>
      <button type="button" className="bridge-secondary" onClick={() => { void refreshStatus().then(() => refreshSettings()) }} disabled={busy}>{busy ? 'Refreshing…' : 'Refresh Exness status'}</button>
      <button type="button" className="bridge-secondary danger" onClick={disconnect}>Disconnect this screen</button>
      <p className="score-note">Disconnecting removes this screen's token only. It does not close broker positions or revoke the terminal.</p>
    </>}
    {message && <p className="signal-action-message" role="status">{message}</p>}
    {error && <p className="bridge-error" role="alert">{error}</p>}
    <div className="bridge-safety-note"><b>Execution safety</b><span>Broker fills are confirmed by Exness MT5 · no passwords stored · execution defaults OFF</span></div>
  </section>
}

function cleanSymbolLabel(symbol: string, side: string) {
  return (symbol ? symbol.toUpperCase() : 'SETUP') + ' ' + side
}
