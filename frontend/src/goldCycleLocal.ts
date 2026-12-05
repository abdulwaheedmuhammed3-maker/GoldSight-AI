/**
 * Local continuity calculation for the research-only Gold Cycle Index.
 *
 * This mirrors the backend's completed-weekly-bar calculation so a previously
 * downloaded XAUUSD weekly history can still produce a last-known GCI reading
 * while the API is restarting. It never generates a trade signal.
 */
type WeeklyBar = {
  time: number
  open: number
  high: number
  low: number
  close: number
}

export type CachedGciReading = {
  status: 'READY' | 'INSUFFICIENT_HISTORY'
  score: number | null
  scale_min?: number
  scale_max?: number
  band?: string
  band_range?: string
  regime?: string
  interpretation?: string
  symbol: 'XAUUSD'
  timeframe: '1w'
  provider?: string | null
  as_of?: number
  source_as_of?: string
  history_weeks: number
  minimum_history_weeks: number
  cycle?: {
    estimated_length_weeks: number
    reference_length_weeks: number
    weeks_since_last_confirmed_low: number | null
    phase_position: number | null
    status: string
    confirmed_trough_count: number
    confidence: string
    estimator_confidence: string
  }
  components?: {
    range_position: number
    momentum_z: number
    momentum_position: number
    cycle_phase_score: number
    weights: Record<string, number>
  }
  method?: {
    name: string
    version: string
    description: string
    cycle_window: string
    formula: string
    cycle_detection: string
    regime: string
    thresholds?: string
    validation?: string
  }
  history?: Array<{time:number;score:number;regime:string;band:string}>
  research_only: true
  trade_signal: false
  reason?: string
}

const WEEK_SECONDS = 7 * 24 * 60 * 60
const MIN_HISTORY_WEEKS = 52
const DEFAULT_CYCLE_WEEKS = 26
const MIN_CYCLE_WEEKS = 17
const MAX_CYCLE_WEEKS = 39

function normalizeCompletedWeeklyCandles(candles: unknown[]): WeeklyBar[] {
  const byTime = new Map<number, WeeklyBar>()
  const now = Date.now() / 1000
  for (const raw of candles) {
    if (!raw || typeof raw !== 'object') continue
    const candle = raw as Record<string, unknown>
    const time = candle.time
    if (typeof time !== 'number' || !Number.isFinite(time) ||
        !Number.isInteger(time) || time < 0 || time + WEEK_SECONDS > now ||
        candle.closed === false) continue
    const values = [candle.open, candle.high, candle.low, candle.close]
    if (values.some(value => typeof value !== 'number' || !Number.isFinite(value) || value <= 0)) continue
    const [open, high, low, close] = values as number[]
    if (high < Math.max(open, close, low) || low > Math.min(open, close, high)) continue
    byTime.set(time, {time, open, high, low, close})
  }
  return Array.from(byTime.values()).sort((a,b) => a.time-b.time)
}

function sma(values: number[], period: number): number {
  const slice = values.slice(-period)
  return slice.reduce((total,value) => total+value,0)/period
}

function sampleStdev(values: number[]): number {
  if (values.length < 2) return 0
  const average = values.reduce((sum,value)=>sum+value,0)/values.length
  const squared = values.reduce((sum,value)=>sum+(value-average)**2,0)
  return Math.sqrt(squared/(values.length-1))
}

function median(values: number[]): number {
  if (!values.length) return 0
  const ordered = [...values].sort((a,b)=>a-b)
  const middle = Math.floor(ordered.length/2)
  return ordered.length%2 ? ordered[middle] : (ordered[middle-1]+ordered[middle])/2
}

function confirmedCycleLows(bars: WeeklyBar[]): number[] {
  const pivots: number[] = []
  for (let index=2; index<bars.length-2; index++) {
    const candidate = bars[index].low
    const left = [bars[index-1].low,bars[index-2].low]
    const right = [bars[index+1].low,bars[index+2].low]
    if (left.every(value=>candidate<value) && right.every(value=>candidate<=value)) pivots.push(index)
  }
  return pivots
}

function estimateCycleWeeks(bars: WeeklyBar[]): {weeks:number;pivots:number[];confidence:string;intervals:number[]} {
  const pivots = confirmedCycleLows(bars)
  const intervals: number[] = []
  for (let index=1;index<pivots.length;index++) {
    const weeks=(bars[pivots[index]].time-bars[pivots[index-1]].time)/WEEK_SECONDS
    if (weeks>=MIN_CYCLE_WEEKS && weeks<=MAX_CYCLE_WEEKS) intervals.push(weeks)
  }
  if (intervals.length>=3) return {weeks:Math.round(median(intervals.slice(-4))),pivots,confidence:'HIGH',intervals}
  if (intervals.length>=1) return {weeks:Math.round(median(intervals)),pivots,confidence:'MEDIUM',intervals}
  return {weeks:DEFAULT_CYCLE_WEEKS,pivots,confidence:'LOW',intervals}
}

function bandFor(score:number): [string,string] {
  if (score<=50) return ['MAXIMUM BOTTOMING','0–50']
  if (score<=99) return ['MINIMUM BOTTOMING','51–99']
  if (score<350) return ['NEUTRAL','100–349']
  if (score<=400) return ['MINIMUM TOPPING','350–400']
  return ['MAXIMUM TOPPING','401–450']
}

function interpretationFor(regime:string,band:string):string {
  if (regime==='BULL') {
    if (band.includes('BOTTOMING')) return 'Cycle weakness inside a bullish long-term regime may be an accumulation watch area. Wait for price structure and risk confirmation; this is not a buy signal.'
    if (band.includes('TOPPING')) return 'Gold is extended within a bullish regime. Strong bull cycles can remain elevated; do not treat this reading as an automatic short.'
    return 'The cycle is in its middle range while the longer-term trend remains bullish.'
  }
  if (regime==='BEAR') {
    if (band.includes('BOTTOMING')) return 'Gold is weak within a bearish long-term regime. A low cycle score does not confirm a durable bottom; wait for a structural reversal.'
    if (band.includes('TOPPING')) return 'A cyclical rally is extended within a bearish regime. Watch for confirmed rejection and bearish structure; the index is not a sell signal.'
    return 'The cycle is in its middle range while the longer-term trend remains bearish.'
  }
  if (band.includes('BOTTOMING')) return 'Potential cycle-low conditions, but the long-term regime is transitional; await confirmation.'
  if (band.includes('TOPPING')) return 'Potential cycle-high conditions, but the long-term regime is transitional; await confirmation.'
  return 'No strong cycle extreme is present and the long-term regime is transitional.'
}

function calculateSnapshot(bars:WeeklyBar[]):Omit<CachedGciReading,'symbol'|'timeframe'|'provider'|'history'|'method'> {
  const closes=bars.map(bar=>bar.close)
  if (bars.length<MIN_HISTORY_WEEKS) {
    return {
      status:'INSUFFICIENT_HISTORY',score:null,regime:'UNKNOWN',band:'UNAVAILABLE',
      history_weeks:bars.length,minimum_history_weeks:MIN_HISTORY_WEEKS,
      research_only:true,trade_signal:false,
      reason:`At least ${MIN_HISTORY_WEEKS} completed weekly candles are required.`,
    }
  }
  const sma26=sma(closes,26)
  const sma52=sma(closes,52)
  const priorSma26=closes.slice(-39,-13).reduce((sum,value)=>sum+value,0)/26
  const regime=sma26>sma52 && sma26>priorSma26 ? 'BULL' :
    sma26<sma52 && sma26<priorSma26 ? 'BEAR' : 'TRANSITION'
  const {weeks:cycleWeeks,pivots,confidence:cycleConfidence,intervals}=estimateCycleWeeks(bars)
  const lastPivot=pivots.length ? pivots[pivots.length-1] : null
  const weeksSinceLow=lastPivot==null ? null :
    Math.max(0,Math.floor((bars[bars.length-1].time-bars[lastPivot].time)/WEEK_SECONDS))
  const rangeBars=bars.slice(-cycleWeeks)
  const rangeLow=Math.min(...rangeBars.map(bar=>bar.low))
  const rangeHigh=Math.max(...rangeBars.map(bar=>bar.high))
  const rangeWidth=rangeHigh-rangeLow
  const rangePosition=rangeWidth>0 ? Math.min(1,Math.max(0,(closes[closes.length-1]-rangeLow)/rangeWidth)) : 0.5
  const returns:number[]=[]
  for(let index=Math.max(1,closes.length-26);index<closes.length;index++) returns.push(closes[index]/closes[index-1]-1)
  let momentumZ=0
  if(returns.length>=8) {
    const volatility=sampleStdev(returns)
    const sixWeekReturn=closes[closes.length-1]/closes[closes.length-7]-1
    if(volatility>1e-12) momentumZ=sixWeekReturn/(volatility*Math.sqrt(6))
  }
  momentumZ=Math.min(4,Math.max(-4,momentumZ))
  const momentumPosition=1/(1+Math.exp(-momentumZ))
  let cyclePhaseScore=225
  let phasePosition:number|null=null
  let cycleStatus='UNCONFIRMED'
  if(weeksSinceLow!=null) {
    cycleStatus=weeksSinceLow>cycleWeeks*1.20?'EXTENDED':'IN_CYCLE'
    if(cycleStatus!=='EXTENDED') {
      phasePosition=Math.min(1,Math.max(0,weeksSinceLow/cycleWeeks))
      cyclePhaseScore=225*(1-Math.cos(2*Math.PI*phasePosition))
    }
  }
  const score=Math.round(Math.min(450,Math.max(0,
    0.50*(450*rangePosition)+0.30*(450*momentumPosition)+0.20*cyclePhaseScore
  ))*10)/10
  const [band,bandRange]=bandFor(score)
  const quality=intervals.length>=3 && bars.length>=104?'HIGH':
    intervals.length>=1 && bars.length>=78?'MEDIUM':'LOW'
  return {
    status:'READY',score,scale_min:0,scale_max:450,band,band_range:bandRange,regime,
    interpretation:interpretationFor(regime,band),
    cycle:{
      estimated_length_weeks:cycleWeeks,reference_length_weeks:DEFAULT_CYCLE_WEEKS,
      weeks_since_last_confirmed_low:weeksSinceLow,
      phase_position:phasePosition==null?null:Math.round(phasePosition*10000)/10000,
      status:cycleStatus,confirmed_trough_count:pivots.length,
      confidence:quality,estimator_confidence:cycleConfidence,
    },
    components:{
      range_position:Math.round(rangePosition*10000)/10000,
      momentum_z:Math.round(momentumZ*10000)/10000,
      momentum_position:Math.round(momentumPosition*10000)/10000,
      cycle_phase_score:Math.round(cyclePhaseScore*100)/100,
      weights:{cycle_range:0.5,momentum:0.3,cycle_phase:0.2},
    },
    as_of:bars[bars.length-1].time,history_weeks:bars.length,
    minimum_history_weeks:MIN_HISTORY_WEEKS,research_only:true,trade_signal:false,
  }
}

export function calculateCachedGoldCycleIndex(
  candles: unknown[],
  provider?: string | null,
): CachedGciReading | null {
  const bars=normalizeCompletedWeeklyCandles(candles)
  if(!bars.length) return null
  const snapshot=calculateSnapshot(bars)
  const history:Array<{time:number;score:number;regime:string;band:string}>=[]
  if(snapshot.status==='READY') {
    const start=Math.max(MIN_HISTORY_WEEKS-1,bars.length-Math.max(1,Math.min(104,156)))
    for(let end=start;end<bars.length;end++) {
      const point=calculateSnapshot(bars.slice(0,end+1))
      if(point.status==='READY' && point.score!=null && point.band && point.regime) {
        history.push({time:point.as_of!,score:point.score,regime:point.regime,band:point.band})
      }
    }
  }
  return {
    ...snapshot,
    symbol:'XAUUSD',timeframe:'1w',provider:provider||'Saved XAUUSD weekly candles',
    source_as_of:snapshot.as_of ? new Date(snapshot.as_of*1000).toISOString() : undefined,
    history,
    method:{
      name:'TradeSight Gold Cycle Index',version:'0.1.0',
      description:'Original transparent cycle gauge inspired by public six-month gold-cycle research; not a reproduction of any proprietary indicator.',
      cycle_window:`${MIN_CYCLE_WEEKS}–${MAX_CYCLE_WEEKS} weekly bars, default ${DEFAULT_CYCLE_WEEKS}`,
      formula:'50% rolling cycle-range position + 30% volatility-normalized six-week momentum + 20% phase oscillator',
      cycle_detection:'Confirmed weekly swing lows using two bars on each side; median valid trough spacing measured in elapsed calendar weeks.',
      regime:'26-week and 52-week simple moving averages with 13-week 26W-SMA slope.',
      thresholds:'Provisional reference bands adapted from publicly described GCI ranges; not calibrated or validated for this independent TradeSight formula.',
      validation:'13-week forward-return study with a chronological 30% holdout; descriptive only, no simulated trading costs or execution.',
    },
  }
}
