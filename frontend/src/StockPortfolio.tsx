import { useEffect, useState } from 'react'
import { readDataCache, writeDataCache } from './dataCache'

const API = (import.meta.env.VITE_API_BASE_URL || 'https://goldsight-ai-api.onrender.com').replace(/\/$/, '')

type MacroPoint = { year:number; value:number; period?:string; label?:string; observation_date?:string }

function MacroLine({title,unit,points}:{title:string;unit:string;points:MacroPoint[]}) {
  const values=points.slice(-12)
  const min=Math.min(...values.map(p=>p.value))
  const max=Math.max(...values.map(p=>p.value))
  const span=max-min||1
  const coords=values.map((p,i)=>`${values.length<2?50:8+i*84/(values.length-1)},${88-(p.value-min)/span*70}`).join(' ')
  const firstLabel=values[0]?.label || String(values[0]?.year ?? '—')
  const lastLabel=values[values.length-1]?.label || String(values[values.length-1]?.year ?? '—')
  return <article className="ng-macro-chart">
    <div className="ng-macro-chart-head"><b>{title}</b><small>{unit}</small></div>
    {values.length>1?<>
      <svg viewBox="0 0 100 100" role="img" aria-label={title+' historical trend'} preserveAspectRatio="none">
        <polyline points={coords} fill="none" stroke="#20c997" strokeWidth="2.5" vectorEffect="non-scaling-stroke"/>
        {values.map((p,i)=><circle key={p.period || p.year} cx={values.length<2?50:8+i*84/(values.length-1)} cy={88-(p.value-min)/span*70} r="1.8" fill="#20c997" vectorEffect="non-scaling-stroke"/>)}
      </svg>
      <div className="ng-macro-chart-foot"><span>{firstLabel}</span><b>{values[values.length-1].value.toLocaleString('en-NG',{maximumFractionDigits:2})}{unit.includes('%')?'%':''}</b><span>{lastLabel}</span></div>
    </>:<p className="muted">CBN historical series unavailable.</p>}
  </article>
}

export default function StockPortfolio() {
  const [nigeriaData,setNigeriaData] = useState<any>(() => {
    const cached = readDataCache<any>('tradesight-nigeria-economy-snapshot-v1',null)
    return cached ? { ...cached, status:'STALE' } : null
  })
  const [macroStatus,setMacroStatus] = useState(() => readDataCache<any>('tradesight-nigeria-economy-snapshot-v1',null) ? 'Showing saved CBN indicators while fresh data loads…' : 'Loading official CBN data…')

  useEffect(() => {
    let active = true
    const fetchMacro = async () => {
      try {
        const response = await fetch(API+'/api/v1/nigeria/economy',{cache:'no-store'})
        const json = await response.json()
        if (!response.ok) throw new Error(json.detail || 'CBN Nigeria economy data unavailable')
        if (active) {
          setNigeriaData(json)
          writeDataCache('tradesight-nigeria-economy-snapshot-v1',json)
          setMacroStatus(json.status === 'OFFLINE' ? 'CBN data is temporarily unavailable; saved CBN observations retained.' : 'CBN data loaded')
        }
      } catch (error) {
        if (active) setMacroStatus(error instanceof Error ? error.message : 'CBN Nigeria economy data unavailable; saved observations retained.')
      }
    }
    void fetchMacro()
    const id = window.setInterval(fetchMacro,15*60*1000)
    return () => { active=false; window.clearInterval(id) }
  }, [])

  const fx=nigeriaData?.official_fx || nigeriaData?.reference_fx
  const indicators=nigeriaData?.indicators || {}

  return <section className="panel stock-portfolio-panel nigeria-economy-dashboard">
    <div className="panel-head">
      <div><p className="eyebrow">NIGERIA · NAIRA & ECONOMY</p><h2>Nigerian Naira & Economy</h2><p className="muted">Official naira-market data, inflation and economic growth from the Central Bank of Nigeria.</p></div>
    </div>
    <div className="ng-fx-card">
      <div>
        <small>OFFICIAL CBN / NFEM · USD/NGN</small>
        <strong>{typeof fx?.ngn_per_usd === 'number' ? '₦'+Number(fx.ngn_per_usd).toLocaleString('en-NG',{minimumFractionDigits:2,maximumFractionDigits:4}) : '—'}</strong>
        <span>{fx?.date ? `Rate date: ${fx.date} · Volume-weighted average` : 'Latest CBN NFEM rate unavailable'}</span>
      </div>
      <b>🇳🇬 NIGERIAN NAIRA<br/><small>NGN</small></b>
    </div>
    <div className="ng-macro-grid">
      <MacroLine title="CBN USD/NGN exchange-rate history" unit="NGN per US$" points={indicators.exchange_rate?.series || []}/>
      <MacroLine title="Real GDP growth" unit="% year-on-year" points={indicators.gdp_growth?.series || []}/>
      <MacroLine title="Headline inflation" unit="% year-on-year" points={indicators.inflation?.series || []}/>
      <MacroLine title="Food inflation" unit="% year-on-year" points={indicators.food_inflation?.series || []}/>
    </div>
    <p className="score-note">{macroStatus}</p>
    <p className="score-note">Sources: CBN NFEM official weighted-average rate, CBN daily exchange-rate history, CBN real-GDP series and CBN monthly CPI tables. The NFEM figure is published on business days; it is not an intraday bank quote or parallel-market rate. The historic exchange-rate series spans multiple FX regimes and is shown separately from today's NFEM fixing.</p>
  </section>
}
