import { useEffect, useState } from 'react'
import { readDataCache, writeDataCache } from './dataCache'
import { mergeVerifiedNigeriaEconomyFallback } from './nigeriaEconomyFallback.js'

import { API_BASE_URL as API } from './api'

type MacroPoint = { year:number; value:number; period?:string; label?:string; observation_date?:string; source?:string; published_at?:string }

const validMacroValue = (point:any) =>
  point && typeof point.value === 'number' && Number.isFinite(point.value)

const macroPeriod = (point:any) =>
  String(point?.period || point?.observation_date || point?.date || point?.label || point?.year || '')

const mergeMacroPoints = (saved:any[] = [], incoming:any[] = []) => {
  const byPeriod = new Map<string, any>()
  for (const point of saved) {
    if (validMacroValue(point)) byPeriod.set(macroPeriod(point), point)
  }
  for (const point of incoming) {
    if (validMacroValue(point)) byPeriod.set(macroPeriod(point), point)
  }
  return [...byPeriod.entries()]
    .filter(([period]) => Boolean(period))
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([, point]) => point)
}

const validOfficialFx = (value:any) =>
  value && typeof value.ngn_per_usd === 'number' &&
  Number.isFinite(value.ngn_per_usd) && value.ngn_per_usd > 0 &&
  typeof value.date === 'string' && Number.isFinite(Date.parse(value.date))

const chooseLatestFx = (incoming:any, saved:any) => {
  const next = validOfficialFx(incoming) ? incoming : null
  const previous = validOfficialFx(saved) ? saved : null
  if (!next) return previous
  if (!previous) return next
  return Date.parse(next.date) >= Date.parse(previous.date) ? next : previous
}

function mergeNigeriaEconomySnapshot(incoming:any, saved:any) {
  const seriesKeys = ['exchange_rate','gdp_growth','inflation','food_inflation','core_inflation']
  const previousIndicators = saved?.indicators || {}
  const incomingIndicators = incoming?.indicators || {}
  const indicators:any = {}

  for (const key of seriesKeys) {
    const previous = previousIndicators[key] || {}
    const next = incomingIndicators[key] || {}
    indicators[key] = {
      ...previous,
      ...next,
      series: mergeMacroPoints(previous.series || [], next.series || []),
    }
  }

  const previousFx = saved?.official_fx || saved?.reference_fx || null
  let officialFx = chooseLatestFx(incoming?.official_fx || incoming?.reference_fx, previousFx)
  if (!officialFx) {
    const lastRate = indicators.exchange_rate?.series?.[indicators.exchange_rate.series.length - 1]
    if (validMacroValue(lastRate) && lastRate.observation_date) {
      officialFx = {
        ngn_per_usd: lastRate.value,
        date: lastRate.observation_date,
        updated_at: lastRate.observation_date,
        provider: lastRate.source || 'Central Bank of Nigeria',
        source: lastRate.source_url || 'CBN NFEM historical observation',
        source_url: lastRate.source_url || undefined,
        kind: 'last verified official NFEM observation',
      }
    }
  }

  const latest:any = {}
  const latestKeys: Array<[string, string]> = [
    ['gdp_growth', 'real_gdp_growth'],
    ['inflation', 'inflation'],
    ['food_inflation', 'food_inflation'],
    ['core_inflation', 'core_inflation'],
  ]
  for (const [seriesKey, latestKey] of latestKeys) {
    const series = indicators[seriesKey]?.series || []
    const previousLatest = saved?.latest?.[latestKey]
    const incomingLatest = incoming?.latest?.[latestKey]
    const candidates = [previousLatest, incomingLatest, series[series.length - 1]]
      .filter(validMacroValue)
      .sort((a, b) => macroPeriod(a).localeCompare(macroPeriod(b)))
    latest[latestKey] = candidates[candidates.length - 1] || null
  }
  latest.official_fx = officialFx

  const incomingHasFx = validOfficialFx(incoming?.official_fx || incoming?.reference_fx)
  const hasSavedSnapshot = Boolean(
    officialFx ||
    seriesKeys.some(key => indicators[key]?.series?.length),
  )
  return {
    ...(saved || {}),
    ...(incoming || {}),
    status: incoming?.status || (hasSavedSnapshot ? 'STALE' : 'OFFLINE'),
    official_fx: officialFx,
    reference_fx: officialFx,
    indicators,
    latest,
    cache_fallback: Boolean(officialFx && !incomingHasFx),
  }
}

function MacroLine({
  title,unit,points,latestValue,latestDate,latestSource,maxPoints=24,
}:{
  title:string;unit:string;points:MacroPoint[];latestValue?:number|null;latestDate?:string|null;latestSource?:string;maxPoints?:number
}) {
  const values=points.slice(-maxPoints)
  const finite=values.map(p=>p.value).filter(Number.isFinite)
  const min=finite.length?Math.min(...finite):0
  const max=finite.length?Math.max(...finite):1
  const pad=Math.max((max-min)*0.14,Math.abs(max)*0.025,0.01)
  const low=min-pad
  const high=max+pad
  const span=high-low||1
  const left=43,right=352,top=18,bottom=132
  const x=(i:number)=>values.length<2?(left+right)/2:left+i*(right-left)/(values.length-1)
  const y=(value:number)=>bottom-(value-low)/span*(bottom-top)
  const coords=values.map((point,i)=>`${x(i)},${y(point.value)}`).join(' ')
  const ticks=[0,1,2,3].map(i=>low+(high-low)*i/3)
  const fmt=(value:number)=>value.toLocaleString('en-NG',{maximumFractionDigits:2})
  const firstLabel=values[0]?.label || String(values[0]?.year ?? '—')
  const lastPoint=values[values.length-1]
  const lastLabel=lastPoint?.label || String(lastPoint?.year ?? '—')
  const latest=latestValue !== undefined
    ? (typeof latestValue==='number'&&Number.isFinite(latestValue)?latestValue:null)
    : lastPoint?.value
  const dateLabel=latestDate || lastPoint?.observation_date || lastPoint?.label || 'Date unavailable'
  return <article className="ng-macro-chart">
    <div className="ng-macro-chart-head">
      <b>{title}</b><small>{unit}</small>
      {typeof latest==='number'
        ? <div className="ng-macro-latest"><strong>{unit.includes('%')?fmt(latest)+'%': '₦'+fmt(latest)}</strong><span>{latestSource ? latestSource+' · ' : ''}{dateLabel}</span></div>
        : latestValue !== undefined ? <div className="ng-macro-latest unavailable"><strong>Latest {title.toLowerCase()} unavailable</strong><span>Waiting for a verified official publication</span></div> : null}
    </div>
    {values.length>0?<>
      <svg viewBox="0 0 360 158" role="img" aria-label={title+' with dated values and vertical scale'} preserveAspectRatio="none">
        {ticks.map((tick,i)=><g key={i}>
          <line x1={left} x2={right} y1={y(tick)} y2={y(tick)} stroke="#34484b" strokeWidth="0.7" strokeDasharray="2 3"/>
          <text x="36" y={y(tick)+3} textAnchor="end" fontSize="8" fill="#8fa9a0">{fmt(tick)}</text>
        </g>)}
        <line x1={left} x2={left} y1={top} y2={bottom} stroke="#78918a" strokeWidth="0.7"/>
        <line x1={left} x2={right} y1={bottom} y2={bottom} stroke="#78918a" strokeWidth="0.7"/>
        <polyline points={coords} fill="none" stroke="#20c997" strokeWidth="2.3" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke"/>
        {values.map((point,i)=><circle key={point.period || point.observation_date || point.year} cx={x(i)} cy={y(point.value)} r={values.length>20?1.5:2.2} fill="#20c997" vectorEffect="non-scaling-stroke"/>)}
        {[0,Math.floor((values.length-1)/2),values.length-1].filter((v,i,a)=>a.indexOf(v)===i).map(index=><text key={index} x={x(index)} y="150" textAnchor={index===0?'start':index===values.length-1?'end':'middle'} fontSize="8" fill="#8fa9a0">{values[index]?.label || values[index]?.year}</text>)}
      </svg>
      <div className="ng-macro-chart-foot"><span>{firstLabel}</span><span>{values.length} {values.length===1?'observation':'observations'}</span><span>{lastLabel}</span></div>
      {values.length===1?<p className="muted">One verified observation is available. Historical points will appear as the official source supplies them.</p>:null}
    </>:<p className="muted">No verified historical observations are currently available from this official source.</p>}
  </article>
}

type StockPortfolioProps = {
  onSummaryChange?: (summary: { rate: number | null; date: string | null; cacheFallback: boolean }) => void
  showFxCard?: boolean
}

export default function StockPortfolio({ onSummaryChange, showFxCard = true }: StockPortfolioProps) {
  const [nigeriaData,setNigeriaData] = useState<any>(() => {
    const cached = readDataCache<any>('tradesight-nigeria-economy-snapshot-v2',null)
    const saved = cached ? { ...cached, status:'STALE', cache_fallback:true } : null
    return mergeVerifiedNigeriaEconomyFallback(saved)
  })
  const [macroStatus,setMacroStatus] = useState(() => readDataCache<any>('tradesight-nigeria-economy-snapshot-v2',null)
    ? 'Showing saved official indicators while fresh data loads…'
    : 'Showing dated verified CBN/NBS observations while fresh data loads…')
  const [macroRefreshKey,setMacroRefreshKey] = useState(0)
  const [macroRefreshing,setMacroRefreshing] = useState(false)

  useEffect(() => {
    let active = true
    let inFlight = false
    let retryTimer: number | undefined
    let retryDelayMs = 30_000
    let lastSuccessAt = 0

    const schedule = (delayMs:number) => {
      if (!active) return
      if (retryTimer !== undefined) window.clearTimeout(retryTimer)
      retryTimer = window.setTimeout(() => { void fetchMacro() }, delayMs)
    }

    const fetchMacro = async () => {
      if (!active || inFlight) return
      inFlight = true
      setMacroRefreshing(true)
      try {
        const response = await fetch(API+'/api/v1/nigeria/economy',{cache:'no-store'})
        const json = await response.json()
        if (!response.ok) throw new Error(json.detail || `Official economy endpoint returned HTTP ${response.status}`)

        const saved = readDataCache<any>('tradesight-nigeria-economy-snapshot-v2',null)
        const merged = mergeNigeriaEconomySnapshot(json,saved)
        const hasApiVerifiedObservation = Boolean(
          validOfficialFx(json?.official_fx || json?.reference_fx) ||
          Object.values(json?.indicators || {}).some((item:any) =>
            Array.isArray(item?.series) && item.series.some(validMacroValue)
          )
        )
        // A transport response with no observations is not a successful refresh.
        // The dated in-app fallback remains visible while the retry is scheduled.
        if (!hasApiVerifiedObservation) {
          throw new Error('The official endpoint returned no verified NFEM, GDP or CPI observations.')
        }

        if (active) {
          const displaySnapshot = mergeVerifiedNigeriaEconomyFallback(merged)
          setNigeriaData(displaySnapshot)
          writeDataCache('tradesight-nigeria-economy-snapshot-v2',displaySnapshot)
          const hasCurrentFx = validOfficialFx(json?.official_fx || json?.reference_fx)
            && mergeVerifiedNigeriaEconomyFallback({ official_fx: json?.official_fx || json?.reference_fx }).cache_fallback === false
          setMacroStatus(hasCurrentFx
            ? (json.status === 'OFFLINE' || json.status === 'PARTIAL'
              ? 'Current CBN NFEM and verified NBS/CBN indicators loaded with partial feed coverage.'
              : 'Current CBN NFEM and official NBS/CBN indicators loaded.')
            : 'Verified NBS GDP and CBN CPI are loaded. NFEM is shown only as a dated historical reference until a fresh fixing is available.')
        }
        lastSuccessAt = Date.now()
        retryDelayMs = 30_000
        schedule(30*60*1000)
      } catch (error) {
        if (active) {
          const cached = readDataCache<any>('tradesight-nigeria-economy-snapshot-v2',null)
          setMacroStatus(cached
            ? 'Official source refresh failed. Showing dated verified observations and retrying.'
            : 'Official source temporarily unavailable. Showing dated verified CBN/NBS observations and retrying.')
        }
        schedule(retryDelayMs)
        retryDelayMs = Math.min(retryDelayMs*2,5*60*1000)
      } finally {
        inFlight = false
        if (active) setMacroRefreshing(false)
      }
    }

    const refreshOnReturn = () => {
      if (document.visibilityState === 'hidden') return
      if (lastSuccessAt === 0 || Date.now()-lastSuccessAt > 5*60*1000 || retryTimer !== undefined) {
        if (retryTimer !== undefined) { window.clearTimeout(retryTimer); retryTimer = undefined }
        void fetchMacro()
      }
    }

    void fetchMacro()
    window.addEventListener('online',refreshOnReturn)
    window.addEventListener('focus',refreshOnReturn)
    document.addEventListener('visibilitychange',refreshOnReturn)
    return () => {
      active=false
      if (retryTimer !== undefined) window.clearTimeout(retryTimer)
      window.removeEventListener('online',refreshOnReturn)
      window.removeEventListener('focus',refreshOnReturn)
      document.removeEventListener('visibilitychange',refreshOnReturn)
    }
  },[macroRefreshKey])

  const fx=nigeriaData?.official_fx || nigeriaData?.reference_fx
  const indicators=nigeriaData?.indicators || {}

  useEffect(() => {
    onSummaryChange?.({
      rate: typeof fx?.ngn_per_usd === 'number' && Number.isFinite(fx.ngn_per_usd) ? fx.ngn_per_usd : null,
      date: typeof fx?.date === 'string' ? fx.date : null,
      cacheFallback: Boolean(nigeriaData?.cache_fallback),
    })
  }, [onSummaryChange, fx?.ngn_per_usd, fx?.date, nigeriaData?.cache_fallback])

  return <section className="panel stock-portfolio-panel nigeria-economy-dashboard">
    <div className="panel-head">
      <div><p className="eyebrow">NIGERIA · NAIRA & ECONOMY</p><h2>Nigerian Naira & Economy</h2><p className="muted">Official naira-market data, inflation and economic growth from the CBN and NBS.</p></div>
      <button type="button" className="refresh" onClick={() => setMacroRefreshKey(value => value+1)} disabled={macroRefreshing}>{macroRefreshing ? 'Refreshing…' : '↻ Refresh data'}</button>
    </div>
    {showFxCard && <div className="ng-fx-card">
      <div>
        <small>OFFICIAL CBN / NFEM · USD/NGN</small>
        <strong>{typeof fx?.ngn_per_usd === 'number' ? '₦'+Number(fx.ngn_per_usd).toLocaleString('en-NG',{minimumFractionDigits:2,maximumFractionDigits:4}) : '—'}</strong>
        <span>{fx?.date ? `${nigeriaData?.cache_fallback ? 'Last verified historical CBN NFEM observation' : 'CBN NFEM publication'} · ${fx.date} · Volume-weighted average` : 'Latest CBN NFEM rate unavailable — waiting for a valid CBN publication'}</span>
      </div>
      <b>🇳🇬 NIGERIAN NAIRA<br/><small>NGN</small></b>
    </div>}
    <div className="ng-macro-grid">
      <MacroLine title="Official CBN NFEM USD/NGN history" unit="NGN per US$" points={indicators.exchange_rate?.series || []} latestValue={fx?.ngn_per_usd ?? null} latestDate={fx?.date || null} latestSource="CBN NFEM" maxPoints={24}/>
      <MacroLine title="Real GDP growth" unit="% year-on-year" points={indicators.gdp_growth?.series || []} latestValue={nigeriaData?.latest?.real_gdp_growth?.value ?? indicators.gdp_growth?.series?.[indicators.gdp_growth.series.length - 1]?.value ?? null} latestDate={nigeriaData?.latest?.real_gdp_growth?.label || indicators.gdp_growth?.series?.[indicators.gdp_growth.series.length - 1]?.label || null} latestSource={nigeriaData?.latest?.real_gdp_growth?.source || "NBS quarterly release"} maxPoints={8}/>
      <MacroLine title="Headline inflation" unit="% year-on-year" points={indicators.inflation?.series || []} latestValue={nigeriaData?.latest?.inflation?.value ?? indicators.inflation?.series?.[indicators.inflation.series.length - 1]?.value ?? null} latestDate={nigeriaData?.latest?.inflation?.label || indicators.inflation?.series?.[indicators.inflation.series.length - 1]?.label || null} latestSource={nigeriaData?.latest?.inflation?.source || "CBN / NBS official CPI"} maxPoints={18}/>
      <MacroLine title="Food inflation" unit="% year-on-year" points={indicators.food_inflation?.series || []} latestValue={nigeriaData?.latest?.food_inflation?.value ?? indicators.food_inflation?.series?.[indicators.food_inflation.series.length - 1]?.value ?? null} latestDate={nigeriaData?.latest?.food_inflation?.label || indicators.food_inflation?.series?.[indicators.food_inflation.series.length - 1]?.label || null} latestSource={nigeriaData?.latest?.food_inflation?.source || "CBN / NBS official CPI"} maxPoints={18}/>
      <MacroLine title="Core inflation" unit="% year-on-year" points={indicators.core_inflation?.series || []} latestValue={nigeriaData?.latest?.core_inflation?.value ?? indicators.core_inflation?.series?.[indicators.core_inflation.series.length - 1]?.value ?? null} latestDate={nigeriaData?.latest?.core_inflation?.label || indicators.core_inflation?.series?.[indicators.core_inflation.series.length - 1]?.label || null} latestSource={nigeriaData?.latest?.core_inflation?.source || "CBN / NBS official CPI"} maxPoints={18}/>
    </div>
    <p className="score-note">{macroStatus}</p>
    <p className="score-note">Refresh schedule: CBN NFEM is checked every 30 minutes; CBN CPI is checked every 6 hours; GDP follows NBS quarterly releases. Each chart shows its actual reporting period, not the page refresh date. Official FX is not the parallel-market rate.</p>
    <p className="score-note">Sources: CBN NFEM official volume-weighted average; NBS quarterly GDP reports; CBN/NBS monthly CPI publications. Last successful source checks and cached-data status are included in the API response.</p>
  </section>
}
