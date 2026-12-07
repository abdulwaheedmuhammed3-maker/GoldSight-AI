import { useEffect, useState } from 'react'

const API = (import.meta.env.VITE_API_BASE_URL || 'https://goldsight-ai-api.onrender.com').replace(/\/$/, '')

type ExecutionSettings = {
  ready: boolean
  execution_enabled: boolean
  auto_trade_enabled: boolean
  risk_percent: number
  account_type?: string | null
  broker?: string | null
  server?: string | null
  heartbeat_age_seconds?: number | null
  terminal_execution_ready?: boolean
  server_execution_enabled?: boolean
  live_trading_enabled?: boolean
}

export default function BrokerExecutionSettings({ authToken = '' }: { authToken?: string }) {
  const [settings, setSettings] = useState<ExecutionSettings | null>(null)
  const [risk, setRisk] = useState('0.5')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  const refresh = async () => {
    if (!authToken) { setSettings(null); return }
    const response = await fetch(API + '/api/v1/mt5-bridge/execution-settings', {
      headers: { Authorization: 'Bearer ' + authToken },
      cache: 'no-store',
    })
    const json = await response.json()
    if (!response.ok) throw new Error(json.detail || 'Could not load MT5 execution settings.')
    setSettings(json as ExecutionSettings)
    setRisk(String(json.risk_percent ?? 0.5))
  }

  useEffect(() => {
    let active = true
    if (!authToken) { setSettings(null); return }
    void fetch(API + '/api/v1/mt5-bridge/execution-settings', {
      headers: { Authorization: 'Bearer ' + authToken },
      cache: 'no-store',
    }).then(async response => {
      const json = await response.json()
      if (!response.ok) throw new Error(json.detail || 'Could not load MT5 execution settings.')
      if (active) {
        setSettings(json as ExecutionSettings)
        setRisk(String(json.risk_percent ?? 0.5))
      }
    }).catch(error => {
      if (active) setMessage(error instanceof Error ? error.message : 'Could not load MT5 execution settings.')
    })
    return () => { active = false }
  }, [authToken])

  const update = async (changes: Record<string, unknown>, success: string) => {
    if (!authToken || busy) return
    setBusy(true)
    setMessage('')
    try {
      const response = await fetch(API + '/api/v1/mt5-bridge/execution-settings', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + authToken },
        body: JSON.stringify(changes),
      })
      const json = await response.json()
      if (!response.ok) throw new Error(json.detail || 'Could not update broker execution settings.')
      setSettings(json as ExecutionSettings)
      setRisk(String(json.risk_percent ?? 0.5))
      setMessage(success)
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Could not update broker execution settings.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="settings-group profile-settings-group broker-execution-settings">
      <div className="profile-compact-heading">
        <div>
          <span>MT5 broker execution</span>
          <p className="muted">Separate from demo Auto Trade. Both app and MT5 terminal must be armed.</p>
        </div>
        <span className={settings?.ready ? 'bridge-state online' : 'bridge-state waiting'}>
          {settings?.ready ? 'READY' : 'NOT READY'}
        </span>
      </div>
      {!authToken ? (
        <p className="muted">Connect your paired MT5 terminal in the Trade tab to configure broker execution.</p>
      ) : (
        <>
          <div className="profile-compact-heading">
            <div>
              <span>Broker execution</span>
              <p className="muted">
                {settings?.execution_enabled
                  ? 'ARMED — accepted orders can be sent to the connected MT5 terminal.'
                  : 'DISARMED — TradeSight will not send broker orders.'}
              </p>
            </div>
            <button type="button" className={settings?.execution_enabled ? 'refresh selected' : 'refresh'}
              disabled={busy || (!settings?.ready && !settings?.execution_enabled)}
              aria-pressed={Boolean(settings?.execution_enabled)}
              onClick={() => void update({ execution_enabled: !settings?.execution_enabled },
                settings?.execution_enabled ? 'Broker execution disarmed.' : 'Broker execution armed.')}>
              {busy ? 'Saving…' : settings?.execution_enabled ? 'Disarm' : 'Arm execution'}
            </button>
          </div>
          <div className="profile-compact-heading">
            <div>
              <span>Broker Auto Trade</span>
              <p className="muted">OFF by default. When ON, eligible validated setups may be queued without manual confirmation.</p>
            </div>
            <button type="button" className={settings?.auto_trade_enabled ? 'refresh selected' : 'refresh'}
              disabled={busy || !settings?.ready || !settings?.execution_enabled}
              aria-pressed={Boolean(settings?.auto_trade_enabled)}
              onClick={() => void update({ auto_trade_enabled: !settings?.auto_trade_enabled },
                settings?.auto_trade_enabled ? 'Broker Auto Trade disabled.' : 'Broker Auto Trade enabled.')}>
              {busy ? 'Saving…' : settings?.auto_trade_enabled ? 'Turn OFF' : 'Turn ON'}
            </button>
          </div>
          <div className="profile-compact-heading">
            <label style={{display:'grid',gap:6,flex:1}}>
              <span>Maximum risk per broker trade (%)</span>
              <input type="number" min="0.1" max="5" step="0.1" inputMode="decimal"
                value={risk} onChange={event => setRisk(event.target.value)} />
            </label>
            <button type="button" className="refresh" disabled={busy || !Number.isFinite(Number(risk)) || Number(risk) < 0.1 || Number(risk) > 5}
              onClick={() => void update({ risk_percent: Number(risk) }, 'Broker trade risk limit saved.')}>Save risk</button>
          </div>
          <p className="muted">
            {settings?.account_type ? settings.account_type + ' account' : 'Waiting for account type'} ·
            {' '}{settings?.broker || 'Broker not identified'} ·
            {' '}maximum 3 open positions · one position per symbol.
          </p>
          {settings?.account_type === 'REAL' && !settings.live_trading_enabled
            ? <p className="muted">Real-account execution remains blocked on the server.</p>
            : null}
        </>
      )}
      {message ? <p className="score-note" role="status">{message}</p> : null}
    </section>
  )
}
