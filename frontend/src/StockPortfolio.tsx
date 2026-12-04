import { useEffect, useState } from 'react'
import { readDataCache, writeDataCache } from './dataCache'

const API = (import.meta.env.VITE_API_BASE_URL || 'https://goldsight-ai-api.onrender.com').replace(/\/$/, '')

type MacroPoint = { year:number; value:number; period?:string; label?:string; observation_date?:string; source?:string; published_at?:string }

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

export default function StockPortfolio() {
  const [nigeriaData,setNigeriaData] = useState<any>(() => {
    const cached = readDataCache<any>('tradesight-nigeria-economy-snapshot-v2',null)
    return cached ? { ...cached, status:'STALE', cache_fallback:true } : null
  })
  const [macroStatus,setMacroStatus] = useState(() => readDataCache<any>('tradesight-nigeria-economy-snapshot-v2',null) ? 'Showing saved CBN indicators while fresh data loads…' : 'Loading official CBN data…')

  useEffect(() => {
    let active = true
    const fetchMacro = async () => {
      try {
        const response = await fetch(API+'/api/v1/nigeria/economy',{cache:'no-store'})
        const json = await response.json()
        if (!response.ok) throw new Error(json.detail || 'CBN Nigeria economy data unavailable')
        if (active) {
          setNigeriaData((current:any) => {
            const hasCurrentFx = typeof json?.official_fx?.ngn_per_usd === 'number' && Number.isFinite(json.official_fx.ngn_per_usd) && json.official_fx.ngn_per_usd > 0
            const next = hasCurrentFx ? { ...json, cache_fallback:false } : {
              ...json,
              official_fx: current?.official_fx || json?.official_fx || null,
              reference_fx: current?.reference_fx || json?.reference_fx || null,
              cache_fallback: !!current?.official_fx?.ngn_per_usd,
            }
            if (hasCurrentFx || Array.isArray(next?.indicators?.exchange_rate?.series)) {
              writeDataCache('tradesight-nigeria-economy-snapshot-v2',next)
            }
            return next
          })
          const hasCurrentFx = typeof json?.official_fx?.ngn_per_usd === 'number' && Number.isFinite(json.official_fx.ngn_per_usd) && json.official_fx.ngn_per_usd > 0
          setMacroStatus(hasCurrentFx
            ? (json.status === 'OFFLINE' || json.status === 'PARTIAL' ? 'Latest official CBN fixing and verified NBS/CBN indicators loaded with partial feed coverage.' : 'Official CBN and NBS data loaded.')
            : 'No valid NFEM fixing was received from CBN. The last saved official rate is retained and labelled with its original date.')
        }
      } catch (error) {
        if (active) setMacroStatus(error instanceof Error ? error.message : 'CBN Nigeria economy data unavailable; saved observations retained.')
      }
    }
    void fetchMacro()
    const id = window.setInterval(fetchMacro,30*60*1000)
    return () => { active=false; window.clearInterval(id) }
  }, [])

  const fx=nigeriaData?.official_fx || nigeriaData?.reference_fx
  const indicators=nigeriaData?.indicators || {}

  return <section className="panel stock-portfolio-panel nigeria-economy-dashboard">
    <div className="panel-head">
      <div><p className="eyebrow">NIGERIA · NAIRA & ECONOMY</p><h2>Nigerian Naira & Economy</h2><p className="muted">Official naira-market data, inflation and economic growth from the CBN and NBS.</p></div>
    </div>
    <div className="ng-fx-card">
      <div>
        <small>OFFICIAL CBN / NFEM · USD/NGN</small>
        <strong>{typeof fx?.ngn_per_usd === 'number' ? '₦'+Number(fx.ngn_per_usd).toLocaleString('en-NG',{minimumFractionDigits:2,maximumFractionDigits:4}) : '—'}</strong>
        <span>{fx?.date ? `${nigeriaData?.cache_fallback ? 'Last saved CBN NFEM fixing' : 'CBN NFEM publication'} · ${fx.date} · Volume-weighted average` : 'Latest CBN NFEM rate unavailable — waiting for a valid CBN publication'}</span>
      </div>
      <b>🇳🇬 NIGERIAN NAIRA<br/><small>NGN</small></b>
    </div>
    <div className="ng-macro-grid">
      <MacroLine title="Official CBN NFEM USD/NGN history" unit="NGN per US$" points={indicators.exchange_rate?.series || []} latestValue={fx?.ngn_per_usd ?? null} latestDate={fx?.date || null} latestSource="CBN NFEM" maxPoints={24}/>
      <MacroLine title="Real GDP growth" unit="% year-on-year" points={indicators.gdp_growth?.series || []} latestValue={nigeriaData?.latest?.real_gdp_growth?.value ?? null} latestDate={nigeriaData?.latest?.real_gdp_growth?.label || null} latestSource={nigeriaData?.latest?.real_gdp_growth?.source || "NBS quarterly release"} maxPoints={8}/>
      <MacroLine title="Headline inflation" unit="% year-on-year" points={indicators.inflation?.series || []} latestValue={nigeriaData?.latest?.inflation?.value ?? null} latestDate={nigeriaData?.latest?.inflation?.label || null} latestSource={nigeriaData?.latest?.inflation?.source || "CBN / NBS official CPI"} maxPoints={18}/>
      <MacroLine title="Food inflation" unit="% year-on-year" points={indicators.food_inflation?.series || []} latestValue={nigeriaData?.latest?.food_inflation?.value ?? null} latestDate={nigeriaData?.latest?.food_inflation?.label || null} latestSource={nigeriaData?.latest?.food_inflation?.source || "CBN / NBS official CPI"} maxPoints={18}/>
      <MacroLine title="Core inflation" unit="% year-on-year" points={indicators.core_inflation?.series || []} latestValue={nigeriaData?.latest?.core_inflation?.value ?? null} latestDate={nigeriaData?.latest?.core_inflation?.label || null} latestSource={nigeriaData?.latest?.core_inflation?.source || "CBN / NBS official CPI"} maxPoints={18}/>
    </div>
    <p className="score-note">{macroStatus}</p>
    <p className="score-note">Refresh schedule: CBN NFEM is checked every 30 minutes; CBN CPI is checked every 6 hours; GDP follows NBS quarterly releases. Each chart shows its actual reporting period, not the page refresh date. Official FX is not the parallel-market rate.</p>
    <p className="score-note">Sources: CBN NFEM official volume-weighted average; NBS quarterly GDP reports; CBN/NBS monthly CPI publications. Last successful source checks and cached-data status are included in the API response.</p>
  </section>
}
