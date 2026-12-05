import { useCallback, useEffect, useState } from 'react'
import { readDataCache, writeDataCache } from './dataCache'
import { calculateCachedGoldCycleIndex } from './goldCycleLocal'

const API = 'https://goldsight-ai-api.onrender.com'
const CACHE_KEY = 'tradesight-gold-cycle-index-xauusd-v1'

type GciPoint = { time:number; score:number; regime:string; band:string }
type ValidationStats = {
  samples:number
  direction:string
  directional_hit_rate_pct:number|null
  mean_directional_return_pct:number|null
  median_directional_return_pct:number|null
  median_max_favourable_excursion_pct:number|null
  median_max_adverse_excursion_pct:number|null
}
type GciValidation = {
  status:string
  forward_weeks:number
  evaluations?:number
  history_weeks?:number
  confidence?:string
  period?:{first_evaluated_at:number;last_evaluated_at:number;holdout_start_at:number|null;holdout_samples:number;holdout_method:string}
  baseline?:{samples:number;positive_forward_return_rate_pct:number;negative_forward_return_rate_pct:number;mean_forward_return_pct:number;median_forward_return_pct:number}
  bottoming?:ValidationStats
  topping?:ValidationStats
  holdout?:{bottoming:ValidationStats;topping:ValidationStats}
  neutral_samples?:number
  reason?:string
  caveats?:string[]
}
type ShadowCohort = {
  candidate_count:number
  resolved_count:number
  open_count:number
  ambiguous_count:number
  data_gap_count:number
  tp1_before_stop_pct:number|null
  sl_before_tp1_pct:number|null
  tp4_completed_pct:number|null
  mean_highest_tp_reached:number|null
}
type ShadowData = {
  status:string
  reason?:string
  records?:number
  matched_gci_records?:number
  live_quote_matched_records?:number
  gis_all?:ShadowCohort
  live_quote_matched_baseline?:ShadowCohort
  live_quote_regime_aligned?:ShadowCohort
  live_quote_cycle_aligned?:ShadowCohort
  caveats?:string[]
}
type GciData = {
  status:string
  score:number|null
  scale_min?:number
  scale_max?:number
  band?:string
  band_range?:string
  regime?:string
  interpretation?:string
  symbol?:string
  timeframe?:string
  provider?:string|null
  as_of?:number
  source_as_of?:string|null
  source_diagnostics?:{
    requested_interval?:string
    requested_lookback_days?:number
    max_history_pages?:number
    history_pages_fetched?:number
    history_truncated?:boolean
    hourly_rows_fetched?:number
    valid_hourly_candles?:number
    completed_weekly_candles?:number
    first_completed_week?:number
    last_completed_week?:number
    weeks_covered?:number
    gaps_over_10_days?:number
    max_weekly_gap_days?:number|null
  }
  history_weeks?:number
  history?:GciPoint[]
  cycle?: {
    estimated_length_weeks:number
    reference_length_weeks:number
    weeks_since_last_confirmed_low:number|null
    phase_position:number|null
    status:string
    confirmed_trough_count:number
    confidence:string
    estimator_confidence:string
  }
  components?: {
    range_position:number
    momentum_z:number
    momentum_position:number
    cycle_phase_score:number
    weights:Record<string,number>
  }
  method?: {
    name:string
    version:string
    description:string
    cycle_window:string
    formula:string
    cycle_detection:string
    regime:string
    thresholds?:string
    validation?:string
  }
  research_only?:boolean
  trade_signal?:boolean
  reason?:string
  validation?:GciValidation
}

const bands = [
  { label:'MAXIMUM BOTTOMING', range:'0–50', width:50, color:'#2bbf83' },
  { label:'MINIMUM BOTTOMING', range:'51–99', width:49, color:'#79c6a7' },
  { label:'NEUTRAL', range:'100–349', width:250, color:'#71849a' },
  { label:'MINIMUM TOPPING', range:'350–400', width:51, color:'#d69a4a' },
  { label:'MAXIMUM TOPPING', range:'401–450', width:50, color:'#d96c79' },
]

function dateLabel(epoch?:number) {
  if (!epoch || !Number.isFinite(epoch)) return '—'
  return new Intl.DateTimeFormat(undefined,{dateStyle:'medium'}).format(new Date(epoch*1000))
}

function readCachedGciFallback(): GciData | null {
  const saved = readDataCache<GciData|null>(CACHE_KEY,null)
  const weeklySnapshot = readDataCache<{candles?:unknown[];provider?:string|null}|null>('XAUUSD:1w:forecastSnapshot',null)
  const weeklyChart = readDataCache<{candles?:unknown[];provider?:string|null}|null>('tradesight-chart:XAUUSD:1w',null)
  const candleMap = new Map<number, unknown>()
  for (const candle of [...(weeklySnapshot?.candles || []), ...(weeklyChart?.candles || [])]) {
    if (candle && typeof candle === 'object' && typeof (candle as any).time === 'number') {
      candleMap.set((candle as any).time,candle)
    }
  }
  const local = calculateCachedGoldCycleIndex(
    Array.from(candleMap.values()),
    weeklySnapshot?.provider || weeklyChart?.provider || null,
  ) as GciData | null

  const savedReading = saved && saved.score != null && Number.isFinite(saved.score)
    ? { ...saved, status:'STALE' }
    : null
  const localReading = local?.status === 'READY' && local.score != null && Number.isFinite(local.score)
    ? { ...local, status:'STALE' }
    : local
  if (savedReading && localReading?.score != null &&
      Number.isFinite(localReading.score) &&
      Number(localReading.as_of || 0) > Number(savedReading.as_of || 0)) return localReading
  if (savedReading) return savedReading
  return localReading
}

export default function GoldCycleIndex() {
  const [data,setData] = useState<GciData|null>(() => readCachedGciFallback())
  const [loading,setLoading] = useState(false)
  const [message,setMessage] = useState(() =>
    readCachedGciFallback()?.score != null
      ? 'Showing the reading calculated from saved completed weekly candles.'
      : 'Loading completed weekly gold candles…'
  )
  const [shadow,setShadow] = useState<ShadowData|null>(null)
  const [shadowMessage,setShadowMessage] = useState('Loading GIS/GCI shadow study…')

  const refreshShadow = useCallback(async () => {
    try {
      const response = await fetch(API+'/api/v1/research/gis-gci/xauusd',{cache:'no-store'})
      const json = await response.json()
      if (!response.ok) throw new Error(json.detail || `Shadow report returned HTTP ${response.status}`)
      setShadow(json)
      setShadowMessage(json.reason || '')
    } catch (error) {
      setShadowMessage(error instanceof Error ? error.message : 'Shadow study is not available.')
    }
  },[])

  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      const response = await fetch(API+'/api/v1/gci/xauusd',{cache:'no-store'})
      const json = await response.json()
      if (!response.ok) throw new Error(json.detail || `GCI endpoint returned HTTP ${response.status}`)
      if (json.status === 'READY' && Number.isFinite(json.score)) {
        setData(json)
        writeDataCache(CACHE_KEY,json)
        setMessage('Calculated from completed XAUUSD weekly candles.')
      } else if (json.status === 'INSUFFICIENT_HISTORY') {
        const cached = readCachedGciFallback()
        if (cached?.score != null) {
          setData(cached)
          setMessage('Showing the last reading from saved completed weekly candles.')
        } else {
          setData(json)
          setMessage(json.reason || 'More completed weekly history is required.')
        }
      } else {
        throw new Error(json.detail || 'GCI is not available from the weekly source.')
      }
    } catch {
      const cached = readCachedGciFallback()
      if (cached) {
        setData(cached)
        setMessage(cached.score != null
          ? 'Using saved completed weekly candles. The shared feed will replace this reading when it refreshes.'
          : cached.reason || 'Waiting for at least 52 completed weekly candles.')
      } else {
        setMessage('Waiting for the shared weekly candle history.')
      }
    } finally {
      setLoading(false)
    }
  },[])

  useEffect(() => {
    let active = true
    let timer: number | undefined
    const run = async () => {
      if (!active) return
      await refresh()
      if (!active) return
      const cached = readCachedGciFallback()
      timer = window.setTimeout(run,cached?.score != null ? 30*60*1000 : 60*1000)
    }
    const onFocus = () => {
      if (document.visibilityState === 'visible') {
        if (timer !== undefined) window.clearTimeout(timer)
        void run()
      }
    }
    void run()
    window.addEventListener('focus',onFocus)
    document.addEventListener('visibilitychange',onFocus)
    return () => {
      active = false
      if (timer !== undefined) window.clearTimeout(timer)
      window.removeEventListener('focus',onFocus)
      document.removeEventListener('visibilitychange',onFocus)
    }
  },[refresh])

  useEffect(() => {
    let active = true
    let timer: number | undefined
    const run = async () => {
      if (!active) return
      await refreshShadow()
      if (active) timer = window.setTimeout(run,5*60*1000)
    }
    const onFocus = () => {
      if (document.visibilityState === 'visible') {
        if (timer !== undefined) window.clearTimeout(timer)
        void run()
      }
    }
    void run()
    window.addEventListener('focus',onFocus)
    document.addEventListener('visibilitychange',onFocus)
    return () => {
      active = false
      if (timer !== undefined) window.clearTimeout(timer)
      window.removeEventListener('focus',onFocus)
      document.removeEventListener('visibilitychange',onFocus)
    }
  },[refreshShadow])

  const ready = data?.score != null && Number.isFinite(data.score)
  const score = ready ? Math.min(450,Math.max(0,Number(data?.score))) : null
  const marker = score == null ? 0 : (score/450)*100

  return <section className="panel history-panel gci-panel">
    <div className="panel-head">
      <div>
        <p className="eyebrow">XAUUSD · MEDIUM-TERM CYCLE</p>
        <h2>Gold Cycle Index</h2>
        <p className="muted">Weekly cycle positioning and momentum</p>
      </div>
      <button type="button" className="refresh" onClick={() => void refresh()} disabled={loading}>
        {loading ? 'Updating…' : '↻ Refresh'}
      </button>
    </div>

    <div className="gci-status-row">
      <span className={`gci-status ${data?.status === 'READY' ? 'is-current' : 'is-stale'}`}>
        {data?.status === 'READY' ? 'CALCULATED' : data?.status === 'STALE' ? 'LAST READING' : 'WAITING FOR HISTORY'}
      </span>
      <span className="muted">Research only · Does not generate trades</span>
    </div>

    {ready ? <>
      <div className="gci-score-row">
        <div>
          <div className="gci-score">{score?.toFixed(1)}<small> / 450</small></div>
          <div className="gci-band">{data?.band} <span>({data?.band_range})</span></div>
          <small className="gci-provisional">Provisional bands · calibration pending</small>
        </div>
        <div className="gci-regime">
          <small>WEEKLY REGIME</small>
          <b className={data?.regime === 'BULL' ? 'green' : data?.regime === 'BEAR' ? 'red' : ''}>{data?.regime || 'UNKNOWN'}</b>
        </div>
      </div>

      <div className="gci-scale" aria-label="Gold cycle index scale from 0 to 450">
        {bands.map(band => <div key={band.label} title={`${band.label} ${band.range}`} style={{width:`${band.width/450*100}%`,background:band.color}} />)}
        <span className="gci-marker" style={{left:`${marker}%`}} />
      </div>
      <div className="gci-scale-labels"><span>0 · BOTTOM</span><span>225 · MID-CYCLE</span><span>450 · TOP</span></div>

      <p className="gci-interpretation">{data?.interpretation}</p>

      <div className="gci-facts">
        <div><small>ESTIMATED CYCLE</small><b>{data?.cycle?.estimated_length_weeks ?? '—'} weeks</b></div>
        <div><small>WEEKS SINCE LOW</small><b>{data?.cycle?.weeks_since_last_confirmed_low ?? '—'}</b></div>
        <div><small>CYCLE CONFIDENCE</small><b>{data?.cycle?.confidence ?? '—'}</b></div>
        <div><small>WEEKLY HISTORY</small><b>{data?.history_weeks ?? '—'} bars</b></div>
      </div>

      {data?.source_diagnostics && <div className="gci-validation-meta">
        Provider coverage: {data.source_diagnostics.completed_weekly_candles ?? data.history_weeks ?? '—'} weekly bars across {data.source_diagnostics.weeks_covered ?? '—'} calendar weeks · {data.source_diagnostics.valid_hourly_candles ?? '—'} valid hourly bars · {data.source_diagnostics.history_pages_fetched ?? '—'}/{data.source_diagnostics.max_history_pages ?? '—'} history pages
        {data.source_diagnostics.history_truncated ? ' · Provider page cap reached; older history may be missing.' : ''}
        {(data.source_diagnostics.gaps_over_10_days ?? 0) > 0 ? ' · ' + data.source_diagnostics.gaps_over_10_days + ' weekly gaps exceed 10 days.' : ''}
      </div>}

      {data?.history && data.history.length > 1 && <div className="gci-history">
        <div className="gci-subhead"><b>Historical cycle readings</b><small>Weekly · no look-ahead</small></div>
        <div className="gci-history-bars">
          {data.history.slice(-26).map((point,index) => <div key={point.time} title={`${dateLabel(point.time)} · ${point.score.toFixed(1)} · ${point.band}`} style={{height:`${Math.max(4,point.score/450*100)}%`,opacity:index===data.history!.slice(-26).length-1?1:.72}} />)}
        </div>
      </div>}

      {data?.validation?.status === 'READY' && <section className="gci-validation">
        <div className="gci-subhead">
          <b>Historical forward validation</b>
          <small>{data.validation.forward_weeks} weekly bars · chronological holdout</small>
        </div>
        <p className="gci-validation-note">This measures what price did after each historical GCI reading. It is not a trade win rate or an execution backtest.</p>
        <div className="gci-validation-grid">
          <div><small>ALL-WEEK BASELINE</small><b>{data.validation.baseline?.positive_forward_return_rate_pct?.toFixed(1) ?? '—'}% up</b><span>{data.validation.baseline?.samples ?? 0} observations</span></div>
          <div><small>BOTTOMING READINGS</small><b>{data.validation.bottoming?.directional_hit_rate_pct?.toFixed(1) ?? '—'}%</b><span>{data.validation.bottoming?.samples ?? 0} observations · positive forward return</span></div>
          <div><small>TOPPING READINGS</small><b>{data.validation.topping?.directional_hit_rate_pct?.toFixed(1) ?? '—'}%</b><span>{data.validation.topping?.samples ?? 0} observations · negative forward return</span></div>
          <div><small>HOLDOUT COVERAGE</small><b>{data.validation.period?.holdout_samples ?? 0} points</b><span>Last 30% of the timeline</span></div>
        </div>
        <div className="gci-validation-subgrid">
          <div><b>Bottoming · holdout</b><span>{data.validation.holdout?.bottoming.samples ?? 0} cases · {data.validation.holdout?.bottoming.directional_hit_rate_pct?.toFixed(1) ?? '—'}% positive</span></div>
          <div><b>Topping · holdout</b><span>{data.validation.holdout?.topping.samples ?? 0} cases · {data.validation.holdout?.topping.directional_hit_rate_pct?.toFixed(1) ?? '—'}% negative</span></div>
        </div>
        <div className="gci-validation-meta">Validation confidence: {data.validation.confidence || 'LOW'} · Evaluations: {data.validation.evaluations || 0} · Baseline return: {data.validation.baseline?.mean_forward_return_pct?.toFixed(2) ?? '—'}%</div>
        <details className="gci-validation-caveats">
          <summary>Validation limitations</summary>
          {(data.validation.caveats || []).map((caveat,index) => <p key={index}>{caveat}</p>)}
        </details>
      </section>}
      {data?.validation?.status === 'INSUFFICIENT_HISTORY' && <div className="gci-empty gci-validation-empty">
        <b>Historical validation needs more weekly candles</b>
        <p>{data.validation.reason || 'The feed does not yet contain enough completed weekly bars for the selected forward horizon.'}</p>
      </div>}
      <details className="gci-method">
        <summary>Calculation and interpretation</summary>
        <p>{data?.method?.description}</p>
        <p><b>Formula:</b> {data?.method?.formula}</p>
        <p><b>Cycle detection:</b> {data?.method?.cycle_detection}</p>
        <p><b>Trend regime:</b> {data?.method?.regime}</p>
        <p><b>Threshold status:</b> {data?.method?.thresholds}</p>
        <p><b>Validation:</b> {data?.method?.validation}</p>
        <p><b>Source:</b> {data?.provider || 'Official connected XAUUSD weekly feed'} · Last completed week: {dateLabel(data?.as_of)}</p>
      </details>
    </> : <div className="gci-empty">
      <b>{data?.status === 'INSUFFICIENT_HISTORY' ? 'More weekly history required' : 'GCI not available yet'}</b>
      <p>{data?.reason || message}</p>
      <small>TradeSight will not invent cycle readings or use incomplete weekly candles.</small>
    </div>}

    <section className="gci-validation gci-shadow-study">
      <div className="gci-subhead">
        <b>GIS vs GCI · Forward shadow study</b>
        <small>{shadow?.status === 'READY' ? 'Collecting comparison data' : shadow?.status || 'Loading'}</small>
      </div>
      <p className="gci-validation-note">
        This records future, confirmed 5M GIS research candidates with the GCI reading available at that time. It does not alter live setups, alerts or demo trades.
      </p>
      {shadow?.status === 'UNAVAILABLE' ? <div className="gci-empty">
        {shadow.reason || shadowMessage || 'Persistent research storage is not available.'}
      </div> : <>
        <div className="gci-validation-grid">
          <div><small>GIS BASELINE · LIVE QUOTE</small><b>{shadow?.live_quote_matched_baseline?.tp1_before_stop_pct?.toFixed(1) ?? '—'}%</b><span>{shadow?.live_quote_matched_baseline?.resolved_count ?? 0} resolved · TP1 reached before stop</span></div>
          <div><small>GCI REGIME-ALIGNED</small><b>{shadow?.live_quote_regime_aligned?.tp1_before_stop_pct?.toFixed(1) ?? '—'}%</b><span>{shadow?.live_quote_regime_aligned?.resolved_count ?? 0} resolved · TP1 reached before stop</span></div>
          <div><small>GCI CYCLE-ALIGNED</small><b>{shadow?.live_quote_cycle_aligned?.tp1_before_stop_pct?.toFixed(1) ?? '—'}%</b><span>{shadow?.live_quote_cycle_aligned?.resolved_count ?? 0} resolved · TP1 reached before stop</span></div>
          <div><small>OBSERVATIONS</small><b>{shadow?.gis_all?.candidate_count ?? shadow?.records ?? 0}</b><span>{shadow?.matched_gci_records ?? 0} have a valid GCI score</span></div>
        </div>
        <div className="gci-validation-meta">
          Live-quote GIS baseline: {shadow?.live_quote_matched_baseline?.candidate_count ?? 0} candidates · {shadow?.live_quote_matched_baseline?.open_count ?? 0} open · {shadow?.live_quote_matched_baseline?.ambiguous_count ?? 0} ambiguous · {shadow?.live_quote_matched_baseline?.data_gap_count ?? 0} data gaps
        </div>
        <div className="gci-validation-meta">
          TP1 is not a trade win rate. Same-candle TP/SL collisions and data gaps are excluded from resolved comparisons. The sample starts prospectively after this version is deployed.
        </div>
      </>}
      {shadowMessage && shadow?.status !== 'UNAVAILABLE' && shadow?.status !== 'READY' && <p className="gci-footnote">{shadowMessage}</p>}
    </section>

    <p className="gci-footnote">{message}</p>
  </section>
}
