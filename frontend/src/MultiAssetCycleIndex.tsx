import { useCallback, useEffect, useState } from 'react'
import { readDataCache, writeDataCache } from './dataCache'
import { calculateCachedMultiAssetCycleIndex, type MciReading, type MciSymbol } from './multiAssetCycleLocal'

const API = 'https://goldsight-ai-api.onrender.com'
const CACHE_KEY = 'tradesight-mci-weekly-v1'
type MciMethod = {
  description?:string
  formula?:string
  cycle_detection?:string
  regime?:string
  thresholds?:string
  validation?:string
}
type MciView = MciReading & {method?:MciMethod}
type MciCache = Partial<Record<MciSymbol,MciView>>

const labels:Record<MciSymbol,string> = {
  BTCUSD:'Bitcoin · BTC/USD',
  EURUSD:'Euro / US Dollar',
  GBPUSD:'British Pound / US Dollar',
  USDJPY:'US Dollar / Japanese Yen',
  AUDUSD:'Australian Dollar / US Dollar',
  USDCAD:'US Dollar / Canadian Dollar',
  USDCHF:'US Dollar / Swiss Franc',
  NZDUSD:'New Zealand Dollar / US Dollar',
  USDNGN:'US Dollar / Nigerian Naira',
  EURGBP:'Euro / British Pound',
}

function readCachedReading(symbol:MciSymbol):MciView|null{
  const saved=readDataCache<MciCache>(CACHE_KEY,{})
  const prior=saved[symbol]
  const weeklySnapshot=readDataCache<{candles?:unknown[];provider?:string|null}|null>(symbol+':1w:forecastSnapshot',null)
  const weeklyChart=readDataCache<{candles?:unknown[];provider?:string|null}|null>('tradesight-chart:'+symbol+':1w',null)
  const candleMap=new Map<number,unknown>()
  for(const candle of [...(weeklySnapshot?.candles||[]),...(weeklyChart?.candles||[])]){
    if(candle&&typeof candle==='object'&&typeof (candle as any).time==='number')candleMap.set((candle as any).time,candle)
  }
  const local=calculateCachedMultiAssetCycleIndex(
    symbol,Array.from(candleMap.values()),
    weeklySnapshot?.provider||weeklyChart?.provider||null,
  ) as MciView|null
  const priorReading=prior&&prior.score!=null&&Number.isFinite(prior.score)
    ? {...prior,status:'STALE'} as MciView:null
  const localReading=local?.status==='READY'&&local.score!=null&&Number.isFinite(local.score)
    ? {...local,status:'STALE'} as MciView:local
  if(priorReading&&localReading?.score!=null&&Number(localReading.as_of||0)>Number(priorReading.as_of||0))return localReading
  return priorReading||localReading
}

function dateLabel(value?:number):string{
  if(!value||!Number.isFinite(value))return '—'
  return new Intl.DateTimeFormat(undefined,{dateStyle:'medium'}).format(new Date(value*1000))
}

function isLastKnown(item:MciView):boolean{
  return item.status==='STALE'||item.source_status==='LAST_KNOWN_HISTORY'||
    item.source_status==='STALE_HISTORY'||item.source_status==='LAST_KNOWN'||
    (typeof item.source_age_days==='number'&&item.source_age_days>14)
}

function interpretationFor(item:MciView):string{
  const score=Number(item.score)
  const regime=String(item.regime||'TRANSITION')
  if(score<=20){
    return regime==='BULL'
      ? 'The instrument is near the lower end of its measured cycle range while its longer-term regime remains bullish. This is cycle context, not a buy signal.'
      : regime==='BEAR'
        ? 'The instrument is near the lower end of its measured cycle range and the longer-term regime remains bearish. A low reading does not confirm a durable bottom.'
        : 'The instrument is near the lower end of its measured cycle range, but the longer-term regime is transitional. Wait for independent price-structure confirmation.'
  }
  if(score<=40){
    return regime==='BEAR'
      ? 'The cycle remains in its lower range while the longer-term regime is bearish.'
      : 'The cycle is below its midpoint. Read it alongside the weekly regime and current price structure.'
  }
  if(score<60){
    return 'The cycle is in its middle range while the longer-term trend remains '+(regime==='BULL'?'bullish':regime==='BEAR'?'bearish':'transitional')+'.'
  }
  if(score<80){
    return regime==='BEAR'
      ? 'The instrument is in the upper half of its cycle range despite a bearish longer-term regime. This can reflect a counter-trend recovery.'
      : 'The instrument is in the upper half of its measured cycle range. It is context, not an entry signal.'
  }
  return regime==='BEAR'
    ? 'A cyclical rally is extended within a bearish longer-term regime. Do not treat the reading as an automatic sell.'
    : regime==='BULL'
      ? 'The instrument is near the upper end of its measured cycle range within a bullish regime. Strong trends can remain elevated.'
      : 'The instrument is near the upper end of its measured cycle range while the longer-term regime is transitional.'
}

const scaleBands=[
  {label:'DEEP LOWER',width:20,color:'#2bbf83'},
  {label:'LOWER',width:20,color:'#79c6a7'},
  {label:'MID-CYCLE',width:20,color:'#71849a'},
  {label:'UPPER',width:20,color:'#d69a4a'},
  {label:'DEEP UPPER',width:20,color:'#d16b7b'},
]

export default function MultiAssetCycleIndex({symbol}:{symbol:MciSymbol}){
  const [data,setData]=useState<MciView|null>(()=>readCachedReading(symbol))
  const [loading,setLoading]=useState(false)

  const refresh=useCallback(async()=>{
    setLoading(true)
    try{
      const response=await fetch(API+'/api/v1/mci/'+symbol,{cache:'no-store'})
      const incoming=await response.json() as MciView
      if(!response.ok)throw new Error('Weekly cycle history is not available.')
      setData(previous=>{
        const valid=incoming.status==='READY'&&typeof incoming.score==='number'&&Number.isFinite(incoming.score)
        if(valid){
          const incomingTime=Number(incoming.as_of||0)
          const previousTime=Number(previous?.as_of||0)
          if(previous?.score!=null&&Number.isFinite(previous.score)&&incomingTime>0&&previousTime>incomingTime){
            return {...previous,status:'STALE'}
          }
          return incoming
        }
        if(previous?.score!=null&&Number.isFinite(previous.score))return {...previous,status:'STALE'}
        return incoming
      })
    }catch{
      setData(previous=>previous?.score!=null&&Number.isFinite(previous.score)
        ? {...previous,status:'STALE'}
        : previous)
    }finally{
      setLoading(false)
    }
  },[symbol])

  useEffect(()=>{
    if(!data)return
    const saved=readDataCache<MciCache>(CACHE_KEY,{})
    writeDataCache(CACHE_KEY,{...saved,[symbol]:data})
  },[data,symbol])

  useEffect(()=>{
    let active=true
    let timer:number|undefined
    const run=async()=>{
      if(!active)return
      await refresh()
      if(!active)return
      timer=window.setTimeout(run,60*60*1000)
    }
    const onFocus=()=>{
      if(document.visibilityState==='visible'){
        if(timer!==undefined)window.clearTimeout(timer)
        void run()
      }
    }
    void run()
    window.addEventListener('focus',onFocus)
    document.addEventListener('visibilitychange',onFocus)
    return()=>{
      active=false
      if(timer!==undefined)window.clearTimeout(timer)
      window.removeEventListener('focus',onFocus)
      document.removeEventListener('visibilitychange',onFocus)
    }
  },[refresh])

  const ready=data?.score!=null&&Number.isFinite(data.score)
  const score=ready?Math.min(100,Math.max(0,Number(data?.score))):null
  const regime=data?.regime==='BULL'?'BULLISH':data?.regime==='BEAR'?'BEARISH':'TRANSITION'
  const history=data?.history||[]
  const lastKnown=Boolean(ready&&data&&isLastKnown(data))

  return <section className="panel history-panel mci-panel mci-instrument-panel">
    <div className="panel-head">
      <div>
        <p className="eyebrow">{symbol} · MEDIUM-TERM CYCLE</p>
        <h2>Multi-Asset Cycle Index</h2>
        <p className="muted">{labels[symbol]} · weekly cycle positioning and momentum</p>
      </div>
      <button type="button" className="refresh" onClick={()=>void refresh()} disabled={loading}>
        {loading?'Updating…':'↻ Refresh'}
      </button>
    </div>

    <div className="gci-status-row">
      <span className={'gci-status '+(lastKnown?'is-stale':'is-current')}>
        {ready?(lastKnown?'LAST READING':'CALCULATED'):'BUILDING WEEKLY HISTORY'}
      </span>
      <span className="muted">Research only · Does not generate trades</span>
    </div>

    {ready&&data ? <>
      <div className="gci-score-row">
        <div>
          <div className="gci-score">{score?.toFixed(1)}<small> / 100</small></div>
          <div className="gci-band">{data.band} <span>({data.band_range})</span></div>
          <small className="gci-provisional">Provisional bands · forward calibration pending</small>
        </div>
        <div className="gci-regime">
          <small>WEEKLY REGIME</small>
          <b className={regime==='BULLISH'?'green':regime==='BEARISH'?'red':''}>{regime}</b>
        </div>
      </div>

      <div className="mci-scale" aria-label="Multi-Asset Cycle Index scale from 0 to 100">
        {scaleBands.map(item=><div key={item.label} title={item.label} style={{width:String(item.width)+'%',background:item.color}} />)}
        <span className="gci-marker" style={{left:String(score)+'%'}} />
      </div>
      <div className="mci-scale-labels"><span>0 · LOWER</span><span>50 · MID-CYCLE</span><span>100 · UPPER</span></div>

      <p className="gci-interpretation">{interpretationFor(data)}</p>

      <div className="gci-facts">
        <div><small>ESTIMATED CYCLE</small><b>{data.cycle?.estimated_length_weeks??'—'} weeks</b></div>
        <div><small>WEEKS SINCE LOW</small><b>{data.cycle?.weeks_since_last_confirmed_low??'—'}</b></div>
        <div><small>CYCLE CONFIDENCE</small><b>{data.confidence||data.cycle?.estimator_confidence||'LOW'}</b></div>
        <div><small>WEEKLY HISTORY</small><b>{data.history_weeks??'—'} bars</b></div>
      </div>

      {history.length>1&&<div className="gci-history">
        <div className="gci-subhead"><b>Historical cycle readings</b><small>Weekly · no look-ahead</small></div>
        <div className="gci-history-bars mci-history-bars">
          {history.slice(-26).map((point,index)=><div key={point.time} title={dateLabel(point.time)+' · '+point.score.toFixed(1)+' · '+point.band} style={{height:String(Math.max(4,point.score))+'%',opacity:index===history.slice(-26).length-1?1:.72}} />)}
        </div>
      </div>}

      <details className="gci-method">
        <summary>Calculation and interpretation</summary>
        <p>{data.method?.description||'The MCI combines weekly range position, volatility-adjusted momentum and confirmed cycle phase.'}</p>
        <p><b>Formula:</b> {data.method?.formula||'Asset-class-weighted blend of range position, momentum and cycle phase.'}</p>
        <p><b>Cycle detection:</b> {data.method?.cycle_detection||'Confirmed weekly swing lows are used to estimate cycle timing.'}</p>
        <p><b>Trend regime:</b> {data.method?.regime||'26-week and 52-week moving averages with slope context.'}</p>
        <p><b>Threshold status:</b> {data.method?.thresholds||'Descriptive bands are provisional and are not calibrated trade thresholds.'}</p>
        <p><b>Validation:</b> {data.method?.validation||'Prospective research only; predictive performance has not yet been established.'}</p>
        <p><b>Source:</b> {data.provider||'Connected weekly history'} · Last completed week: {dateLabel(data.as_of)}</p>
      </details>
    </> : <div className="gci-empty">
      <b>Building weekly cycle history</b>
      <p>{data?.reason||'The index will appear after at least 52 completed weekly candles are available.'}</p>
    </div>}

    <p className="gci-footnote">{ready?('Last completed week · '+dateLabel(data?.as_of)+' · '+(lastKnown?'Retained reading; waiting for a newer completed weekly candle.':'Calculated from completed weekly candles.')):'Only completed weekly candles are used. No price history is fabricated.'}</p>
  </section>
}
