/** Local continuity calculation for MCI using saved completed weekly OHLC candles. */
export type MciSymbol = 'BTCUSD'|'EURUSD'|'GBPUSD'|'USDJPY'|'AUDUSD'|'USDCAD'|'USDCHF'|'NZDUSD'|'USDNGN'|'EURGBP'
type WeeklyBar = {time:number;open:number;high:number;low:number;close:number}
type Profile = {
  asset_class:string;range_lookback_weeks:number;minimum_cycle_weeks:number;
  maximum_cycle_weeks:number;default_cycle_weeks:number;
  weights:{range_position:number;momentum:number;cycle_phase:number}
}
export type MciReading = {
  status:'READY'|'INSUFFICIENT_HISTORY'
  symbol:MciSymbol
  asset_class:string
  timeframe:'1w'
  score:number|null
  band?:string
  band_range?:string
  regime?:string
  as_of?:number
  provider?:string|null
  history_weeks:number
  minimum_history_weeks:number
  confidence?:string
  source_status?:string
  source_updated_at?:string|null
  source_age_days?:number|null
  cycle?:{
    estimated_length_weeks:number;weeks_since_last_confirmed_low:number|null;
    phase_position:number|null;status:string;confirmed_trough_count:number;
    valid_cycle_intervals:number;estimator_confidence:string
  }
  history?:Array<{time:number;score:number;regime:string;band:string}>
  reason?:string
  research_only:true
  trade_signal:false
}

const WEEK_SECONDS=604800
const MIN_HISTORY_WEEKS=52
const profiles:Record<MciSymbol,Profile>={
  BTCUSD:{asset_class:'CRYPTO',range_lookback_weeks:52,minimum_cycle_weeks:26,maximum_cycle_weeks:260,default_cycle_weeks:156,weights:{range_position:.4,momentum:.4,cycle_phase:.2}},
  EURUSD:{asset_class:'FX',range_lookback_weeks:26,minimum_cycle_weeks:13,maximum_cycle_weeks:104,default_cycle_weeks:26,weights:{range_position:.5,momentum:.3,cycle_phase:.2}},
  GBPUSD:{asset_class:'FX',range_lookback_weeks:26,minimum_cycle_weeks:13,maximum_cycle_weeks:104,default_cycle_weeks:26,weights:{range_position:.5,momentum:.3,cycle_phase:.2}},
  USDJPY:{asset_class:'FX',range_lookback_weeks:26,minimum_cycle_weeks:13,maximum_cycle_weeks:104,default_cycle_weeks:26,weights:{range_position:.5,momentum:.3,cycle_phase:.2}},
  AUDUSD:{asset_class:'FX',range_lookback_weeks:26,minimum_cycle_weeks:13,maximum_cycle_weeks:104,default_cycle_weeks:26,weights:{range_position:.5,momentum:.3,cycle_phase:.2}},
  USDCAD:{asset_class:'FX',range_lookback_weeks:26,minimum_cycle_weeks:13,maximum_cycle_weeks:104,default_cycle_weeks:26,weights:{range_position:.5,momentum:.3,cycle_phase:.2}},
  USDCHF:{asset_class:'FX',range_lookback_weeks:26,minimum_cycle_weeks:13,maximum_cycle_weeks:104,default_cycle_weeks:26,weights:{range_position:.5,momentum:.3,cycle_phase:.2}},
  NZDUSD:{asset_class:'FX',range_lookback_weeks:26,minimum_cycle_weeks:13,maximum_cycle_weeks:104,default_cycle_weeks:26,weights:{range_position:.5,momentum:.3,cycle_phase:.2}},
  EURGBP:{asset_class:'FX',range_lookback_weeks:26,minimum_cycle_weeks:13,maximum_cycle_weeks:104,default_cycle_weeks:26,weights:{range_position:.5,momentum:.3,cycle_phase:.2}},
  USDNGN:{asset_class:'EMERGING_FX',range_lookback_weeks:52,minimum_cycle_weeks:26,maximum_cycle_weeks:156,default_cycle_weeks:52,weights:{range_position:.55,momentum:.3,cycle_phase:.15}},
}
const symbols=Object.keys(profiles) as MciSymbol[]

function normalize(candles:unknown[]):WeeklyBar[]{
  const byTime=new Map<number,WeeklyBar>()
  const now=Date.now()/1000
  for(const raw of candles){
    if(!raw||typeof raw!=='object')continue
    const candle=raw as Record<string,unknown>
    const time=candle.time
    if(typeof time!=='number'||!Number.isFinite(time)||!Number.isInteger(time)||time<0||time+WEEK_SECONDS>now||candle.closed===false)continue
    const values=[candle.open,candle.high,candle.low,candle.close]
    if(values.some(value=>typeof value!=='number'||!Number.isFinite(value)||value<=0))continue
    const [open,high,low,close]=values as number[]
    if(high<Math.max(open,close,low)||low>Math.min(open,close,high))continue
    byTime.set(time,{time,open,high,low,close})
  }
  return Array.from(byTime.values()).sort((a,b)=>a.time-b.time)
}
const sma=(values:number[],period:number)=>values.slice(-period).reduce((sum,value)=>sum+value,0)/period
function stdev(values:number[]):number{
  if(values.length<2)return 0
  const average=values.reduce((sum,value)=>sum+value,0)/values.length
  return Math.sqrt(values.reduce((sum,value)=>sum+(value-average)**2,0)/(values.length-1))
}
function median(values:number[]):number{
  const sorted=[...values].sort((a,b)=>a-b),middle=Math.floor(sorted.length/2)
  return sorted.length%2?sorted[middle]:(sorted[middle-1]+sorted[middle])/2
}
function bandFor(score:number):[string,string]{
  if(score<=20)return ['DEEP LOWER CYCLE','0–20']
  if(score<=40)return ['LOWER CYCLE','21–40']
  if(score<60)return ['MID-CYCLE','41–59']
  if(score<80)return ['UPPER CYCLE','60–79']
  return ['DEEP UPPER CYCLE','80–100']
}
function regimeFor(closes:number[]):string{
  const fast=sma(closes,26),slow=sma(closes,52)
  const prior=closes.slice(-39,-13).reduce((sum,value)=>sum+value,0)/26
  return fast>slow&&fast>prior?'BULL':fast<slow&&fast<prior?'BEAR':'TRANSITION'
}
function snapshot(bars:WeeklyBar[],profile:Profile){
  if(bars.length<MIN_HISTORY_WEEKS)return {status:'INSUFFICIENT_HISTORY' as const,score:null,history_weeks:bars.length,minimum_history_weeks:MIN_HISTORY_WEEKS}
  const closes=bars.map(bar=>bar.close)
  const rangeBars=bars.slice(-profile.range_lookback_weeks)
  const low=Math.min(...rangeBars.map(bar=>bar.low)),high=Math.max(...rangeBars.map(bar=>bar.high))
  const width=high-low
  const rangePosition=width>0?Math.min(1,Math.max(0,(closes[closes.length-1]-low)/width)):.5
  const returns:number[]=[]
  for(let i=Math.max(1,closes.length-26);i<closes.length;i++)returns.push(closes[i]/closes[i-1]-1)
  const volatility=stdev(returns)
  const sixWeekReturn=closes[closes.length-1]/closes[closes.length-7]-1
  const momentumZ=returns.length>=8&&volatility>1e-12?Math.min(4,Math.max(-4,sixWeekReturn/(volatility*Math.sqrt(6)))):0
  const momentumPosition=1/(1+Math.exp(-momentumZ))
  const pivots:number[]=[]
  for(let i=2;i<bars.length-2;i++){
    const candidate=bars[i].low
    if(candidate<bars[i-1].low&&candidate<bars[i-2].low&&candidate<=bars[i+1].low&&candidate<=bars[i+2].low)pivots.push(i)
  }
  const intervals:number[]=[]
  for(let i=1;i<pivots.length;i++){
    const weeks=(bars[pivots[i]].time-bars[pivots[i-1]].time)/WEEK_SECONDS
    if(weeks>=profile.minimum_cycle_weeks&&weeks<=profile.maximum_cycle_weeks)intervals.push(weeks)
  }
  const cycleWeeks=intervals.length>=3?Math.round(median(intervals.slice(-4))):intervals.length?Math.round(median(intervals)):profile.default_cycle_weeks
  const estimatorConfidence=intervals.length>=3?'HIGH':intervals.length?'MEDIUM':'LOW'
  const lastPivot=pivots.length?pivots[pivots.length-1]:null
  const weeksSinceLow=lastPivot==null?null:Math.max(0,Math.floor((bars[bars.length-1].time-bars[lastPivot].time)/WEEK_SECONDS))
  let phasePosition:number|null=null,cyclePhase=.5,cycleStatus='UNCONFIRMED'
  if(weeksSinceLow!=null){
    cycleStatus=weeksSinceLow>cycleWeeks*1.2?'EXTENDED':'IN_CYCLE'
    if(cycleStatus==='IN_CYCLE'){
      phasePosition=Math.min(1,Math.max(0,weeksSinceLow/cycleWeeks))
      cyclePhase=(1-Math.cos(2*Math.PI*phasePosition))/2
    }
  }
  const weights=profile.weights
  const score=Math.round(Math.min(100,Math.max(0,100*(weights.range_position*rangePosition+weights.momentum*momentumPosition+weights.cycle_phase*cyclePhase)))*10)/10
  const regime=regimeFor(closes)
  const confidence=intervals.length>=3&&bars.length>=156?'HIGH':intervals.length>=1&&bars.length>=104?'MEDIUM':'LOW'
  const [band,bandRange]=bandFor(score)
  return {
    status:'READY' as const,score,band,band_range:bandRange,regime,
    as_of:bars[bars.length-1].time,history_weeks:bars.length,minimum_history_weeks:MIN_HISTORY_WEEKS,confidence,
    cycle:{estimated_length_weeks:cycleWeeks,weeks_since_last_confirmed_low:weeksSinceLow,phase_position:phasePosition==null?null:Math.round(phasePosition*10000)/10000,status:cycleStatus,confirmed_trough_count:pivots.length,valid_cycle_intervals:intervals.length,estimator_confidence:estimatorConfidence},
  }
}

export function calculateCachedMultiAssetCycleIndex(symbol:MciSymbol,candles:unknown[],provider?:string|null):MciReading|null{
  const profile=profiles[symbol]
  const bars=normalize(candles)
  if(!bars.length)return null
  const current=snapshot(bars,profile)
  const history:Array<{time:number;score:number;regime:string;band:string}>=[]
  if(current.status==='READY'){
    const start=Math.max(MIN_HISTORY_WEEKS-1,bars.length-104)
    for(let end=start;end<bars.length;end++){
      const point=snapshot(bars.slice(0,end+1),profile)
      if(point.status==='READY'&&point.score!=null&&point.band&&point.regime)history.push({time:bars[end].time,score:point.score,regime:point.regime,band:point.band})
    }
  }
  return {
    ...current,symbol,asset_class:profile.asset_class,timeframe:'1w',
    provider:provider||'Saved weekly candles',history,
    source_status:'LAST_KNOWN',source_age_days:Math.max(0,(Date.now()/1000-(bars[bars.length-1].time+WEEK_SECONDS))/86400),
    research_only:true,trade_signal:false,
  } as MciReading
}

export const MCI_SYMBOLS=MciSymbolList()
function MciSymbolList():MciSymbol[]{return symbols}
