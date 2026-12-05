import { useCallback, useEffect, useState } from 'react'
import { readDataCache, writeDataCache } from './dataCache'
import { calculateCachedMultiAssetCycleIndex, MCI_SYMBOLS, type MciReading, type MciSymbol } from './multiAssetCycleLocal'

const API = 'https://goldsight-ai-api.onrender.com'
const CACHE_KEY = 'tradesight-mci-weekly-v1'
type MciResponse = {status:string;assets?:Partial<Record<MciSymbol,MciReading>>;updated_at?:string}

const labels:Record<MciSymbol,string> = {
  BTCUSD:'Bitcoin · BTC/USD',
  EURUSD:'EUR/USD',
  GBPUSD:'GBP/USD',
  USDJPY:'USD/JPY',
  AUDUSD:'AUD/USD',
  USDCAD:'USD/CAD',
  USDCHF:'USD/CHF',
  NZDUSD:'NZD/USD',
  USDNGN:'USD/NGN',
  EURGBP:'EUR/GBP',
}

function readCachedReadings():Partial<Record<MciSymbol,MciReading>>{
  const saved=readDataCache<Partial<Record<MciSymbol,MciReading>>>(CACHE_KEY,{})
  const restored:Partial<Record<MciSymbol,MciReading>>={}
  for(const symbol of MCI_SYMBOLS){
    const prior=saved[symbol]
    const weeklySnapshot=readDataCache<{candles?:unknown[];provider?:string|null}|null>(`${symbol}:1w:forecastSnapshot`,null)
    const weeklyChart=readDataCache<{candles?:unknown[];provider?:string|null}|null>(`tradesight-chart:${symbol}:1w`,null)
    const candleMap=new Map<number,unknown>()
    for(const candle of [...(weeklySnapshot?.candles||[]),...(weeklyChart?.candles||[])]){
      if(candle&&typeof candle==='object'&&typeof (candle as any).time==='number')candleMap.set((candle as any).time,candle)
    }
    const local=calculateCachedMultiAssetCycleIndex(
      symbol,Array.from(candleMap.values()),
      weeklySnapshot?.provider||weeklyChart?.provider||null,
    )
    const priorReading=prior&&prior.score!=null&&Number.isFinite(prior.score)
      ? {...prior,status:'STALE'} as MciReading:null
    const localReading=local?.status==='READY'&&local.score!=null&&Number.isFinite(local.score)
      ? {...local,status:'STALE'} as MciReading:local
    if(priorReading&&localReading?.score!=null&&Number(localReading.as_of||0)>Number(priorReading.as_of||0))restored[symbol]=localReading
    else if(priorReading)restored[symbol]=priorReading
    else if(localReading)restored[symbol]=localReading
  }
  return restored
}

function formatWeek(value?:number):string{
  if(!value||!Number.isFinite(value))return '—'
  return new Intl.DateTimeFormat(undefined,{dateStyle:'medium'}).format(new Date(value*1000))
}

function isLastKnown(item:MciReading):boolean{
  return item.status==='STALE'||item.source_status==='LAST_KNOWN_HISTORY'||
    item.source_status==='STALE_HISTORY'||item.source_status==='LAST_KNOWN'||
    (typeof item.source_age_days==='number'&&item.source_age_days>14)
}

export default function MultiAssetCycleIndex(){
  const [readings,setReadings]=useState<Partial<Record<MciSymbol,MciReading>>>(()=>readCachedReadings())
  const [loading,setLoading]=useState(false)

  const refresh=useCallback(async()=>{
    setLoading(true)
    try{
      const response=await fetch(API+'/api/v1/mci',{cache:'no-store'})
      const json=await response.json() as MciResponse
      if(!response.ok||!json.assets)throw new Error('Weekly cycle history is not available.')
      setReadings(previous=>{
        const next={...previous}
        for(const symbol of MCI_SYMBOLS){
          const incoming=json.assets?.[symbol]
          if(!incoming)continue
          const valid=incoming.status==='READY'&&typeof incoming.score==='number'&&Number.isFinite(incoming.score)
          const current=previous[symbol]
          if(valid){
            const incomingTime=Number(incoming.as_of||0)
            const currentTime=Number(current?.as_of||0)
            if(current?.score!=null&&Number.isFinite(current.score)&&incomingTime>0&&currentTime>incomingTime){
              next[symbol]={...current,status:'STALE'}
            }else{
              next[symbol]=incoming
            }
          }else if(current?.score!=null&&Number.isFinite(current.score)){
            next[symbol]={...current,status:'STALE'}
          }else{
            next[symbol]=incoming
          }
        }
        return next
      })
    }catch{
      setReadings(previous=>Object.fromEntries(
        Object.entries(previous).map(([symbol,item])=>[symbol,item?{...item,status:'STALE'}:item])
      ) as Partial<Record<MciSymbol,MciReading>>)
    }finally{
      setLoading(false)
    }
  },[])

  useEffect(()=>{writeDataCache(CACHE_KEY,readings)},[readings])
  useEffect(()=>{
    let active=true
    let timer:number|undefined
    const run=async()=>{
      if(!active||document.visibilityState!=='visible')return
      await refresh()
      if(active)timer=window.setTimeout(run,60*60*1000)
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

  const readyCount=MCI_SYMBOLS.filter(symbol=>readings[symbol]?.score!=null&&Number.isFinite(readings[symbol]?.score)).length

  return <section className="panel history-panel mci-panel">
    <div className="panel-head">
      <div>
        <p className="eyebrow">BTC + FX · MEDIUM-TERM CYCLE</p>
        <h2>Multi-Asset Cycle Index</h2>
        <p className="muted">Volatility-normalized weekly cycle positioning</p>
      </div>
      <button type="button" className="refresh" onClick={()=>void refresh()} disabled={loading}>
        {loading?'Updating…':'↻ Refresh'}
      </button>
    </div>
    <div className="mci-summary">
      <span>{readyCount} / {MCI_SYMBOLS.length} instruments calculated</span>
      <span>Research only · No trade signals</span>
    </div>
    <div className="mci-grid">
      {MCI_SYMBOLS.map(symbol=>{
        const item=readings[symbol]
        const hasScore=typeof item?.score==='number'&&Number.isFinite(item.score)
        const lastKnown=hasScore&&item?isLastKnown(item):false
        const score=hasScore?Math.min(100,Math.max(0,Number(item?.score))):null
        return <article className="mci-card" key={symbol}>
          <div className="mci-card-head">
            <div><b>{symbol}</b><small>{labels[symbol]}</small></div>
            <span className={lastKnown?'mci-last-known':'mci-card-status'}>
              {hasScore?(lastKnown?'LAST READING':'CALCULATED'):'AWAITING HISTORY'}
            </span>
          </div>
          <div className="mci-score-line">
            <strong>{score==null?'—':score.toFixed(1)}</strong>
            <span>/ 100</span>
          </div>
          <div className="mci-score-track"><span style={{width:`${score??0}%`}} /></div>
          <div className="mci-band-line">
            <b>{hasScore?item?.band:'Weekly history required'}</b>
            <span>{item?.confidence||'—'} confidence</span>
          </div>
          <div className="mci-card-meta">
            <span>REGIME</span>
            <b className={item?.regime==='BULL'?'mci-bull':item?.regime==='BEAR'?'mci-bear':''}>{hasScore?item?.regime||'UNKNOWN':'—'}</b>
            <span>EST. CYCLE</span>
            <b>{hasScore&&item?.cycle?.estimated_length_weeks? `${item.cycle.estimated_length_weeks} weeks`:'—'}</b>
            <span>WEEKLY BARS</span>
            <b>{item?.history_weeks??0}</b>
          </div>
          <p className="mci-card-foot">
            {hasScore? `Last completed week · ${formatWeek(item?.as_of)}` : (item?.reason?'History not available from the selected provider.':'Waiting for completed weekly candles.')}
          </p>
        </article>
      })}
    </div>
    <p className="gci-footnote">MCI scores are asset-specific normalized research readings. Higher scores indicate a higher position in the instrument’s measured cycle range, not a buy or sell instruction. Profiles and bands are provisional pending forward validation.</p>
  </section>
}
