import { Capacitor } from '@capacitor/core'
import { SplashScreen } from '@capacitor/splash-screen'
import { PushNotifications, type Token } from '@capacitor/push-notifications'
import { LocalNotifications } from '@capacitor/local-notifications'
import { registerPlugin } from '@capacitor/core'
import { Component, lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ErrorInfo, type ReactNode } from 'react'
import { createChart, CandlestickSeries, type IChartApi, type CandlestickData, type Time } from 'lightweight-charts'
import CurrencyConverter from './CurrencyConverter'
import WorkspaceManager from './WorkspaceManager'
import { SignOutButton, BiometricUnlockControl } from './AuthGate'
import { getActiveWorkspaceId, isReturningUserLaunch, workspaceChangedEventName } from './authClient'
import { demoApiFetch, listLocalSetupHistory, listLocalTradeHistory, saveLocalQuote, recordLocalSetup } from './demoApi'
import { v1DeviceData } from './deviceDataStore'
import { marketDisplayState, marketHasActionableSetup } from './marketDisplayState.js'
import { loadMarketSnapshots, saveMarketSnapshots } from './marketSnapshotCache'
import { calculateDemoPositionMark, calculateDemoStoredPositionMark, summarizeDemoPnl, demoPnlTone } from './demoPnl.js'

const Education = lazy(() => import('./Education'))
const StockPortfolio = lazy(() => import('./StockPortfolio'))
const GoldCycleIndex = lazy(() => import('./GoldCycleIndex'))
const MultiAssetCycleIndex = lazy(() => import('./MultiAssetCycleIndex'))

type OverlayPlugin = {
  checkPermission(): Promise<{ granted: boolean }>
  requestPermission(): Promise<void>
  start(options: { balance: string; equity: string; activePnl: string; activePnlValue: string; openTrades: string }): Promise<void>
  update(options: { balance: string; equity: string; activePnl: string; activePnlValue: string; openTrades: string }): Promise<void>
  stop(): Promise<void>
}
const TradeSightOverlay = registerPlugin<OverlayPlugin>('TradeSightOverlay')

type AndroidMonitorStatus = {
  running: boolean
  backendStatus: 'CHECKING' | 'RUNNING' | 'STALE' | 'STOPPED' | 'DEGRADED' | 'OFFLINE' | 'UNKNOWN'
  message: string
  lastPollAt: string
  lastCheckedAt: string
  stopReason: string
}
type AndroidMonitorPlugin = {
  start(): Promise<AndroidMonitorStatus>
  stop(): Promise<AndroidMonitorStatus>
  getStatus(): Promise<AndroidMonitorStatus>
}
const TradeSightBackgroundMonitor = registerPlugin<AndroidMonitorPlugin>('TradeSightBackgroundMonitor')


// All Render frontends use this one shared backend; do not allow per-site API overrides.
const API = 'https://goldsight-ai-api.onrender.com'
type TF = '1m' | '5m' | '15m' | '30m' | '45m' | '1h' | '2h' | '4h' | '1d' | '1w' | '1M'
type ContextTF = '1M' | '1w' | '1d' | '4h'
const CONTEXT_FRAME_SECONDS: Readonly<Record<ContextTF, number>> = { '1M': 2_678_400, '1w': 604_800, '1d': 86_400, '4h': 14_400 }
function formatTimeframeLabel(value: string): string { return value.endsWith('m') ? value : value.toUpperCase() }
function timeframeCloseSeconds(openTimeSeconds: number, timeframe: ContextTF): number {
  if (timeframe === '1M') {
    const opened = new Date(openTimeSeconds * 1000)
    return Date.UTC(opened.getUTCFullYear(), opened.getUTCMonth() + 1, 1) / 1000
  }
  return openTimeSeconds + CONTEXT_FRAME_SECONDS[timeframe]
}

const STOCK_LOGO_DOMAINS: Record<string, string> = {
  GTCO: 'gtco.com',
  ZENITHBANK: 'zenithbank.com',
  UBA: 'ubagroup.com',
  DANGCEM: 'dangotecement.com',
  MTNN: 'mtn.ng',
  SEPLAT: 'seplatenergy.com',
  PRESCO: 'presco-plc.com',
  AAPL: 'apple.com',
  MSFT: 'microsoft.com',
  NVDA: 'nvidia.com',
  AMZN: 'amazon.com',
  GOOGL: 'google.com',
  JPM: 'jpmorganchase.com',
  HSBA: 'hsbc.com',
  SHEL: 'shell.com',
  AZN: 'astrazeneca.com',
  BP: 'bp.com',
  ULVR: 'unilever.com',
  RY: 'rbc.com',
  SHOP: 'shopify.com',
  ENB: 'enbridge.com',
  TD: 'td.com',
  NPN: 'prosus.com',
  AGL: 'angloamerican.com',
  SBK: 'standardbank.com',
  MTN: 'mtn.com',
  RELIANCE: 'ril.com',
  TCS: 'tcs.com',
  HDFCBANK: 'hdfcbank.com',
  INFY: 'infosys.com',
  SAP: 'sap.com',
  SIE: 'siemens.com',
  ALV: 'allianz.com',
  DTE: 'telekom.com',
  CBA: 'commbank.com.au',
  BHP: 'bhp.com',
  CSL: 'csl.com',
  WBC: 'westpac.com.au',
}

const stockLogoDomain = (ticker: unknown): string | null => {
  const symbol = String(ticker || '').toUpperCase().split('.')[0]
  const match = Object.keys(STOCK_LOGO_DOMAINS).sort((a, b) => b.length - a.length).find(prefix => symbol.startsWith(prefix))
  return match ? STOCK_LOGO_DOMAINS[match] : null
}

const stockMarketLabel = (market: unknown, fallback: string): string => {
  if (typeof market === 'string' && market.trim()) return market
  if (market && typeof market === 'object' && 'name' in market) {
    const name = (market as { name?: unknown }).name
    if (typeof name === 'string' && name.trim()) return name
  }
  return fallback
}
type AppTheme = 'light' | 'dark'
type ThemePreference = AppTheme | 'system'

const chartThemeOptions = (theme: AppTheme) => {
  const light = theme === 'light'
  const text = light ? '#536174' : '#aab6c8'
  const grid = light ? '#e8edf3' : '#202936'
  const border = light ? '#dce3ed' : '#283241'
  const crosshair = light ? '#95a2b5' : '#718096'
  return {
    layout: { background: { color: light ? '#ffffff' : '#10151d' }, textColor: text, fontFamily: 'Inter, system-ui, sans-serif' },
    grid: { vertLines: { color: grid }, horzLines: { color: grid } },
    rightPriceScale: { borderColor: border },
    timeScale: { borderColor: border, timeVisible: true, secondsVisible: false },
    crosshair: { vertLine: { color: crosshair }, horzLine: { color: crosshair } },
  }
}
type SetupHistoryEntry = {
  id?: number; key: string; symbol: string; tf: TF; side: string; time: string; candleTime?: string | null;
  entry: number | null; stop_loss: number | null; take_profits: number[]; rr: number[] | null;
  confidence: number | null; trend?: string; reasons: string[]; invalidation?: string; provider?: string;
  trade_type?: string; entry_style?: string; status?: string; outcomeAt?: string | null;
  outcomePrice?: number | null; enteredAt?: string | null; reachedTarget?: number | null; targetsHit?: number[];
  demoExecutionStatus?: string; demoExecutionReason?: string | null; demoExecutionUpdatedAt?: string | null;
};

const mapSetupHistoryItem = (item: any): SetupHistoryEntry => {
  const symbol = String(item.symbol || '').toUpperCase();
  const rawTimeframe = String(item.timeframe || item.tf || '15m').trim()
  // Preserve the case-sensitive monthly key: 1M is monthly, while 1m is one minute.
  const timeframe = (rawTimeframe === '1M' ? '1M' : rawTimeframe.toLowerCase()) as TF;
  const side = String(item.side || '').toUpperCase();
  const candleTime = item.signal_time || item.candleTime || item.time || '';
  return {
    id: item.id != null && item.id !== '' && Number.isSafeInteger(Number(item.id)) ? Number(item.id) : undefined,
    key: `${symbol}:${timeframe}:${side}:${candleTime}`,
    symbol, tf: timeframe, side,
    time: item.detected_at || item.time || candleTime,
    candleTime: candleTime || null,
    entry: typeof item.entry === 'number' && Number.isFinite(item.entry) ? item.entry : null,
    stop_loss: typeof item.stop_loss === 'number' && Number.isFinite(item.stop_loss) ? item.stop_loss : null,
    take_profits: Array.isArray(item.take_profits) ? item.take_profits.map(Number).filter(Number.isFinite) : [],
    rr: Array.isArray(item.rr) ? item.rr.map(Number).filter(Number.isFinite) : null,
    confidence: typeof item.confidence === 'number' ? item.confidence : null,
    trend: item.trend,
    reasons: Array.isArray(item.reasons) ? item.reasons : [],
    invalidation: item.invalidation,
    provider: item.provider,
    trade_type: typeof item.trade_type === 'string' ? item.trade_type : 'TECHNICAL TRADE',
    entry_style: typeof item.entry_style === 'string' ? item.entry_style : 'STANDARD',
    status: typeof item.status === 'string' ? item.status : 'DETECTED',
    outcomeAt: item.outcome_at || item.outcomeAt || null,
    outcomePrice: typeof item.outcome_price === 'number' ? item.outcome_price : (typeof item.outcomePrice === 'number' ? item.outcomePrice : null),
    enteredAt: item.entered_at || item.enteredAt || null,
    reachedTarget: typeof item.reached_target === 'number' ? item.reached_target : (typeof item.reachedTarget === 'number' ? item.reachedTarget : null),
    targetsHit: Array.isArray(item.targets_hit) ? item.targets_hit.map(Number).filter(Number.isInteger) : (Array.isArray(item.targetsHit) ? item.targetsHit.map(Number).filter(Number.isInteger) : []),
    demoExecutionStatus: typeof item.demo_execution_status === 'string' ? item.demo_execution_status : 'NOT_EVALUATED',
    demoExecutionReason: typeof item.demo_execution_reason === 'string' ? item.demo_execution_reason : null,
    demoExecutionUpdatedAt: item.demo_execution_updated_at || null,
  };
};

const mergeSetupHistory = (server: SetupHistoryEntry[], local: SetupHistoryEntry[]): SetupHistoryEntry[] => {
  const merged = new Map<string, SetupHistoryEntry>();
  local.forEach(item => merged.set(item.key, item));
  // The server copy wins for records already shared; local-only records remain
  // visible until the user backs them up to the central history store.
  server.forEach(item => merged.set(item.key, item));
  return Array.from(merged.values()).sort((a, b) => new Date(b.time).getTime() - new Date(a.time).getTime());
};

const fetchCompleteServerHistory = async (): Promise<SetupHistoryEntry[]> => {
  const records = await listLocalSetupHistory();
  return records.map(mapSetupHistoryItem).sort((a, b) => new Date(b.time).getTime() - new Date(a.time).getTime());
};

const fetchCompleteServerTradeHistory = async (): Promise<any[]> => listLocalTradeHistory();

type Symbol = 'XAUUSD' | 'BTCUSD' | 'EURUSD' | 'GBPUSD' | 'USDJPY' | 'AUDUSD' | 'USDCAD' | 'USDCHF' | 'NZDUSD' | 'USDNGN' | 'EURGBP'
type Candle = CandlestickData<Time> & { volume?: number; closed?: boolean }
type ZoneMarketContext = {
  side: string;
  status: 'IN_ZONE' | 'NEAR_ZONE' | 'DISTANT' | 'NO_CONFIRMED_ZONE' | 'WEAK_ZONE';
  nearest_zone: {
    lower: number; upper: number; midpoint: number; pivot_count: number;
    touch_count: number; strength_score: number; last_seen: number;
    last_reaction: number | null; zone_status?: string; freshness?: string;
  } | null;
  distance_atr: number | null;
  evidence_label?: string;
}
type TimeframeCandidate = {
  timeframe: TF;
  status: string;
  setup_state?: string;
  candidate_side?: 'BUY' | 'SELL' | null;
  supply_demand_context?: ZoneMarketContext | null;
  support_resistance_context?: ZoneMarketContext | null;
  zone_reaction_evidence?: { confirmed?: boolean; reason?: string; rejection_confirmed?: boolean; sweep_reclaim_confirmed?: boolean } | null;
  pending_conditions?: string[];
  reasons?: string[];
  signal_time?: string | null;
  trend?: string;
  higher_timeframe_trend?: string;
  is_confirmed?: boolean;
  quality_score?: number;
}
type SetupCapacity = { maximum_per_instrument?: number; active_count?: number; available_slots?: number; blocked?: boolean; scope?: string }
type Signal = { status: string; side: string; timeframe?: TF; trigger_timeframe?: TF; trade_timeframe?: TF; setup_state?: 'FORMING' | 'DEVELOPING' | 'WATCHING' | 'INVALIDATED' | 'CONFIRMED'; candidate_currently_valid?: boolean; candidate_side?: 'BUY' | 'SELL' | null; pending_conditions?: string[]; signal_fresh?: boolean; signal_age_seconds?: number | null; entry: number | null; stop_loss: number | null; take_profits: number[]; rr: number[] | null; confidence: number | null; confidence_label?: string; reasons: string[]; invalidation: string; signal_time: string | null; trend: string; trade_type?: string; entry_style?: string; supply_demand_context?: ZoneMarketContext | null; support_resistance_context?: ZoneMarketContext | null; zone_reaction_evidence?: TimeframeCandidate['zone_reaction_evidence']; news_context?: {title?: string; url?: string; source?: string; published_at?: string; impact?: string; minutes_before_signal?: number; causality_confirmed?: boolean} | null; news_context_status?: string; news_context_note?: string }
type MarketIntelligence = { state: string; headline: string; message: string; action: string; technical_reason?: string | null };
type LiquidityPool = { side: string; lower: number; upper: number; level: number; pivot_count: number; pool_type: string; distance: number }
type LiquidityDeliveryResearch = {
  symbol?: string; model: string; label: string; status: string; side: 'BUY' | 'SELL' | null;
  analysis_time?: string; signal_time?: string; reference_price?: number; price_basis?: string; quote_status?: string;
  research_only: boolean; execution_enabled: boolean;
  timeframe_alignment?: Record<string, {trend: string; status: string; candles?: number; required_candles?: number}>; data_coverage?: {minimum_candles_per_timeframe?: number; available_timeframes?: string[]; usable_timeframes?: string[]; missing_timeframes?: string[]; candle_counts?: Record<string, number>}; reference_timeframe?: string | null;
  primary_dol?: LiquidityPool | null; secondary_dol?: LiquidityPool | null;
  additional_dol_pools?: LiquidityPool[];
  poi?: {type: string; source_timeframe: string; lower: number; upper: number; strength_score: number; distance_atr: number; method_note?: string} | null;
  confirmation?: {confirmed: boolean; poi_revisited?: boolean; trigger?: string | null; reason: string} | null;
  entry: number | null; stop_loss: number | null; take_profits: number[]; rr: number[];
  reasons: string[]; pending_conditions: string[]; method_note?: string;
}
type LiquidityDeliverySnapshot = { data: LiquidityDeliveryResearch; saved_at: string }
type Market = { symbol: string; provider_symbol?: string; provider?: string; provider_note?: string; quote_status?: 'LIVE' | 'STALE' | 'OFFLINE' | 'SNAPSHOT'; status: 'LIVE' | 'STALE' | 'PARTIAL' | 'OFFLINE' | 'MARKET_CLOSED'; market_status?: 'OPEN' | 'MARKET_CLOSED' | 'OFFLINE'; context_trend?: string; context_status?: string; market_phase?: string | null; next_open_at?: string | null; schedule_timezone?: string | null; schedule_source?: string | null; price: number | null; bid: number | null; ask: number | null; spread: number | null; digits?: number; updated_at: string | null; timeframe: TF; candles: Candle[]; signal: Signal; timeframe_candidates?: TimeframeCandidate[]; developing_zone_opportunities?: TimeframeCandidate[]; setup_capacity?: SetupCapacity; market_intelligence?: MarketIntelligence; liquidity_delivery?: LiquidityDeliveryResearch }
type MarketSessionSnapshot = { symbol: Symbol; market_status: 'OPEN' | 'MARKET_CLOSED'; market_phase?: string | null; next_open_at?: string | null; schedule_timezone?: string | null; schedule_source?: string | null }
const emptySignal: Signal = { status: 'NO SETUP', side: 'NO SETUP', entry: null, stop_loss: null, take_profits: [], rr: null, confidence: null, reasons: ['Waiting for market data.'], invalidation: 'No active setup.', signal_time: null, trend: 'UNKNOWN' }
const decodeHtmlEntities = (value: string) => { const node = document.createElement('textarea'); let decoded = value; for (let i = 0; i < 2; i++) { node.innerHTML = decoded; if (node.value === decoded) break; decoded = node.value } return decoded }
const fmt = (n: number | null | undefined, digits = 2) => n == null || !Number.isFinite(n) ? '—' : n.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
const targetProgressLabel = (item: { status?: string; reachedTarget?: number | null; targetsHit?: number[] }) => {
  const status = String(item.status || '').toUpperCase()
  if (status === 'SL_HIT') return 'SL HIT'
  const statusMatch = status.match(/^TP([1-4])_HIT$/)
  if (statusMatch) return `TP${statusMatch[1]} HIT`
  const hitFromList = (item.targetsHit || []).filter(Number.isInteger).reduce((highest, index) => Math.max(highest, index + 1), 0)
  const highestHit = Math.max(hitFromList, Number(item.reachedTarget || 0))
  if (highestHit > 0) return `TP${Math.min(4, highestHit)} HIT`
  return status === 'DETECTED' ? 'WAITING ENTRY' : status.replace('_',' ')
}
const historyProgressLabel = (item: { status?: string; reachedTarget?: number | null; targetsHit?: number[] }) => targetProgressLabel(item)
const priceDigitsFor = (symbol: string) => symbol === 'XAUUSD' || symbol === 'BTCUSD' ? 2 : symbol === 'USDJPY' ? 3 : symbol === 'USDNGN' ? 2 : 5
const dateFmt = (s: string | null) => s && !Number.isNaN(new Date(s).getTime()) ? new Intl.DateTimeFormat('en-NG', { timeZone: 'Africa/Lagos', year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: true }).format(new Date(s)) + ' WAT' : '—'
const lagosDayKey = (value: string | Date) => {
  const date = value instanceof Date ? value : new Date(value)
  if (!Number.isFinite(date.getTime())) return ''
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: 'Africa/Lagos', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(date)
  const part = (type: string) => parts.find(item => item.type === type)?.value || ''
  return `${part('year')}-${part('month')}-${part('day')}`
}

function useQuoteAgeClock() {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    let timer: number | undefined
    const start = () => { if (document.visibilityState !== 'visible' || timer !== undefined) return; setNow(Date.now()); timer = window.setInterval(() => setNow(Date.now()), 1000) }
    const stop = () => { if (timer !== undefined) { window.clearInterval(timer); timer = undefined } }
    const onVisibilityChange = () => { if (document.visibilityState === 'visible') start(); else stop() }
    document.addEventListener('visibilitychange', onVisibilityChange)
    start()
    return () => { stop(); document.removeEventListener('visibilitychange', onVisibilityChange) }
  }, [])
  return now
}

const chartCacheKey = (symbol: string, timeframe: TF) => `tradesight-chart:${symbol}:${timeframe}`
const quoteCacheKey = (symbol: Symbol) => `tradesight-last-quote:${symbol}`
type CachedQuote = { price: number; updated_at: string | null; provider?: string | null; bid?: number | null; ask?: number | null; spread?: number | null; digits?: number }
type SharedProviderQuote = {
  status: 'LIVE' | 'OFFLINE' | 'MARKET_CLOSED' | 'UNKNOWN';
  price: number | null;
  bid: number | null;
  ask: number | null;
  spread: number | null;
  digits?: number;
  updated_at: string | null;
  provider: string | null;
  quote_age_seconds?: number | null;
};
const readCachedQuote = (marketSymbol: Symbol): CachedQuote | null => {
  const candidates: CachedQuote[] = []
  const addCandidate = (value: any) => {
    if (!value || typeof value.price !== 'number' || !Number.isFinite(value.price) || value.price <= 0) return
    candidates.push({
      price: value.price,
      bid: typeof value.bid === 'number' && Number.isFinite(value.bid) ? value.bid : null,
      ask: typeof value.ask === 'number' && Number.isFinite(value.ask) ? value.ask : null,
      spread: typeof value.spread === 'number' && Number.isFinite(value.spread) ? value.spread : null,
      digits: typeof value.digits === 'number' && Number.isFinite(value.digits) ? value.digits : undefined,
      updated_at: typeof value.updated_at === 'string' && Number.isFinite(Date.parse(value.updated_at)) ? value.updated_at : null,
      provider: typeof value.provider === 'string' ? value.provider : null,
    })
  }
  try { addCandidate(JSON.parse(window.localStorage.getItem(quoteCacheKey(marketSymbol)) || 'null')) } catch {}
  // Older builds also stored the last price inside timeframe forecast snapshots.
  for (const tf of ['1M', '1w', '1d', '4h', '2h', '1h', '45m', '30m', '15m', '5m', '1m'] as TF[]) {
    try { addCandidate(JSON.parse(window.localStorage.getItem(`${marketSymbol}:${tf}:forecastSnapshot`) || 'null')) } catch {}
  }
  candidates.sort((a, b) => {
    const aTime = a.updated_at ? Date.parse(a.updated_at) : Number.NEGATIVE_INFINITY
    const bTime = b.updated_at ? Date.parse(b.updated_at) : Number.NEGATIVE_INFINITY
    return bTime - aTime
  })
  return candidates[0] || null
}

const readCachedSharedProviderQuotes = (): Partial<Record<Symbol, SharedProviderQuote>> => {
  const symbols: Symbol[] = ['XAUUSD','BTCUSD','EURUSD','GBPUSD','USDJPY','AUDUSD','USDCAD','USDCHF','NZDUSD','USDNGN','EURGBP']
  const quotes: Partial<Record<Symbol, SharedProviderQuote>> = {}
  for (const marketSymbol of symbols) {
    const cached = readCachedQuote(marketSymbol)
    if (!cached) continue
    const stamp = cached.updated_at ? Date.parse(cached.updated_at) : Number.NaN
    quotes[marketSymbol] = {
      status: 'OFFLINE',
      price: cached.price,
      bid: cached.bid ?? null,
      ask: cached.ask ?? null,
      spread: cached.spread ?? null,
      digits: cached.digits,
      updated_at: cached.updated_at || null,
      provider: cached.provider || null,
      quote_age_seconds: Number.isFinite(stamp) ? Math.max(0, Math.floor((Date.now() - stamp) / 1000)) : null,
    }
  }
  return quotes
}

const getLastValidSpread = (marketSymbol: Symbol, ...candidates: unknown[]): number | null => {
  const valid = candidates.find((value): value is number =>
    typeof value === 'number' && Number.isFinite(value) && value >= 0
  )
  if (typeof valid === 'number') return valid
  const cached = readCachedQuote(marketSymbol)?.spread
  return typeof cached === 'number' && Number.isFinite(cached) && cached >= 0 ? cached : null
}

// Shared snapshots restore previously fetched data immediately. Cached provider data
// is always marked OFFLINE so an old quote can never be mistaken for a live quote.
const readAppCache = <T,>(key: string, fallback: T): T => {
  try {
    const raw = window.localStorage.getItem(key)
    return raw == null ? fallback : JSON.parse(raw) as T
  } catch { return fallback }
}
const writeAppCache = (key: string, value: unknown) => {
  try { window.localStorage.setItem(key, JSON.stringify(value)) } catch { /* Storage quota/private mode must not break the app. */ }
}
const readCachedMarkets = (marketSymbol: Symbol): Partial<Record<TF, Market>> => {
  const result: Partial<Record<TF, Market>> = {}
  const quote = readCachedQuote(marketSymbol)
  for (const tf of ['1M', '1w', '1d', '4h', '2h', '1h', '45m', '30m', '15m', '5m', '1m'] as TF[]) {
    try {
      const snapshot = readAppCache<Market | null>(`${marketSymbol}:${tf}:forecastSnapshot`, null)
      const chart = readAppCache<{ candles?: Candle[]; updated_at?: string | null; provider?: string | null } | null>(chartCacheKey(marketSymbol, tf), null)
      if (snapshot && typeof snapshot === 'object') {
        result[tf] = {
          ...snapshot, status: 'OFFLINE',
          price: quote?.price ?? snapshot.price,
          bid: quote?.bid ?? snapshot.bid,
          ask: quote?.ask ?? snapshot.ask,
          spread: quote?.spread ?? snapshot.spread,
          digits: quote?.digits ?? snapshot.digits,
          updated_at: quote?.updated_at || snapshot.updated_at || chart?.updated_at || null,
          candles: chart?.candles?.length ? chart.candles : snapshot.candles || [],
          signal: { ...(snapshot.signal || emptySignal), signal_fresh: false, reasons: ['Restored last saved market analysis; waiting for provider data.', ...(snapshot.signal?.reasons || [])] },
        }
      } else if (chart?.candles?.length) {
        result[tf] = {
          symbol: marketSymbol, status: 'OFFLINE', quote_status: 'OFFLINE', price: quote?.price ?? null,
          bid: quote?.bid ?? null, ask: quote?.ask ?? null, spread: quote?.spread ?? null,
          updated_at: quote?.updated_at || chart.updated_at || null,
          timeframe: tf, candles: chart.candles,
          signal: { ...emptySignal, signal_fresh: false, reasons: ['Restored last saved chart; waiting for provider data.'] },
          provider: quote?.provider || chart.provider || undefined,
        }
      } else if (quote) {
        // A quote cache is sufficient to keep the instrument's last confirmed
        // price visible even when there is no saved candle/forecast snapshot.
        result[tf] = {
          symbol: marketSymbol, status: 'OFFLINE', quote_status: 'OFFLINE',
          price: quote.price, bid: quote.bid ?? null, ask: quote.ask ?? null,
          spread: quote.spread ?? null, digits: quote.digits,
          updated_at: quote.updated_at || null, provider: quote.provider || undefined,
          timeframe: tf, candles: [],
          signal: { ...emptySignal, signal_fresh: false, reasons: ['Waiting for a fresh market update.'] },
        }
      }
    } catch { /* One invalid timeframe cache must not block other cached data. */ }
  }
  return result
}

type FundamentalItem = { id: string; title: string; summary: string; url: string; source: string; language?: string; image_url?: string | null; source_image_url?: string | null; published_at: string | null; assets: string[]; impact: string; interpretation: string; country?: string; income_relevance?: string }
type NewsTranslation = { title: string; summary: string; source_language: string }
type AfricaFeedHealth = { country: string; configured_feed_count: number; live_feed_count: number; empty_feed_count: number; offline_feed_count: number; recent_headline_count: number }
type OpportunityItem = { id: string; title: string; summary: string; url: string; source: string; image_url?: string | null; source_image_url?: string | null; published_at: string | null; category: 'TECH' | 'WEB' | 'AI' | 'JOBS'; eligibility?: string | null; interpretation: string }

function PriceChart({ data, digits, theme, livePrice = null, livePriceState = 'LIVE', livePriceProvider, candleProvider }: { data: Candle[]; digits: number; theme: AppTheme; livePrice?: number | null; livePriceState?: 'LIVE' | 'STALE'; livePriceProvider?: string | null; candleProvider?: string | null }) {
  const host = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const seriesRef = useRef<any>(null)
  const livePriceLineRef = useRef<any>(null)
  const hasFitContent = useRef(false)
  useEffect(() => {
    if (!host.current) return
    hasFitContent.current = false
    const palette = chartThemeOptions(theme)
    const chart = createChart(host.current, {
      autoSize: true,
      ...palette,
      rightPriceScale: { ...palette.rightPriceScale, entireTextOnly: true },
      localization: { priceFormatter: (price: number) => price.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits }) },
    })
    const series = chart.addSeries(CandlestickSeries, { upColor: '#27d6a0', downColor: '#ff647c', borderVisible: false, wickUpColor: '#27d6a0', wickDownColor: '#ff647c', priceFormat: { type: 'price', precision: digits, minMove: 1 / (10 ** digits) } })
    chartRef.current = chart
    seriesRef.current = series
    return () => { chart.remove(); chartRef.current = null; seriesRef.current = null; livePriceLineRef.current = null }
  }, [digits])
  useEffect(() => {
    chartRef.current?.applyOptions(chartThemeOptions(theme))
  }, [theme])
  useEffect(() => {
    if (!seriesRef.current) return
    const valid = data.filter(d => Number.isFinite(Number(d.time)) && [d.open, d.high, d.low, d.close].every(Number.isFinite))
    if (valid.length) { seriesRef.current.setData(valid); if (!hasFitContent.current) { chartRef.current?.timeScale().fitContent(); hasFitContent.current = true } }
  }, [data])
  useEffect(() => {
    const series = seriesRef.current
    if (!series) return
    if (livePriceLineRef.current) {
      series.removePriceLine(livePriceLineRef.current)
      livePriceLineRef.current = null
    }
    // Keep the chart's latest-price marker on the same provider as its candles.
    if (livePrice == null || !Number.isFinite(livePrice) || livePrice <= 0) return
    if (!livePriceProvider || !candleProvider || livePriceProvider !== candleProvider) return
    livePriceLineRef.current = series.createPriceLine({
      price: livePrice,
      color: livePriceState === 'LIVE' ? (theme === 'light' ? '#1d4ed8' : '#60a5fa') : '#a3a9bc',
      lineWidth: 1,
      lineStyle: 2,
      axisLabelVisible: true,
      title: livePriceState === 'LIVE' ? 'PRICE' : 'LAST PRICE',
    })
    return () => {
      if (livePriceLineRef.current) {
        series.removePriceLine(livePriceLineRef.current)
        livePriceLineRef.current = null
      }
    }
  }, [livePrice, livePriceState, livePriceProvider, candleProvider, data, theme])

  return <div className="chart" ref={host} aria-label="Candlestick chart" />
}

function trendDirectionLabel(value: unknown): 'BULLISH' | 'BEARISH' | 'RANGE' {
  const trend = String(value ?? '').trim().toUpperCase()
  return trend === 'BULLISH' || trend === 'BEARISH' ? trend : 'RANGE'
}

function marketTrendLabel(market: any): 'BULLISH' | 'BEARISH' | 'RANGE' | '—' {
  const raw = String(market?.context_trend ?? market?.signal?.trend ?? 'UNKNOWN').trim().toUpperCase();
  return raw === 'BULLISH' || raw === 'BEARISH' || raw === 'RANGE' ? raw : '—';
}

function trendToneClass(value: unknown): 'bullish' | 'bearish' | 'neutral' {
  const trend = trendDirectionLabel(value)
  return trend === 'BULLISH' ? 'bullish' : trend === 'BEARISH' ? 'bearish' : 'neutral'
}

function SignalCard({
  signal, digits, symbol, signalTimeframe, timeframeCandidates = [], developingZoneOpportunities, setupCapacity,
}: {
  signal: Signal;
  digits: number;
  symbol: string;
  signalTimeframe: TF | null;
  timeframeCandidates?: TimeframeCandidate[];
  developingZoneOpportunities?: TimeframeCandidate[];
  setupCapacity?: SetupCapacity;
}) {
  const priceDigits = digits
  const signalFresh = signal.signal_fresh !== false
  const isTrade = signalFresh && (signal.status === 'BUY' || signal.status === 'SELL')
  const displayStatus = isTrade ? signal.status : 'NO SETUP'
  const timeframeLabel = signalTimeframe
    ? formatTimeframeLabel(signalTimeframe) + ' SETUP' + (signal.trigger_timeframe && signal.trigger_timeframe !== signalTimeframe ? ' · TRIGGER ' + formatTimeframeLabel(signal.trigger_timeframe) : '')
    : 'ALL EXECUTION TIMEFRAMES'
  const developing = developingZoneOpportunities !== undefined
    ? developingZoneOpportunities.slice(0, 3)
    : timeframeCandidates.filter(item =>
      !item.is_confirmed && item.candidate_side && (
        item.setup_state === 'WATCHING' || item.setup_state === 'DEVELOPING' || item.setup_state === 'FORMING'
      ),
    ).slice(0, 3)
  const zoneLabel = (context?: ZoneMarketContext | null) =>
    context?.side?.toUpperCase() === 'DEMAND' || context?.side?.toUpperCase() === 'DEMAND_SUPPORT'
      ? 'DEMAND / SUPPORT'
      : context?.side?.toUpperCase() === 'SUPPLY' || context?.side?.toUpperCase() === 'SUPPLY_RESISTANCE'
        ? 'SUPPLY / RESISTANCE' : 'ZONE'
  const zoneRange = (context?: ZoneMarketContext | null) => {
    const zone = context?.nearest_zone
    return zone ? fmt(zone.lower, priceDigits) + ' – ' + fmt(zone.upper, priceDigits) : 'Zone not yet mapped'
  }
  return <section className="panel signal-panel">
    <div className="panel-head"><div><p className="eyebrow">LATEST SETUP</p><h2>Signal</h2><p className="signal-market">{symbol} · {timeframeLabel}</p></div><div style={{display:'flex',gap:8,alignItems:'center',flexWrap:'wrap',justifyContent:'flex-end'}}>{isTrade && <><span className="signal-badge none">{signal.trade_type || 'TECHNICAL TRADE'}</span>{signal.entry_style === 'SNIPER' && <span className="signal-badge buy">SNIPER ENTRY</span>}</>}<span className={'signal-badge ' + (isTrade ? signal.status.toLowerCase() : 'none')}>{displayStatus}</span></div></div>
    {isTrade ? <div className="signal-levels">
      <div><span>ENTRY</span><b>{fmt(signal.entry, priceDigits)}</b></div><div><span>STOP LOSS</span><b className="red">{fmt(signal.stop_loss, priceDigits)}</b></div>
      {signal.take_profits.map((tp, i) => <div key={i}><span>TP{i + 1} · 1:{signal.rr?.[i] ?? i + 1}</span><b className="green">{fmt(tp, priceDigits)}</b></div>)}
    </div> : <div className="no-setup"><b>NO CONFIRMED SETUP</b></div>}
    {isTrade && signal.supply_demand_context?.nearest_zone && <div className="v1-zone-summary">
      <span>{zoneLabel(signal.supply_demand_context)} · CONFIRMED LOCATION</span>
      <b>{zoneRange(signal.supply_demand_context)}</b>
      <small>Strength {signal.supply_demand_context.nearest_zone.strength_score}/100 · {signal.supply_demand_context.distance_atr ?? '—'} ATR away</small>
    </div>}
    {!isTrade && developing.length > 0 && <div className="v1-zone-candidates">
      <div className="v1-zone-candidates-heading"><b>DEVELOPING ZONE OPPORTUNITIES</b><span>{developing.length}/3 strongest zones</span></div>
      {developing.map(item => {
        const context = item.supply_demand_context || item.support_resistance_context
        const side = item.candidate_side!
        return <div className={'v1-zone-candidate ' + side.toLowerCase()} key={item.timeframe}>
          <div className="v1-zone-candidate-head">
            <b>{formatTimeframeLabel(item.timeframe)} · {side}</b>
            <span>{(item.setup_state || 'WATCHING').replace(/_/g, ' ')}</span>
          </div>
          <strong>{zoneLabel(context)} · {zoneRange(context)}</strong>
          {context?.nearest_zone && <small>Strength {context.nearest_zone.strength_score}/100 · {context.distance_atr ?? '—'} ATR away</small>}
          {(item.pending_conditions || []).slice(0, 2).map((pending, index) =>
            <p key={index}>{pending}</p>
          )}
        </div>
      })}
    </div>}
    <details className="v1-timeframe-scan-details">
      <summary>11 timeframe zone scan</summary>
      <div className="v1-timeframe-scan-list">
        {timeframeCandidates.map(item => {
          const context = item.supply_demand_context || item.support_resistance_context
          const side = item.candidate_side || (item.status === 'BUY' || item.status === 'SELL' ? item.status : null)
          return <div key={item.timeframe} className="v1-timeframe-scan-item">
            <div><b>{formatTimeframeLabel(item.timeframe)}</b><span className={side === 'BUY' ? 'bullish' : side === 'SELL' ? 'bearish' : 'neutral'}>{side ? side + ' · ' + (item.setup_state || (item.is_confirmed ? 'CONFIRMED' : 'WATCHING')) : 'NO ZONE CANDIDATE'}</span></div>
            {context?.nearest_zone
              ? <small>{zoneLabel(context)} · {zoneRange(context)} · {context.nearest_zone.strength_score}/100</small>
              : <small>{(item.pending_conditions || item.reasons || ['Waiting for an active zone.'])[0]}</small>}
          </div>
        })}
        {timeframeCandidates.length === 0 && <p>Waiting for all timeframe zone scans.</p>}
      </div>
    </details>
    <div className="signal-meta">{isTrade
      ? <span>Trend: <b className={trendToneClass(signal.trend)}>{trendDirectionLabel(signal.trend)}</b></span>
      : <span>Scan scope: <b>all 11 chart and setup timeframes · zone-first</b></span>}
      {setupCapacity && <span>Active setups: <b>{setupCapacity.active_count ?? 0}/{setupCapacity.maximum_per_instrument ?? 2} for {symbol}</b></span>}
    </div>
  </section>
}

function PipCalculator({ symbol }: { symbol: Symbol }) {
  const [direction, setDirection] = useState<'BUY' | 'SELL'>('BUY')
  const [entry, setEntry] = useState('4000')
  const [stop, setStop] = useState('3990')
  const [target, setTarget] = useState('4020')
  const [pipSize, setPipSize] = useState('0.01')
  useEffect(() => {
    if (symbol === 'XAUUSD') { setEntry('4000'); setStop('3990'); setTarget('4020'); setPipSize('0.01') }
    else if (symbol === 'EURUSD') { setEntry('1.08000'); setStop('1.07800'); setTarget('1.08400'); setPipSize('0.0001') }
    else if (symbol === 'GBPUSD') { setEntry('1.27000'); setStop('1.26700'); setTarget('1.27600'); setPipSize('0.0001') }
    else { setEntry('100000'); setStop('99000'); setTarget('102000'); setPipSize('1') }
  }, [symbol])
  const result = useMemo(() => {
    const e = Number(entry), sl = Number(stop), tp = Number(target), pip = Number(pipSize)
    if (![e, sl, tp, pip].every(Number.isFinite) || e <= 0 || sl <= 0 || tp <= 0 || pip <= 0) return { error: 'Enter positive prices and a valid pip size.' }
    const risk = direction === 'BUY' ? e - sl : sl - e
    const reward = direction === 'BUY' ? tp - e : e - tp
    if (risk <= 0 || reward <= 0) return { error: direction === 'BUY' ? 'For a BUY, stop-loss must be below entry and take-profit above entry.' : 'For a SELL, stop-loss must be above entry and take-profit below entry.' }
    return { stopPips: risk / pip, targetPips: reward / pip, rr: reward / risk, error: '' }
  }, [direction, entry, stop, target, pipSize])
  return <section className="panel pip-panel">
    <div className="panel-head"><div><p className="eyebrow">TRADE PLANNING TOOL</p><h2>Pip Calculator</h2><p className="muted">{symbol} · Price-distance calculator</p></div><span className="history-count">MANUAL INPUT</span></div>
    <div className="pip-direction"><button className={direction === 'BUY' ? 'selected buy' : ''} onClick={() => setDirection('BUY')}>BUY</button><button className={direction === 'SELL' ? 'selected sell' : ''} onClick={() => setDirection('SELL')}>SELL</button></div>
    <div className="pip-fields">
      <label>Entry price<input inputMode="decimal" value={entry} onChange={e => setEntry(e.target.value)} /></label>
      <label>Stop-loss price<input inputMode="decimal" value={stop} onChange={e => setStop(e.target.value)} /></label>
      <label>Take-profit price<input inputMode="decimal" value={target} onChange={e => setTarget(e.target.value)} /></label>
      <label>Pip size<input inputMode="decimal" value={pipSize} onChange={e => setPipSize(e.target.value)} /><small>Confirm your broker's pip convention.</small></label>
    </div>
    {result.error ? <div className="pip-error">{result.error}</div> : <div className="pip-results">
      <article><span>STOP-LOSS DISTANCE</span><strong>{fmt(result.stopPips, 1)} pips</strong></article>
      <article><span>TAKE-PROFIT DISTANCE</span><strong>{fmt(result.targetPips, 1)} pips</strong></article>
      <article><span>RISK : REWARD</span><strong>1 : {fmt(result.rr, 2)}</strong></article>
    </div>}
    <p className="score-note">Price distance only · Check your broker pip size.</p>
  </section>}

function PositionSizer({ symbol }: { symbol: Symbol }) {
  const [side, setSide] = useState<'BUY' | 'SELL'>('BUY')
  const [balance, setBalance] = useState('100000')
  const [currency, setCurrency] = useState<'NGN' | 'USD'>('NGN')
  const [riskPct, setRiskPct] = useState('1')
  const [leverage, setLeverage] = useState('200')
  const [entry, setEntry] = useState('4200')
  const [stop, setStop] = useState('4195')
  const [contractSize, setContractSize] = useState('100')
  const [conversion, setConversion] = useState('')
  const [volumeStep, setVolumeStep] = useState('0.01')
  const [minVolume, setMinVolume] = useState('0.01')
  const [maxVolume, setMaxVolume] = useState('1000')
  const [marginPerLot, setMarginPerLot] = useState('398.52')
  const [result, setResult] = useState<any>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (symbol === 'XAUUSD') { setEntry('4200'); setStop('4195'); setContractSize('100'); setVolumeStep('0.01'); setMinVolume('0.01'); setMarginPerLot('398.52'); setLeverage('200'); setMaxVolume('1000') }
    else { setEntry('100000'); setStop('99000'); setContractSize('1'); setMarginPerLot('234.54'); setLeverage('1'); setMaxVolume('1000') }
    setResult(null)
  }, [symbol])

  const calculate = async () => {
    setBusy(true); setError(''); setResult(null)
    try {
      const rate = currency === 'USD' ? 1 : Number(conversion)
      if (!Number.isFinite(rate) || rate <= 0) throw new Error('Enter the current broker USD-to-NGN conversion rate.')
      const response = await fetch(API + '/api/v1/risk/position-size', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          symbol, side, balance: Number(balance), risk_pct: Number(riskPct),
          entry: Number(entry), stop_loss: Number(stop), leverage: Number(leverage),
          contract_size: Number(contractSize), quote_to_account_rate: rate,
          volume_step: Number(volumeStep), min_volume: Number(minVolume), max_volume: Number(maxVolume),
          margin_per_lot_quote: marginPerLot ? Number(marginPerLot) : null,
        }),
      })
      const json = await response.json()
      if (!response.ok) throw new Error(json.detail || 'Position sizing request failed.')
      setResult(json)
    } catch (e) { setError(e instanceof Error ? e.message : 'Unable to calculate position size.') }
    finally { setBusy(false) }
  }

  const money = (value: number) => (currency === 'NGN' ? '₦' : '$') + Number(value).toLocaleString('en-US', { maximumFractionDigits: 2 })
  if (symbol !== 'XAUUSD') return null
  return <section className="panel pip-panel">
    <div className="panel-head"><div><p className="eyebrow">RISK MANAGEMENT</p><h2>Position Size Calculator</h2><p className="muted">{symbol} · Exness broker profile</p></div><span className="history-count">BROKER SPECS</span></div>
    {symbol === 'XAUUSD' && <div className="spec-chips"><span>NGN</span><span>₦100K reference balance</span><span>1:200</span><span>1% risk</span><details><summary>Broker specs</summary><p>Exness XAUUSD · Contract 100 · 2 digits · Margin XAU · Profit USD · Min lot 0.01 · Step 0.01 · Max 1,000.</p></details></div>}
    <div className="pip-direction"><button className={side === 'BUY' ? 'selected buy' : ''} onClick={() => setSide('BUY')}>BUY</button><button className={side === 'SELL' ? 'selected sell' : ''} onClick={() => setSide('SELL')}>SELL</button></div>
    <div className="pip-fields">
      <label>Account balance<input inputMode="decimal" value={balance} onChange={e => setBalance(e.target.value)} /></label>
      <label>Account currency<select value={currency} onChange={e => { setCurrency(e.target.value as 'NGN' | 'USD'); setResult(null) }}><option value="NGN">NGN · Naira</option><option value="USD">USD · US dollar</option></select></label>
      <label>Risk per trade (%)<input inputMode="decimal" value={riskPct} onChange={e => setRiskPct(e.target.value)} /><small>Default: 1%. Maximum allowed: 5%.</small></label>
      <label>Leverage<input inputMode="numeric" value={leverage} onChange={e => setLeverage(e.target.value)} /></label>
      <label>Entry price<input inputMode="decimal" value={entry} onChange={e => setEntry(e.target.value)} /></label>
      <label>Stop-loss price<input inputMode="decimal" value={stop} onChange={e => setStop(e.target.value)} /></label>
      <label>Contract size<input inputMode="decimal" value={contractSize} onChange={e => setContractSize(e.target.value)} /></label>
      {currency === 'NGN' && <label>Broker USD/NGN conversion rate<input inputMode="decimal" placeholder="Enter current broker rate" value={conversion} onChange={e => setConversion(e.target.value)} /><small>Required for Naira accounts. Enter the broker's current conversion rate.</small></label>}
      <label>Minimum lot<input inputMode="decimal" value={minVolume} onChange={e => setMinVolume(e.target.value)} /></label>
      <label>Volume step<input inputMode="decimal" value={volumeStep} onChange={e => setVolumeStep(e.target.value)} /></label>
      <label>Maximum lot<input inputMode="decimal" value={maxVolume} onChange={e => setMaxVolume(e.target.value)} /></label>
      <label>Margin per 1.00 lot (USD)<input inputMode="decimal" value={marginPerLot} onChange={e => setMarginPerLot(e.target.value)} /><small>Broker margin reference: {symbol === 'XAUUSD' ? '$398.52 buy / $398.48 sell' : '$234.54 buy / $234.36 sell'}. Indicative only; margin changes.</small></label>
    </div>    <button className="refresh" onClick={() => void calculate()} disabled={busy}>{busy ? 'Calculating…' : 'Calculate safe lot size'}</button>
    {error && <div className="pip-error">{error}</div>}
    {result && <div className="pip-results">
      {result.status === 'OK' ? <>
        <article><span>RECOMMENDED LOT</span><strong>{result.recommended_lot}</strong></article>
        <article><span>ESTIMATED LOSS AT SL</span><strong>{money(result.estimated_loss)}</strong></article>
        <article><span>RISK BUDGET</span><strong>{money(result.risk_budget)}</strong></article>
        <article><span>ESTIMATED MARGIN</span><strong>{money(result.estimated_margin)}</strong></article>
        <article><span>STOP DISTANCE</span><strong>{fmt(result.stop_distance, 2)}</strong></article>
        <article><span>UNUSED RISK</span><strong>{money(result.unused_risk)}</strong></article>
      </> : <article><span>NO SAFE POSITION SIZE</span><strong>DO NOT FORCE THIS TRADE</strong><small>{result.note} Minimum-lot risk: {money(result.estimated_loss_at_minimum_lot)}.</small></article>}
    </div>}
    <p className="score-note">Estimate only · Confirm broker values before trading.</p>
  </section>
}

type StockSectionErrorBoundaryProps = { children: ReactNode; country: string }
type StockSectionErrorBoundaryState = { hasError: boolean; errorMessage: string }

class StockSectionErrorBoundary extends Component<StockSectionErrorBoundaryProps, StockSectionErrorBoundaryState> {
  state: StockSectionErrorBoundaryState = { hasError: false, errorMessage: '' }
  static getDerivedStateFromError(error: Error): StockSectionErrorBoundaryState {
    return { hasError: true, errorMessage: error?.message || 'Unknown rendering error.' }
  }
  componentDidUpdate(previousProps: StockSectionErrorBoundaryProps) {
    if (previousProps.country !== this.props.country && this.state.hasError) {
      this.setState({ hasError: false, errorMessage: '' })
    }
  }
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('[TradeSight] Stock Intelligence section failed to render', { country: this.props.country, error, componentStack: info.componentStack })
  }
  render() {
    if (this.state.hasError) return <section className="panel history-panel ngx-panel" role="alert">
      <div className="panel-head"><div><p className="eyebrow">GLOBAL EQUITIES · {this.props.country}</p><h2>Stock Intelligence temporarily unavailable</h2></div><span className="history-count">RECOVERABLE ERROR</span></div>
      <p className="muted">The selected market caused this section to fail. TradeSight and the rest of the Market screen are still available.</p>
      <button type="button" onClick={() => this.setState({ hasError: false })}>Retry Stock Intelligence</button>
    </section>
    return this.props.children
  }
}
function CollapsibleSection({ title, children, visible = true, defaultOpen = false, storageKeyOverride, summary, keepMounted = false }: { title: string; children: React.ReactNode; visible?: boolean; defaultOpen?: boolean; storageKeyOverride?: string; summary?: React.ReactNode; keepMounted?: boolean }) {
  const storageKey = storageKeyOverride || 'goldsight-news-section-open:' + title
  const [open, setOpen] = useState(() => {
    try {
      const saved = window.localStorage.getItem(storageKey)
      return saved === null ? defaultOpen : saved === 'true'
    } catch { return defaultOpen }
  })
  useEffect(() => {
    try { window.localStorage.setItem(storageKey, String(open)) } catch { /* storage may be unavailable */ }
  }, [storageKey, open])
  return <section className={`compact-expand-card ${open ? 'is-open' : ''}`} style={{ display: visible ? 'block' : 'none' }}>
    <button type="button" className={summary ? 'compact-expand-tab has-summary' : 'compact-expand-tab'} aria-label={title} aria-expanded={open} onClick={() => setOpen(value => !value)}>
      {summary ? <span className="compact-expand-summary-wrap">{summary}</span> : <span className="compact-expand-title">{title}</span>}
    </button>
    {(open || (keepMounted && visible)) && <div className="compact-expand-content" style={{ display: open ? 'block' : 'none' }}>{children}</div>}
  </section>
}

function TradeSetupChart({ setup, onClose, theme }: { setup: any; onClose: () => void; theme: AppTheme }) {
 const host=useRef<HTMLDivElement>(null)
 const chartRef=useRef<any>(null)
 const seriesRef=useRef<any>(null)
 const hasInitialData=useRef(false)
 const [candles,setCandles]=useState<Candle[]>([])
 const [note,setNote]=useState('Loading full market chart…')
 const [chartTf,setChartTf]=useState<TF>(setup.tf)
 const [busy,setBusy]=useState(false)
 const zoomChart=(direction:number)=>{
   const chart=chartRef.current
   if(!chart)return
   const scale=chart.timeScale()
   const range=scale.getVisibleLogicalRange()
   if(!range)return
   const center=(range.from+range.to)/2
   const nextSpan=Math.max(12,Math.min(1000,(range.to-range.from)*(direction>0?0.75:1.33)))
   scale.setVisibleLogicalRange({from:Math.max(0,center-nextSpan/2),to:center+nextSpan/2})
 }
 const resetChartToLive=()=>{
   const chart=chartRef.current
   if(!chart||!candles.length)return
   const scale=chart.timeScale()
   const visibleCount=Math.min(100,Math.max(30,candles.length))
   scale.setVisibleLogicalRange({from:Math.max(0,candles.length-visibleCount),to:candles.length+3})
 }

 // Load the latest broad candle window and keep it current while the saved setup is open.
 useEffect(()=>{
   let cancelled=false
   let timer:number|undefined
   let firstLoad=true
   const refresh=async()=>{
     if(firstLoad&&!cancelled)setBusy(true)
     try{
       const query=new URLSearchParams({timeframe:chartTf,limit:'1000'})
       const response=await fetch(API+'/api/v1/market/'+setup.symbol+'/history?'+query.toString(),{cache:'no-store'})
       const payload=await response.json()
       if(!response.ok)throw Error(payload.detail||'Market candles are temporarily unavailable.')
       if(cancelled)return
       if(payload.status==='LIVE'&&Array.isArray(payload.candles)&&payload.candles.length){
         setCandles(payload.candles)
         setNote('UPDATED · '+payload.candles.length+' recent candles · refreshes every 15 seconds. Saved trade levels and recorded exit remain fixed.')
       }else{
         throw Error('The configured provider returned no recent candles.')
       }
     }catch(error){
       if(!cancelled&&firstLoad){
         setCandles([])
         setNote(error instanceof Error?error.message:'Market candles are temporarily unavailable. Saved trade levels remain available.')
       }
     }finally{
       if(!cancelled&&firstLoad){setBusy(false);firstLoad=false}
       if(!cancelled)timer=window.setTimeout(refresh,15000)
     }
   }
   void refresh()
   return()=>{cancelled=true;if(timer!==undefined)window.clearTimeout(timer)}
 },[setup.symbol,chartTf])

 // Create the chart and saved price lines once. Candle refreshes update the series
 // without recreating the chart, so the user's zoom and scroll position are retained.
 useEffect(()=>{
   if(!host.current)return
   const chart=createChart(host.current,{
     autoSize:true,
     ...chartThemeOptions(theme),
     localization:{priceFormatter:(price:number)=>fmt(price,priceDigitsFor(setup.symbol))}
   })
   const series=chart.addSeries(CandlestickSeries,{
     upColor:'#22c995',downColor:'#ef6478',
     borderUpColor:'#22c995',borderDownColor:'#ef6478',
     wickUpColor:'#22c995',wickDownColor:'#ef6478'
   })
   if(setup.entry!=null)series.createPriceLine({price:Number(setup.entry),color:'#e6bd62',lineWidth:2,axisLabelVisible:true,title:'ENTRY'})
   if(setup.stop_loss!=null)series.createPriceLine({price:Number(setup.stop_loss),color:'#ff526b',lineWidth:2,axisLabelVisible:true,title:'STOP LOSS'})
   ;(setup.take_profits||[]).forEach((value:number,index:number)=>series.createPriceLine({price:Number(value),color:'#20d49b',lineWidth:2,axisLabelVisible:true,title:'TP'+(index+1)}))
   if(setup.outcomePrice!=null){const exitPrice=Number(setup.outcomePrice);const targetPrices=(setup.take_profits||[]).map(Number);const duplicatesTarget=targetPrices.some((price:number)=>Math.abs(price-exitPrice)<=Math.max(Math.abs(exitPrice)*1e-8,1e-8));series.createPriceLine({price:exitPrice,color:'#a78bfa',lineWidth:1,lineStyle:2,axisLabelVisible:!duplicatesTarget,title:'RECORDED EXIT'})}
   chartRef.current=chart
   seriesRef.current=series
   hasInitialData.current=false
   return()=>{
     chart.remove()
     chartRef.current=null
     seriesRef.current=null
     hasInitialData.current=false
   }
 },[candles.length>0,setup.symbol,setup.entry,setup.stop_loss,setup.take_profits,setup.outcomePrice])

 useEffect(()=>{
   chartRef.current?.applyOptions(chartThemeOptions(theme))
 },[theme])

 // Keep the newest candles visible on first load and during live refreshes, but
 // do not yank the chart back to the present if the user has scrolled into history.
 useEffect(()=>{
   const chart=chartRef.current
   const series=seriesRef.current
   if(!chart||!series||!candles.length)return
   const range=chart.timeScale().getVisibleLogicalRange()
   const wasNearLive=!range||range.to>=candles.length-4
   series.setData(candles as CandlestickData<Time>[])
   if(!hasInitialData.current){
     chart.timeScale().fitContent()
     hasInitialData.current=true
   }else if(wasNearLive){
     chart.timeScale().scrollToRealTime()
   }
 },[candles])

 return <div className="setup-chart-backdrop" role="dialog" aria-modal="true" aria-label="Trade setup chart"><section className="setup-chart-modal">
   <div className="panel-head"><div><p className="eyebrow">SAVED TRADE SETUP</p><h2>{setup.symbol} · {setup.side} · {formatTimeframeLabel(String(setup.tf))}</h2><p className="muted">{dateFmt(setup.time)}</p></div><button className="refresh" onClick={onClose}>Close ✕</button></div>
   <div className="setup-chart-timeframes" role="group" aria-label="Chart timeframe">{(['1m','5m','15m','30m','45m','1h','2h','4h','1d','1w','1M'] as TF[]).map(tf=><button key={tf} className={chartTf===tf?'selected':''} onClick={()=>setChartTf(tf)} disabled={busy}>{formatTimeframeLabel(tf)}</button>)}</div>
   <div className="setup-chart-legend"><span className="entry-key">ENTRY</span><span className="sl-key">STOP LOSS</span>{(setup.take_profits||[]).map((_:number,index:number)=><span className="tp-key" key={index}>TP{index+1}</span>)}{setup.outcomePrice!=null&&<span style={{color:'#a78bfa'}}>RECORDED EXIT</span>}</div>
   <div className="setup-chart-controls" role="group" aria-label="Chart navigation">
     <button type="button" onClick={()=>zoomChart(1)} disabled={!candles.length} aria-label="Zoom in">＋</button>
     <button type="button" onClick={()=>zoomChart(-1)} disabled={!candles.length} aria-label="Zoom out">－</button>
     <button type="button" onClick={resetChartToLive} disabled={!candles.length}>Reset to latest</button>
   </div>
   <div className="setup-chart-canvas setup-chart-host-wrap"><div ref={host} className="setup-chart-host"/> {!candles.length&&<div className="setup-chart-empty setup-chart-overlay">{busy?'Loading full market chart…':note}</div>}</div>
   <p className="score-note">{note} Original saved levels are shown, not new recommendations.</p>
   <div className="setup-chart-levels"><article><small>ENTRY</small><b>{fmt(setup.entry, priceDigitsFor(setup.symbol))}</b></article><article className="sl-level"><small>STOP LOSS</small><b>{fmt(setup.stop_loss, priceDigitsFor(setup.symbol))}</b></article>{(setup.take_profits||[]).map((value:number,index:number)=><article className="tp-level" key={index}><small>TP{index+1}</small><b>{fmt(value, priceDigitsFor(setup.symbol))}</b></article>)}</div>
   <p className="score-note">Recorded status: {setup.status||'DETECTED'}{setup.outcomePrice!=null?' · Exit: '+fmt(setup.outcomePrice, priceDigitsFor(setup.symbol)):''}</p>
 </section></div>
}

export default function App() {
  const [activeWorkspaceId, setActiveWorkspaceIdState] = useState<string>(() => getActiveWorkspaceId() || '')
  useEffect(() => {
    const refreshWorkspace = () => setActiveWorkspaceIdState(getActiveWorkspaceId() || '')
    window.addEventListener(workspaceChangedEventName(), refreshWorkspace)
    return () => window.removeEventListener(workspaceChangedEventName(), refreshWorkspace)
  }, [])
  const [greetingNow, setGreetingNow] = useState(() => new Date())
  useEffect(() => {
    const refreshGreeting = () => setGreetingNow(new Date())
    const timer = window.setInterval(refreshGreeting, 60_000)
    window.addEventListener('focus', refreshGreeting)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', refreshGreeting)
    }
  }, [])
  const greetingHour = Number(new Intl.DateTimeFormat('en-GB', { timeZone: 'Africa/Lagos', hour: '2-digit', hourCycle: 'h23' }).format(greetingNow))
  const dashboardGreeting = greetingHour < 12 ? 'Good morning,' : greetingHour < 17 ? 'Good afternoon,' : 'Good evening,'
  // The branded launch is a first-use welcome only. Returning installs
  // restore the saved session and go straight to the dashboard.
  const [showLaunchScreen, setShowLaunchScreen] = useState(() => !isReturningUserLaunch())
  useEffect(() => {
    if (!showLaunchScreen) return
    const timer = window.setTimeout(() => setShowLaunchScreen(false), 650)
    return () => window.clearTimeout(timer)
  }, [showLaunchScreen])
  useEffect(() => {
    // Reveal the React eagle splash only after it has mounted over Android's
    // transparent system launch transition.
    if (Capacitor.isNativePlatform()) {
      void SplashScreen.hide().catch((error) => {
        console.warn('TradeSight native splash could not be dismissed:', error)
      })
    }
  }, [])
  const [activeTab, setActiveTab] = useState<'home' | 'market' | 'forecast' | 'news' | 'trade' | 'settings'>(() => {
    const saved = readAppCache<string>('goldsight-active-tab-v1', 'home')
    return ['home', 'market', 'forecast', 'news', 'trade', 'settings'].includes(saved) ? saved as 'home' | 'market' | 'forecast' | 'news' | 'trade' | 'settings' : 'home'
  })
  const [marketSearch, setMarketSearch] = useState('')
  const [marketCategory, setMarketCategory] = useState<'ALL' | 'FOREX' | 'COMMODITIES'>('ALL')
  type NavTab = 'home' | 'market' | 'forecast' | 'news' | 'trade'
  const [unreadTabs, setUnreadTabs] = useState<NavTab[]>(() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem('tradesight-unread-tabs-v1') || '[]')
      return Array.isArray(saved) ? saved.filter((tab: string) => ['news','trade'].includes(tab)) as NavTab[] : []
    } catch { return [] }
  })
  const markTabViewed = (tab: NavTab) => {
    setUnreadTabs(current => {
      const next = current.filter(item => item !== tab)
      try { window.localStorage.setItem('tradesight-unread-tabs-v1', JSON.stringify(next)) } catch {}
      return next
    })
    setSelectedSetup(null)
    setActiveTab(tab)
  }
  const markNotificationUnread = (type: unknown) => {
    const normalized = String(type || '').trim().toUpperCase()
    // Only genuine news alerts may badge News. A demo trade is badged when
    // its new trade ID is detected in the account snapshot; TP/SL outcomes,
    // setup alerts, stock alerts and opportunities do not badge other tabs.
    const tab: NavTab | null = normalized === 'NEWS' ? 'news'
      : ['TRADE', 'DEMO_TRADE', 'DEMO_TRADE_OPENED'].includes(normalized) ? 'trade'
      : null
    if (!tab) return
    setUnreadTabs(current => {
      const next = current.includes(tab) ? current : [...current, tab]
      try { window.localStorage.setItem('tradesight-unread-tabs-v1', JSON.stringify(next)) } catch {}
      return next
    })
  }
  // Notification payloads may target an in-app route or a trusted HTTPS article.
  // Reject other schemes so a notification cannot invoke javascript:/intent: URLs.
  const openNotificationTarget = (value: unknown) => {
    if (typeof value !== 'string') return
    if (value.startsWith('/')) {
      window.location.assign(value)
      return
    }
    try {
      const target = new URL(value)
      if (target.protocol === 'https:') window.location.assign(target.href)
    } catch {
      // Ignore malformed notification destinations.
    }
  }

  const [pageActive, setPageActive] = useState(() => document.visibilityState === 'visible')
  useEffect(() => {
    const syncPageActivity = () => setPageActive(document.visibilityState === 'visible')
    document.addEventListener('visibilitychange', syncPageActivity)
    window.addEventListener('focus', syncPageActivity)
    window.addEventListener('blur', syncPageActivity)
    syncPageActivity()
    return () => {
      document.removeEventListener('visibilitychange', syncPageActivity)
      window.removeEventListener('focus', syncPageActivity)
      window.removeEventListener('blur', syncPageActivity)
    }
  }, [])
  const [themePreference, setThemePreference] = useState<ThemePreference>(() => {
    try {
      const saved = window.localStorage.getItem('tradesight-theme-v2')
      return saved === 'dark' || saved === 'system' ? saved : 'light'
    } catch { return 'light' }
  })
  const [systemTheme, setSystemTheme] = useState<AppTheme>(() => (
    typeof window !== 'undefined' && window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
  ))
  const theme: AppTheme = themePreference === 'system' ? systemTheme : themePreference
  const [profileName, setProfileName] = useState(() => {
    try { return window.localStorage.getItem('tradesight-profile-name-v1') || '' } catch { return '' }
  })
  const [profilePhoto, setProfilePhoto] = useState(() => {
    try { return window.localStorage.getItem('tradesight-profile-photo-v1') || '' } catch { return '' }
  })
  const [profileNameDraft, setProfileNameDraft] = useState(profileName)
  const [profilePhotoDraft, setProfilePhotoDraft] = useState(profilePhoto)
  const [profileSaveStatus, setProfileSaveStatus] = useState('')
  const saveProfile = () => {
    const cleanName = profileNameDraft.trim().slice(0, 40)
    if (!cleanName) { setProfileSaveStatus('Enter your name before saving.'); return }
    try {
      window.localStorage.setItem('tradesight-profile-name-v1', cleanName)
      if (profilePhotoDraft) window.localStorage.setItem('tradesight-profile-photo-v1', profilePhotoDraft)
      else window.localStorage.removeItem('tradesight-profile-photo-v1')
      setProfileName(cleanName)
      setProfilePhoto(profilePhotoDraft)
      setProfileNameDraft(cleanName)
      setProfileSaveStatus('Profile saved on this device.')
    } catch {
      setProfileSaveStatus('Could not save. Try an image under 1.5 MB.')
    }
  }
  const handleProfilePhoto = (file?: File) => {
    if (!file) return
    if (!file.type.startsWith('image/')) { setProfileSaveStatus('Choose an image file.'); return }
    if (file.size > 1.5 * 1024 * 1024) { setProfileSaveStatus('Choose an image under 1.5 MB.'); return }
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') {
        setProfilePhotoDraft(reader.result)
        setProfileSaveStatus('Photo selected. Save your profile to apply it.')
      }
    }
    reader.onerror = () => setProfileSaveStatus('Could not read that image. Try another.')
    reader.readAsDataURL(file)
  }
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const syncSystemTheme = (event: MediaQueryListEvent) => setSystemTheme(event.matches ? 'dark' : 'light')
    setSystemTheme(media.matches ? 'dark' : 'light')
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', syncSystemTheme)
      return () => media.removeEventListener('change', syncSystemTheme)
    }
    media.addListener(syncSystemTheme)
    return () => media.removeListener(syncSystemTheme)
  }, [])
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    const themeMeta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
    if (themeMeta) themeMeta.content = theme === 'light' ? '#f5f8f6' : '#101915'
    try { window.localStorage.setItem('tradesight-theme-v2', themePreference) } catch {}
  }, [theme, themePreference])
  const [symbol, setSymbol] = useState<Symbol>(() => {
    const saved = readAppCache<string>('goldsight-selected-symbol-v1', 'XAUUSD')
    return (['XAUUSD','BTCUSD','EURUSD','GBPUSD','USDJPY','AUDUSD','USDCAD','USDCHF','NZDUSD','USDNGN','EURGBP'] as string[]).includes(saved) ? saved as Symbol : 'XAUUSD'
  })
  const [marketSessions, setMarketSessions] = useState<Partial<Record<Symbol, MarketSessionSnapshot>>>(() =>
    readAppCache<Partial<Record<Symbol, MarketSessionSnapshot>>>('tradesight-instrument-market-sessions-v1', {})
  )
  useEffect(() => {
    if (activeTab !== 'forecast') return
    const selected = document.querySelector<HTMLButtonElement>(`[data-market-symbol="${symbol}"]`)
    selected?.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'nearest' })
  }, [symbol, activeTab])
  const [timeframe, setTimeframe] = useState<TF>(() => {
    const saved = readAppCache<string>('goldsight-selected-timeframe-v1', '15m')
    return (['1m','5m','15m','30m','45m','1h','2h','4h','1d','1w','1M'] as string[]).includes(saved) ? saved as TF : '15m'
  })
  const timeframeRef = useRef<TF>(timeframe)
  useEffect(() => { timeframeRef.current = timeframe }, [timeframe])
  const [data, setData] = useState<Market | null>(() => readCachedMarkets(symbol)[timeframe] || readCachedMarkets(symbol)['15m'] || null)
  const [liquidityDeliverySnapshots, setLiquidityDeliverySnapshots] = useState<Record<string, LiquidityDeliverySnapshot>>(
    () => readAppCache<Record<string, LiquidityDeliverySnapshot>>('goldsight-v1-liquidity-delivery-last-generated-v1', {})
  )
  const [liquidityReferenceSnapshots, setLiquidityReferenceSnapshots] = useState<Record<string, {price:number; price_basis:string; analysis_time:string; reference_timeframe?:string|null}>>(
    () => readAppCache<Record<string, {price:number; price_basis:string; analysis_time:string; reference_timeframe?:string|null}>>('goldsight-v1-liquidity-reference-v1', {})
  )
  const [sharedProviderQuotes, setSharedProviderQuotes] = useState<Partial<Record<Symbol, SharedProviderQuote>>>(() => readCachedSharedProviderQuotes());
  const rememberSharedProviderQuote = useCallback((marketSymbol: Symbol, raw: any) => {
    const updatedAt = typeof raw?.updated_at === 'string' && Number.isFinite(Date.parse(raw.updated_at))
      ? raw.updated_at
      : null;
    const price = typeof raw?.price === 'number' && Number.isFinite(raw.price) && raw.price > 0 ? raw.price : null;
    const bid = typeof raw?.bid === 'number' && Number.isFinite(raw.bid) && raw.bid > 0 ? raw.bid : null;
    const ask = typeof raw?.ask === 'number' && Number.isFinite(raw.ask) && raw.ask > 0 ? raw.ask : null;
    const spread = typeof raw?.spread === 'number' && Number.isFinite(raw.spread) && raw.spread >= 0 ? raw.spread : null;
    const incomingStatus = raw?.status === 'LIVE' ? 'LIVE' : raw?.status === 'MARKET_CLOSED' ? 'MARKET_CLOSED' : raw?.status === 'OFFLINE' ? 'OFFLINE' : 'UNKNOWN';
    setSharedProviderQuotes(previous => {
      const current = previous[marketSymbol] || (() => {
        const cached = readCachedQuote(marketSymbol);
        return cached ? {
          status: 'OFFLINE' as const, price: cached.price, bid: cached.bid ?? null,
          ask: cached.ask ?? null, spread: cached.spread ?? null, digits: cached.digits,
          updated_at: cached.updated_at || null, provider: cached.provider || null,
          quote_age_seconds: null,
        } : undefined;
      })();
      const currentTimestamp = current?.updated_at ? Date.parse(current.updated_at) : Number.NaN;
      const incomingTimestamp = updatedAt ? Date.parse(updatedAt) : Number.NaN;
      const currentHasPrice = typeof current?.price === 'number' && Number.isFinite(current.price) && current.price > 0;
      const incomingIsOlder = currentHasPrice && price !== null &&
        Number.isFinite(currentTimestamp) && Number.isFinite(incomingTimestamp) &&
        incomingTimestamp < currentTimestamp;
      const canReplacePrice = price !== null && !incomingIsOlder &&
        (!currentHasPrice || !Number.isFinite(currentTimestamp) ||
          (Number.isFinite(incomingTimestamp) && incomingTimestamp >= currentTimestamp));
      const retainedPrice = canReplacePrice ? price : (currentHasPrice ? current!.price : price);
      const retainedUpdatedAt = canReplacePrice ? (updatedAt || current?.updated_at || null) : (current?.updated_at || updatedAt);
      const next: SharedProviderQuote = {
        status: canReplacePrice && incomingStatus === 'LIVE' ? 'LIVE' : incomingStatus === 'MARKET_CLOSED' ? 'MARKET_CLOSED' : 'OFFLINE',
        price: retainedPrice,
        bid: canReplacePrice ? (bid ?? current?.bid ?? null) : (current?.bid ?? bid),
        ask: canReplacePrice ? (ask ?? current?.ask ?? null) : (current?.ask ?? ask),
        spread: canReplacePrice ? (spread ?? current?.spread ?? null) : (current?.spread ?? spread),
        digits: canReplacePrice ? (typeof raw?.digits === 'number' && Number.isFinite(raw.digits) ? raw.digits : current?.digits) : current?.digits ?? (typeof raw?.digits === 'number' ? raw.digits : undefined),
        updated_at: retainedUpdatedAt || null,
        provider: canReplacePrice ? (typeof raw?.provider === 'string' ? raw.provider : current?.provider || null) : (current?.provider || (typeof raw?.provider === 'string' ? raw.provider : null)),
        quote_age_seconds: typeof raw?.quote_age_seconds === 'number' && Number.isFinite(raw.quote_age_seconds)
          ? raw.quote_age_seconds
          : (Number.isFinite(Date.parse(retainedUpdatedAt || '')) ? Math.max(0, Math.floor((Date.now() - Date.parse(retainedUpdatedAt || '')) / 1000)) : current?.quote_age_seconds ?? null),
      };
      return { ...previous, [marketSymbol]: next };
    });
  }, []);
  useEffect(() => {
    // Keep a durable browser copy as a fallback, but never replace it with an
    // empty provider response. The shared API remains the cross-device source.
    for (const [marketSymbol, quote] of Object.entries(sharedProviderQuotes) as [Symbol, SharedProviderQuote][]) {
      if (typeof quote.price !== 'number' || !Number.isFinite(quote.price) || quote.price <= 0) continue;
      writeAppCache(quoteCacheKey(marketSymbol), {
        price: quote.price, bid: quote.bid, ask: quote.ask, spread: quote.spread,
        digits: quote.digits, updated_at: quote.updated_at, provider: quote.provider,
      });
    }
  }, [sharedProviderQuotes]);
  const [homeMarkets, setHomeMarkets] = useState<Record<string, any>>(() => {
    const symbols: Symbol[] = ['XAUUSD','BTCUSD','EURUSD','GBPUSD','USDJPY','AUDUSD','USDCAD','USDCHF','NZDUSD','USDNGN','EURGBP'];
    return Object.fromEntries(symbols.map(marketSymbol => {
      const cached = readCachedQuote(marketSymbol);
      return [marketSymbol, {
        status: 'OFFLINE', price: cached?.price ?? null, bid: cached?.bid ?? null,
        ask: cached?.ask ?? null, spread: cached?.spread ?? null,
        updated_at: cached?.updated_at ?? null, provider: cached?.provider ?? null,
        last_known: Boolean(cached), signal: { trend: 'UNKNOWN' },
      }] as const;
    }));
  })
  const [allTf, setAllTf] = useState<Partial<Record<TF, Market>>>(() => readCachedMarkets(symbol))
  // Keep the latest in-memory forecast per instrument so market switches paint instantly.
  const marketMemoryRef = useRef<Record<string, Partial<Record<TF, Market>>>>({})
  const [, setLoading] = useState(true)
  const [, setLastError] = useState('')
  const setupHistoryCacheKey = activeWorkspaceId
    ? 'goldsight-setup-history-cache:' + activeWorkspaceId
    : 'goldsight-setup-history-cache:unselected'
  const [history, setHistory] = useState<SetupHistoryEntry[]>(() => {
    try {
      const cached = JSON.parse(window.localStorage.getItem(setupHistoryCacheKey) || '[]')
      return Array.isArray(cached) ? cached.map(mapSetupHistoryItem) : []
    } catch { return [] }
  })
  useEffect(() => {
    // Setup outcomes are shared market facts, but demo execution dispositions
    // are workspace-owned. Never reuse another workspace's offline overlay.
    try {
      const cached = JSON.parse(window.localStorage.getItem(setupHistoryCacheKey) || '[]')
      setHistory(Array.isArray(cached) ? cached.map(mapSetupHistoryItem) : [])
    } catch { setHistory([]) }
  }, [setupHistoryCacheKey])
  const [, setServerHistoryCount] = useState<number | null>(null)
  const [tradeHistory, setTradeHistory] = useState<any[]>([])
  const [tradeHistoryStatus, setTradeHistoryStatus] = useState('Open Trade to load executed demo trades.')
  const [selectedSetup, setSelectedSetup] = useState<any>(null)
  const [historyStatus, setHistoryStatus] = useState('Loading device-local Setup History…')
  const [showAllHistory, setShowAllHistory] = useState(false)
  const [historyFilter, setHistoryFilter] = useState<'ALL'|'ACTIVE'|'VOID'|'SL_HIT'|'TP_HIT'>('ALL')

  const isAndroidNative = Capacitor.isNativePlatform() && Capacitor.getPlatform() === 'android'
  const [androidMonitorStatus, setAndroidMonitorStatus] = useState<AndroidMonitorStatus>({
    running: false, backendStatus: 'UNKNOWN', message: 'Android background monitoring is off.',
    lastPollAt: '', lastCheckedAt: '', stopReason: '',
  })
  const [androidMonitorBusy, setAndroidMonitorBusy] = useState(false)

  const [overlayEnabled, setOverlayEnabled] = useState(() => Capacitor.isNativePlatform() && readAppCache<boolean>('tradesight-floating-panel-enabled-v1', false) === true)
  const [overlayStatus, setOverlayStatus] = useState(() => Capacitor.isNativePlatform() && readAppCache<boolean>('tradesight-floating-panel-enabled-v1', false) ? 'Floating panel is active' : 'Floating panel is off')
  const [pushEnabled, setPushEnabled] = useState(false)
  const fcmTokenRef = useRef<string | null>(null)
  const [pushPreferences, setPushPreferences] = useState<{ news: { nigeria: boolean; africa: boolean; usa: boolean; uk: boolean; global: boolean; economic: boolean; football: boolean }; setups: boolean; stocks: boolean; tech_news: boolean; web_development: boolean; ai_news: boolean; remote_jobs: boolean }>(() => {
    const emptyNews = { nigeria: false, africa: false, usa: false, uk: false, global: false, economic: false, football: false }
    try {
      const saved = JSON.parse(window.localStorage.getItem('tradesight-push-preferences') || '{}')
      const legacyEnabled = saved.tech_careers === true
      return { news: { ...emptyNews, ...(typeof saved.news === 'object' && saved.news ? saved.news : {}) }, setups: saved.setups === true, stocks: saved.stocks === true, tech_news: saved.tech_news === true || (legacyEnabled && saved.web_development === undefined && saved.ai_news === undefined && saved.remote_jobs === undefined), web_development: saved.web_development === true || (legacyEnabled && saved.tech_news === undefined && saved.ai_news === undefined && saved.remote_jobs === undefined), ai_news: saved.ai_news === true || (legacyEnabled && saved.tech_news === undefined && saved.web_development === undefined && saved.remote_jobs === undefined), remote_jobs: saved.remote_jobs === true || (legacyEnabled && saved.tech_news === undefined && saved.web_development === undefined && saved.ai_news === undefined) }
    } catch { return { news: emptyNews, setups: false, stocks: false, tech_news: false, web_development: false, ai_news: false, remote_jobs: false } }
  })
  const [pushStatus, setPushStatus] = useState('Push notifications not enabled')
  const [pushTestBusy, setPushTestBusy] = useState(false)
  const [pushConnectBusy, setPushConnectBusy] = useState(false)
  const [fundamentalItems, setFundamentalItems] = useState<FundamentalItem[]>(() => {
    const cached = readAppCache<{ items?: FundamentalItem[] }>('goldsight-fundamental-news-cache', {})
    return Array.isArray(cached.items) ? cached.items : []
  })
  const [newsTranslations, setNewsTranslations] = useState<Record<string, NewsTranslation>>(() => readAppCache<Record<string, NewsTranslation>>('goldsight-news-translations-v1', {}))
  const [newsTranslationBusy, setNewsTranslationBusy] = useState<Record<string, boolean>>({})
  const [newsTranslationErrors, setNewsTranslationErrors] = useState<Record<string, string>>({})
  const [africaFeedHealth, setAfricaFeedHealth] = useState<Record<string, AfricaFeedHealth>>(() => readAppCache<Record<string, AfricaFeedHealth>>('goldsight-africa-feed-health-v1', {}))
  const [africaFeedCoverage, setAfricaFeedCoverage] = useState<{ country_count: number; covered_country_count: number; coverage_gap_country_codes: string[] } | null>(() => readAppCache<{ country_count: number; covered_country_count: number; coverage_gap_country_codes: string[] } | null>('goldsight-africa-feed-coverage-v1', null))
  const [fundamentalStatus, setFundamentalStatus] = useState(() => fundamentalItems.length ? `Showing ${fundamentalItems.length} saved headlines while source feeds refresh.` : 'Loading verified source feeds…')
  const [fundamentalRefreshing, setFundamentalRefreshing] = useState(false)
  const opportunityRequestInFlight = useRef(false)
  const fundamentalRequestInFlight = useRef(false)
  const [newsRefreshKey, setNewsRefreshKey] = useState(0)
  const [newsCountry, setNewsCountry] = useState('ALL')
  const [newsSection, setNewsSection] = useState<'ALL' | 'NG' | 'AF' | 'GLOBAL' | 'TECH' | 'WEB' | 'AI' | 'JOBS'>('ALL')
  const [newsFocus, setNewsFocus] = useState('ALL')
  const [newsSearchQuery, setNewsSearchQuery] = useState('')
  const [showAllNews, setShowAllNews] = useState(false)
  const [readNewsIds, setReadNewsIds] = useState<string[]>(() => { try { return JSON.parse(localStorage.getItem('goldsight-read-news') || '[]') } catch { return [] } })
  const [hiddenNewsIds, setHiddenNewsIds] = useState<string[]>(() => { try { return JSON.parse(localStorage.getItem('goldsight-hidden-news') || '[]') } catch { return [] } })
  const [newsReadFilter, setNewsReadFilter] = useState<'ALL' | 'UNREAD' | 'READ'>('ALL')
  const [selectedNewsIds, setSelectedNewsIds] = useState<string[]>([])
  const [showOriginalNewsIds, setShowOriginalNewsIds] = useState<string[]>([])
  useEffect(() => { localStorage.setItem('goldsight-read-news', JSON.stringify(readNewsIds)) }, [readNewsIds])
  useEffect(() => { localStorage.setItem('goldsight-hidden-news', JSON.stringify(hiddenNewsIds)) }, [hiddenNewsIds])
  const markNewsRead = (id: string) => setReadNewsIds(current => current.includes(id) ? current : [...current, id])
  const markSelectedNewsRead = () => { setReadNewsIds(current => [...new Set([...current, ...selectedNewsIds])]); setSelectedNewsIds([]) }
  const deleteSelectedNews = () => { setHiddenNewsIds(current => [...new Set([...current, ...selectedNewsIds])]); setSelectedNewsIds([]) }
  const [opportunityItems, setOpportunityItems] = useState<OpportunityItem[]>(() => {
    try {
      const cached = JSON.parse(window.localStorage.getItem('goldsight-opportunity-news-cache') || 'null') as { items?: OpportunityItem[] } | null
      return Array.isArray(cached?.items) ? cached.items : []
    } catch { return [] }
  })
  const [stockCountry, setStockCountry] = useState(() => readAppCache<string>('goldsight-stock-country-v1', 'NG'))
  const [nigeriaFxSummary, setNigeriaFxSummary] = useState<{ rate: number | null; date: string | null; cacheFallback: boolean }>(() => {
    const cached = readAppCache<any>('tradesight-nigeria-economy-snapshot-v2', null)
    const fx = cached?.official_fx || cached?.reference_fx
    return {
      rate: typeof fx?.ngn_per_usd === 'number' && Number.isFinite(fx.ngn_per_usd) ? fx.ngn_per_usd : null,
      date: typeof fx?.date === 'string' ? fx.date : null,
      cacheFallback: Boolean(cached),
    }
  })
  const [ngxData, setNgxData] = useState<any>(() => {
    const cached = readAppCache<Record<string, any>>('goldsight-stock-intelligence-v1', {})
    const saved = cached[stockCountry]
    const matchesCountry = saved && (saved.country === stockCountry || (stockCountry === 'NG' && !saved.country))
    return matchesCountry ? { ...saved, country: stockCountry, status: 'OFFLINE', note: 'Showing the last saved market snapshot while fresh data loads.' } : null
  })
  const [, setNgxStatus] = useState(() => ngxData ? 'Showing saved market data while fresh data loads…' : 'Loading NGX market data…')
  const [, setUpdatedAt] = useState<string | null>(null)
  const demoAccountCacheKey = activeWorkspaceId
    ? 'goldsight-demo-account-snapshot-v1:' + activeWorkspaceId
    : 'goldsight-demo-account-snapshot-v1:unselected'
  const [demoAccount, setDemoAccount] = useState<any>(() =>
    activeWorkspaceId ? readAppCache<any>(demoAccountCacheKey, null) : null
  )
  const demoTradeSnapshotInitializedRef = useRef(Array.isArray(demoAccount?.trades))
  const seenDemoTradeIdsRef = useRef<Set<string>>(new Set(
    (Array.isArray(demoAccount?.trades) ? demoAccount.trades : [])
      .map((trade: any) => String(trade?.id ?? ''))
      .filter((id: string) => id.length > 0),
  ))
  const recordDemoTradeSnapshot = (account: any) => {
    if (!Array.isArray(account?.trades)) return
    const tradeIds = account.trades
      .map((trade: any) => String(trade?.id ?? ''))
      .filter((id: string) => id.length > 0)
    const hasNewTrade = demoTradeSnapshotInitializedRef.current &&
      tradeIds.some((id: string) => !seenDemoTradeIdsRef.current.has(id))
    if (hasNewTrade) markNotificationUnread('TRADE')
    tradeIds.forEach((id: string) => seenDemoTradeIdsRef.current.add(id))
    demoTradeSnapshotInitializedRef.current = true
  }
  const demoAccountRefreshVersionRef = useRef(0);
  const acceptDemoAccountSnapshot = (account: any) => {
    demoAccountRefreshVersionRef.current += 1;
    recordDemoTradeSnapshot(account)
    setDemoAccount(account);
    writeAppCache(demoAccountCacheKey, account);
  };
  const [, setDemoStatus] = useState('Loading trading account…')
  const [demoAutoTradeMessage, setDemoAutoTradeMessage] = useState('')
  const [demoRecorderStatus, setDemoRecorderStatus] = useState<any>(null)
  const [demoBusy, setDemoBusy] = useState(false)
  const marketRequestId = useRef(0)
  const marketLoadInFlight = useRef<Partial<Record<Symbol, boolean>>>({})
  const homeMarketsRefreshRef = useRef<(() => Promise<void>) | null>(null)
  const [settingsMarketRefreshing, setSettingsMarketRefreshing] = useState(false)
  const [settingsMarketRefreshStatus, setSettingsMarketRefreshStatus] = useState('')

  // Persist successful snapshots across tab changes, browser reloads and app restarts.
  useEffect(() => { writeAppCache('goldsight-active-tab-v1', activeTab) }, [activeTab])
  useEffect(() => { writeAppCache('goldsight-selected-symbol-v1', symbol) }, [symbol])
  useEffect(() => { writeAppCache('goldsight-selected-timeframe-v1', timeframe) }, [timeframe])
  useEffect(() => {
    let active = true
    void loadMarketSnapshots<Market>(symbol).then(restored => {
      if (!active || Object.keys(restored).length === 0) return
      setAllTf(current => {
        const merged = { ...restored, ...current }
        marketMemoryRef.current = { ...marketMemoryRef.current, [symbol]: merged }
        return merged
      })
      setData(current => current?.symbol === symbol && current.timeframe === timeframe
        ? current
        : restored[timeframe] || current)
    })
    return () => { active = false }
  }, [symbol, timeframe])
  useEffect(() => {
    const usable = Object.fromEntries(Object.entries(homeMarkets).filter(([, value]) => value && typeof value.price === 'number' && Number.isFinite(value.price)))
    if (Object.keys(usable).length) writeAppCache('goldsight-home-markets-v1', usable)
  }, [homeMarkets])
  useEffect(() => {
    if (Object.keys(newsTranslations).length) writeAppCache('goldsight-news-translations-v1', Object.fromEntries(Object.entries(newsTranslations).slice(-300)))
  }, [newsTranslations])
  useEffect(() => { if (Object.keys(africaFeedHealth).length) writeAppCache('goldsight-africa-feed-health-v1', africaFeedHealth) }, [africaFeedHealth])
  useEffect(() => { if (africaFeedCoverage) writeAppCache('goldsight-africa-feed-coverage-v1', africaFeedCoverage) }, [africaFeedCoverage])
  useEffect(() => {
    if (fundamentalItems.length) writeAppCache('goldsight-fundamental-news-cache', { saved_at: new Date().toISOString(), items: fundamentalItems })
  }, [fundamentalItems])
  useEffect(() => {
    if (ngxData && typeof ngxData === 'object' && ngxData.country === stockCountry &&
        Array.isArray(ngxData.watchlist) && ngxData.watchlist.length) {
      const cached = readAppCache<Record<string, any>>('goldsight-stock-intelligence-v1', {})
      writeAppCache('goldsight-stock-intelligence-v1', { ...cached, [stockCountry]: ngxData })
    }
  }, [ngxData, stockCountry])
  useEffect(() => { writeAppCache('goldsight-stock-country-v1', stockCountry) }, [stockCountry])
  useEffect(() => {
    const cached = readAppCache<Record<string, any>>('goldsight-stock-intelligence-v1', {})
    const saved = cached[stockCountry]
    const matchesCountry = saved && (saved.country === stockCountry || (stockCountry === 'NG' && !saved.country))
    setNgxData(matchesCountry ? { ...saved, country: stockCountry, status: 'OFFLINE', note: 'Showing the last saved market snapshot while fresh data loads.' } : null)
  }, [stockCountry])
  useEffect(() => {
    const cached = activeWorkspaceId ? readAppCache<any>(demoAccountCacheKey, null) : null
    setDemoAccount(cached)
    demoTradeSnapshotInitializedRef.current = Array.isArray(cached?.trades)
    seenDemoTradeIdsRef.current = new Set(
      (Array.isArray(cached?.trades) ? cached.trades : [])
        .map((trade: any) => String(trade?.id ?? ''))
        .filter((id: string) => id.length > 0),
    )
    demoAccountRefreshVersionRef.current += 1
    setDemoStatus(activeWorkspaceId ? 'Loading this workspace trading account…' : 'Select a workspace.')
  }, [activeWorkspaceId])
  useEffect(() => {
    if (demoAccount && activeWorkspaceId) writeAppCache(demoAccountCacheKey, demoAccount)
  }, [demoAccount, activeWorkspaceId, demoAccountCacheKey])

  const handleNigeriaFxSummaryChange = useCallback((summary: { rate: number | null; date: string | null; cacheFallback: boolean }) => {
    setNigeriaFxSummary(current =>
      current.rate === summary.rate && current.date === summary.date && current.cacheFallback === summary.cacheFallback
        ? current
        : summary,
    )
  }, [])


  const load = useCallback(async (initial = false): Promise<boolean> => {
    if (marketLoadInFlight.current[symbol]) return false
    marketLoadInFlight.current[symbol] = true
    const requestId = ++marketRequestId.current
    const selectedTimeframe = timeframeRef.current
    const tfs: TF[] = ['1M', '1w', '1d', '4h', '2h', '1h', '45m', '30m', '15m', '5m', '1m']
    // Restore the complete last-known market snapshots before waiting for the provider.
    // This combines candles with the saved signal/reasons instead of letting chart-cache
    // restoration overwrite the more complete forecast snapshot.
    const cachedMarkets: Partial<Record<TF, Market>> = readCachedMarkets(symbol)
    const hasCache = Object.keys(cachedMarkets).length > 0
    if (hasCache) {
      setAllTf(cachedMarkets)
      setData(cachedMarkets[selectedTimeframe] || cachedMarkets['15m'] || null)
    }
    if (initial && !hasCache) setLoading(true)
    try {
      // Fetch the independent provider quote in parallel with the slower candle batch.
      // Keep its promise so the batch cannot later overwrite a newer quote with an older cache.
      const quoteRefresh: Promise<CachedQuote | null> =
        fetch(`${API}/api/v1/quotes/${symbol}`, { cache: 'no-store' })
          .then(async response => {
            const quote = await response.json()
            rememberSharedProviderQuote(symbol, quote)
            const updatedAt = typeof quote.updated_at === 'string' ? quote.updated_at : null
            const updatedAtMs = updatedAt ? Date.parse(updatedAt) : Number.NaN
            const sourceAgeSeconds = Number.isFinite(updatedAtMs) ? (Date.now() - updatedAtMs) / 1000 : Number.POSITIVE_INFINITY
            if (!response.ok || quote.status !== 'LIVE' ||
                typeof quote.price !== 'number' || !Number.isFinite(quote.price) || quote.price <= 0 ||
                !Number.isFinite(updatedAtMs) || sourceAgeSeconds < -5 || sourceAgeSeconds > 30) return null
            if (requestId !== marketRequestId.current) return null
            await saveLocalQuote(symbol, quote)

            const incoming: CachedQuote = {
              price: quote.price,
              bid: typeof quote.bid === 'number' && Number.isFinite(quote.bid) ? quote.bid : null,
              ask: typeof quote.ask === 'number' && Number.isFinite(quote.ask) ? quote.ask : null,
              spread: getLastValidSpread(symbol, quote.spread),
              digits: typeof quote.digits === 'number' ? quote.digits : undefined,
              updated_at: updatedAt,
              provider: typeof quote.provider === 'string' ? quote.provider : null,
            }
            try { window.localStorage.setItem(quoteCacheKey(symbol), JSON.stringify(incoming)) } catch {}
            setData(current => current?.symbol === symbol
              ? { ...current, price: incoming.price, bid: incoming.bid ?? current.bid, ask: incoming.ask ?? current.ask,
                  spread: incoming.spread ?? current.spread, updated_at: incoming.updated_at,
                  quote_status: 'LIVE', provider: incoming.provider || current.provider }
              : { symbol, status: 'OFFLINE', quote_status: 'LIVE', price: incoming.price, bid: incoming.bid ?? null,
                  ask: incoming.ask ?? null, spread: incoming.spread ?? null, updated_at: incoming.updated_at, timeframe: timeframeRef.current,
                  candles: [], signal: { ...emptySignal, reasons: ['Quote received; waiting for fresh candle analysis.'] },
                  provider: incoming.provider || undefined })
            setUpdatedAt(incoming.updated_at)
            return incoming
          })
          .catch(() => {
            rememberSharedProviderQuote(symbol, { status: 'OFFLINE', price: null, updated_at: null, provider: null })
            return null
          })

      // The batch response carries market/provider status; avoid an extra health request.
      const response = await fetch(`${API}/api/v1/market/${symbol}/batch`, { cache: 'no-store' })
      const batch = await response.json() as {
        timeframes?: Record<TF, Market>;
        provider_errors?: Record<string, string>;
        liquidity_delivery?: LiquidityDeliveryResearch;
      }
      if (!response.ok && response.status !== 503) throw new Error((batch as any)?.detail || `API error ${response.status}`)
      // Once the slower candle batch arrives, settle the quote refresh before merging prices.
      const refreshedQuote = await quoteRefresh
      if (requestId !== marketRequestId.current) return false
      const next = { ...(batch.timeframes || {}) } as Record<TF, Market>
      // A missing interval must not take every other chart offline. Keep any saved
      // timeframe snapshot and let the selected chart independently request its
      // own candles from the history endpoint.
      const fallbackMarket = next['15m'] || next['4h'] || cachedMarkets['15m'] || cachedMarkets['4h'] || Object.values(next).find(Boolean)
      if (!fallbackMarket) throw new Error('Market data is temporarily unavailable.')
      for (const tf of tfs) {
        if (!next[tf]) {
          next[tf] = cachedMarkets[tf] || {
            ...fallbackMarket,
            timeframe: tf,
            status: 'OFFLINE',
            quote_status: 'OFFLINE',
            candles: [],
            signal: {
              ...emptySignal,
              signal_fresh: false,
              trend: 'UNKNOWN',
              reasons: [`Waiting for ${tf} chart candles from the configured market feed.`],
            },
          }
        }
      }
      // Older backend versions may omit weekly context; weekly chart candles
      // can still load independently without blocking the rest of the batch.
      if (!next['1w']) {
        let weeklyCandles = cachedMarkets['1w']?.candles || []
        let weeklyProvider = cachedMarkets['1w']?.provider
        let weeklyUpdatedAt = cachedMarkets['1w']?.updated_at || null
        if (timeframeRef.current === '1w') {
          try {
            const weeklyResponse = await fetch(`${API}/api/v1/market/${symbol}/history?timeframe=1w&limit=240`, { cache: 'no-store' })
            const weekly = await weeklyResponse.json()
            if (!weeklyResponse.ok || !Array.isArray(weekly.candles) || weekly.candles.length === 0) throw new Error(weekly.detail || 'Weekly candle history is unavailable.')
            weeklyCandles = weekly.candles
            weeklyProvider = weekly.provider || weeklyProvider
            weeklyUpdatedAt = weekly.updated_at || weeklyUpdatedAt
          } catch {
            // Keep any saved weekly chart, but never treat it as live signal context.
          }
        }
        next['1w'] = {
          ...next['4h'], timeframe: '1w', status: 'OFFLINE', quote_status: 'OFFLINE',
          candles: weeklyCandles, provider: weeklyProvider || next['4h'].provider,
          updated_at: weeklyUpdatedAt,
          signal: { ...emptySignal, signal_fresh: false, trend: 'UNKNOWN',
            reasons: ['Waiting for backend weekly directional context. Saved weekly candles are chart-only.'] },
        } as Market
      }
      const weeklyContext = next['1w']
      // Liquidity Delivery is a batch-level result, not a per-timeframe API field.
      // Attach the same symbol-scoped research payload to every timeframe snapshot
      // so the selected chart timeframe can render its alignment and reference price.
      if (batch.liquidity_delivery?.symbol === symbol) {
        for (const tf of Object.keys(next) as TF[]) {
          next[tf] = { ...next[tf], liquidity_delivery: batch.liquidity_delivery }
        }
      }
      if (weeklyContext?.candles?.length) {
        try {
          window.localStorage.setItem(chartCacheKey(symbol, '1w'), JSON.stringify({
            candles: weeklyContext.candles,
            savedAt: new Date().toISOString(),
            updated_at: weeklyContext.updated_at || null,
            provider: weeklyContext.provider || null,
          }))
          window.localStorage.setItem(`${symbol}:1w:forecastSnapshot`, JSON.stringify(weeklyContext))
        } catch {}
      }
      for (const tf of tfs) {
        const market = next[tf]
        const key = chartCacheKey(symbol, tf)
        const retainMarketHistory = (Array.isArray(market.candles) && market.candles.length > 0) || (typeof market.price === 'number' && Number.isFinite(market.price) && market.price > 0)
        if (retainMarketHistory && typeof market.price === 'number' && Number.isFinite(market.price)) {
          try { window.localStorage.setItem(`${symbol}:${tf}:forecastSnapshot`, JSON.stringify(market)) } catch {}
        }
        if (retainMarketHistory && market.candles?.length) {
          try { window.localStorage.setItem(key, JSON.stringify({ candles: market.candles, savedAt: new Date().toISOString(), updated_at: market.updated_at, provider: market.provider || null })) } catch {}
        } else if (!market.candles?.length) {
          const cached = cachedMarkets[tf]
          if (cached?.candles?.length) {
            market.candles = cached.candles
            market.updated_at = cached.updated_at || null
            market.provider = cached.provider || market.provider
          }
        }
      }
      // The backend quote tracker is the shared source for every browser and device.
      // Never merge a device-local cache or browser-owned WebSocket quote into it.
      const savedQuote = refreshedQuote;
      if (savedQuote && typeof savedQuote.price === 'number' && Number.isFinite(savedQuote.price)) {
        for (const tf of tfs) {
          if (next[tf].status === 'LIVE') {
            next[tf].price = savedQuote.price
            next[tf].updated_at = savedQuote.updated_at || next[tf].updated_at
          }
        }
      }
      // Preserve the last verified snapshot when a refresh returns OFFLINE. Keep its
      // historical candle/analysis fields, but mark status OFFLINE so stale data
      // cannot be mistaken for a live quote or a fresh signal.
      const previousMarkets = marketMemoryRef.current[symbol] || {}
      for (const tf of tfs) {
        const market = next[tf]
        if (market.status !== 'LIVE' || market.price == null) {
          let persisted: Market | null = null
          try { persisted = JSON.parse(window.localStorage.getItem(`${symbol}:${tf}:forecastSnapshot`) || 'null') as Market | null } catch {}
          const previous = previousMarkets[tf] || persisted || cachedMarkets[tf]
          market.price = savedQuote?.price ?? previous?.price ?? (typeof market.price === 'number' ? market.price : null)
          market.updated_at = savedQuote?.updated_at || previous?.updated_at || market.updated_at || null
          if (!market.candles?.length && previous?.candles?.length) market.candles = previous.candles
          if (market.status === 'MARKET_CLOSED') {
            market.signal = {
              ...emptySignal,
              signal_fresh: false,
              trend: market.signal?.trend || 'UNKNOWN',
              reasons: [`${symbol} market is closed; fresh setups are paused until the next session.`],
            }
          } else if (previous?.signal && previous.signal.trend !== 'UNKNOWN') {
            const priorReasons = (previous.signal.reasons || []).filter(reason => !String(reason).startsWith('Last known analysis retained; provider is offline.'))
            market.signal = { ...previous.signal, signal_fresh: false, reasons: ['Last known analysis retained; provider is offline. No new signal is being issued.', ...priorReasons].slice(0, 12) }
          } else if (market.signal) {
            market.signal = { ...market.signal, reasons: ['Provider is offline; no fresh analysis is available.'] }
          }
          if (!market.provider && previous?.provider) market.provider = previous.provider
        }
      }
      const primaryQuote = next['15m']
      if (primaryQuote?.status === 'LIVE' && typeof primaryQuote.price === 'number' && Number.isFinite(primaryQuote.price)) {
        writeAppCache(quoteCacheKey(symbol), { price: primaryQuote.price, bid: primaryQuote.bid ?? null, ask: primaryQuote.ask ?? null, spread: getLastValidSpread(symbol, primaryQuote.spread), digits: primaryQuote.digits, updated_at: primaryQuote.updated_at || new Date().toISOString(), provider: primaryQuote.provider || null })
      }
      marketMemoryRef.current = { ...marketMemoryRef.current, [symbol]: next }
      for (const tf of tfs) {
        const market = next[tf];
        const signal = market?.signal as any;
        const side = String(signal?.status || signal?.side || "").toUpperCase();
        if (market?.status !== "LIVE" || !["BUY", "SELL"].includes(side)) continue;
        try {
          await recordLocalSetup({
            ...signal, symbol, timeframe: tf, side,
            signal_time: signal.signal_time || signal.candle_time || market.updated_at,
            detected_at: signal.detected_at || new Date().toISOString(),
            entry: signal.entry, stop_loss: signal.stop_loss ?? signal.stopLoss,
            take_profits: signal.take_profits ?? signal.takeProfits,
            provider: signal.provider || market.provider, confidence: signal.confidence,
          });
        } catch (error) {
          console.warn("Could not save this setup to device storage:", error);
        }
      }
      void saveMarketSnapshots<Market>(symbol, next)
      setAllTf(next)
      const activeTimeframe = timeframeRef.current
      setData(next[activeTimeframe] || next['15m'] || null)
      setUpdatedAt((next[activeTimeframe] || next['15m'])?.updated_at || null)
      setLastError((next[activeTimeframe] || next['15m'])?.status === 'LIVE'
        ? ''
        : ((next[activeTimeframe] || next['15m'])?.signal?.reasons?.[0] || 'Market feed unavailable.'))
      return (next[activeTimeframe] || next['15m'])?.status === 'LIVE'
    } catch (e) {
      if (requestId !== marketRequestId.current) return false
      if (!hasCache) {
        setData({ symbol, status: 'OFFLINE', price: null, bid: null, ask: null, spread: null, updated_at: null, candles: [], timeframe: timeframeRef.current, signal: { ...emptySignal, reasons: [e instanceof Error ? e.message : 'API is unreachable.'] } })
      }
      setLastError(e instanceof Error ? e.message : 'API is unreachable.')
      return false
    } finally {
      marketLoadInFlight.current[symbol] = false
      if (requestId === marketRequestId.current) setLoading(false)
    }
  }, [symbol, rememberSharedProviderQuote])

  const refreshMarketDataFromSettings = async () => {
    if (settingsMarketRefreshing) return
    setSettingsMarketRefreshing(true)
    setSettingsMarketRefreshStatus('Refreshing XAUUSD, BTCUSD and selected market data…')
    try {
      const [analysisLive] = await Promise.all([
        load(true),
        homeMarketsRefreshRef.current?.() ?? Promise.resolve(),
      ])
      const completedAt = new Date().toLocaleTimeString('en-NG', {
        hour: '2-digit', minute: '2-digit', second: '2-digit',
        timeZone: 'Africa/Lagos',
      })
      setSettingsMarketRefreshStatus(
        analysisLive
          ? `Refresh completed at ${completedAt} WAT. Fresh market candles and analysis received.`
          : `Refresh checked at ${completedAt} WAT, but fresh candles are still unavailable. Saved data was kept; no new signal was issued.`
      )
    } catch (error) {
      setSettingsMarketRefreshStatus(error instanceof Error ? `Refresh failed: ${error.message}` : 'Refresh failed. Please try again.')
    } finally {
      setSettingsMarketRefreshing(false)
    }
  }

  useEffect(() => {
    // Refresh the schedule immediately on instrument switches and periodically
    // so the closed banner clears at reopen even if candle feeds lag behind.
    let active = true
    let inFlight = false
    let timer: number | undefined
    const refreshSession = async () => {
      if (!active || inFlight || document.visibilityState !== 'visible') return
      inFlight = true
      try {
        const response = await fetch(`${API}/api/v1/market/${symbol}/session`, { cache: 'no-store' })
        const session = await response.json() as MarketSessionSnapshot
        if (!response.ok ||
            session.symbol !== symbol ||
            !['OPEN', 'MARKET_CLOSED'].includes(session.market_status)) return
        if (!active) return
        setMarketSessions(previous => {
          const next = { ...previous, [symbol]: session }
          writeAppCache('tradesight-instrument-market-sessions-v1', next)
          return next
        })
      } catch {
        // Keep the last known schedule until the API is reachable again.
      } finally {
        inFlight = false
      }
    }
    const start = () => {
      if (!active || document.visibilityState !== 'visible' || timer !== undefined) return
      timer = window.setInterval(() => { void refreshSession() }, 30000)
    }
    const stop = () => {
      if (timer !== undefined) { window.clearInterval(timer); timer = undefined }
    }
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') { void refreshSession(); start() }
      else stop()
    }
    void refreshSession()
    start()
    document.addEventListener('visibilitychange', onVisibilityChange)
    return () => {
      active = false
      stop()
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [symbol])

  useEffect(() => {
    // Keep the selected market and timeframe warm even while another dashboard
    // section is open. Visibility still pauses network work when the app is hidden.
    void load(true)
    let id: number | undefined
    const start = () => {
      if (document.visibilityState !== 'visible' || id !== undefined) return
      id = window.setInterval(() => { void load(false) }, 30000)
    }
    const stop = () => {
      if (id !== undefined) { window.clearInterval(id); id = undefined }
    }
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') { void load(false); start() }
      else stop()
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    start()
    return () => { stop(); document.removeEventListener('visibilitychange', onVisibilityChange) }
  }, [load])

  useEffect(() => {
    // Chart history is requested for the selected instrument/frame independently
    // of the larger signal batch. One unsupported scan interval cannot blank charts.
    if (activeTab !== 'forecast') return
    let active = true
    let inFlight = false
    let timer: number | undefined

    const refreshSelectedChart = async () => {
      if (!active || inFlight || document.visibilityState !== 'visible') return
      inFlight = true
      try {
        const query = new URLSearchParams({ timeframe, limit: '500' })
        const response = await fetch(`${API}/api/v1/market/${symbol}/history?${query.toString()}`, { cache: 'no-store' })
        const payload = await response.json()
        if (!response.ok || !Array.isArray(payload.candles) || payload.candles.length < 2) {
          throw new Error(payload.detail || 'Selected chart candles are unavailable.')
        }
        if (!active) return

        const priorForSymbol = marketMemoryRef.current[symbol] || {}
        const cachedSelected = priorForSymbol[timeframe] || readCachedMarkets(symbol)[timeframe]
        const base: Market = cachedSelected || {
          symbol,
          status: 'OFFLINE',
          quote_status: 'OFFLINE',
          price: null,
          bid: null,
          ask: null,
          spread: null,
          updated_at: null,
          timeframe,
          candles: [],
          signal: { ...emptySignal, signal_fresh: false, trend: 'UNKNOWN', reasons: [] },
          provider: payload.provider || undefined,
        }
        const updatedMarket: Market = {
          ...base,
          timeframe,
          candles: payload.candles,
          provider: payload.provider || base.provider,
          updated_at: payload.updated_at || base.updated_at || null,
        }

        marketMemoryRef.current = {
          ...marketMemoryRef.current,
          [symbol]: { ...priorForSymbol, [timeframe]: updatedMarket },
        }
        setAllTf(previous => ({ ...previous, [timeframe]: updatedMarket }))
        setData(previous => previous?.symbol === symbol && previous?.timeframe === timeframe
          ? { ...previous, candles: payload.candles, provider: updatedMarket.provider, updated_at: updatedMarket.updated_at }
          : previous)
        writeAppCache(chartCacheKey(symbol, timeframe), {
          candles: payload.candles,
          savedAt: new Date().toISOString(),
          updated_at: updatedMarket.updated_at,
          provider: updatedMarket.provider || null,
        })
      } catch {
        // Preserve the last saved chart when a provider does not offer this interval.
      } finally {
        inFlight = false
      }
    }

    const start = () => {
      if (!active || document.visibilityState !== 'visible' || timer !== undefined) return
      void refreshSelectedChart()
      timer = window.setInterval(() => { void refreshSelectedChart() }, 30000)
    }
    const stop = () => {
      if (timer !== undefined) { window.clearInterval(timer); timer = undefined }
    }
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') start()
      else stop()
    }
    start()
    document.addEventListener('visibilitychange', onVisibilityChange)
    return () => {
      active = false
      stop()
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [activeTab, symbol, timeframe])

  useEffect(() => {
    // Market Watch is a shared data source, not a Home-tab-only widget.
    let cancelled = false
    let refreshInFlight = false
    const refreshHomeMarkets = async () => {
      // Skip duplicate batches while the previous quote requests are still settling.
      if (cancelled || refreshInFlight || document.visibilityState !== 'visible') return
      refreshInFlight = true
      try {
        const symbols = ['XAUUSD', 'BTCUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'USDCAD', 'USDCHF', 'NZDUSD', 'USDNGN', 'EURGBP'] as Symbol[]
        const results = await Promise.all(symbols.map(async marketSymbol => {
          try {
            // Live Market Watch deliberately uses the tick-only quote API.
            // This request is independent from forecast candles and setup analysis.
            const response = await fetch(`${API}/api/v1/quotes/${marketSymbol}`, { cache: 'no-store' })
            const json = await response.json()
            rememberSharedProviderQuote(marketSymbol, json)
            const sourceTimeMs = typeof json.updated_at === 'string' ? Date.parse(json.updated_at) : Number.NaN
            const quoteAgeSeconds = Number.isFinite(sourceTimeMs) ? (Date.now() - sourceTimeMs) / 1000 : Number.POSITIVE_INFINITY
            const live = response.ok && json.status === 'LIVE' &&
              typeof json.price === 'number' && Number.isFinite(json.price) && json.price > 0 &&
              Number.isFinite(sourceTimeMs) && quoteAgeSeconds >= -5 && quoteAgeSeconds <= 30
            const quote = {
              ...json,
              status: live ? 'LIVE' : 'OFFLINE',
              price: typeof json.price === 'number' && Number.isFinite(json.price) && json.price > 0 ? json.price : null,
              updated_at: typeof json.updated_at === 'string' ? json.updated_at : null,
              signal: { trend: 'UNKNOWN' },
              quote_type: json.quote_type || 'broker_quote',
              last_known: !live && typeof json.price === 'number' && Number.isFinite(json.price),
            }
            return [marketSymbol, quote] as const
          } catch (error) {
            rememberSharedProviderQuote(marketSymbol, { status: 'OFFLINE', price: null, updated_at: null, provider: null })
            return [marketSymbol, { status: 'OFFLINE', price: null, updated_at: null, provider: null, last_known: false, signal: { trend: 'UNKNOWN' }, error: error instanceof Error ? error.message : 'Feed unavailable' }] as const
          }
        }))
        if (!cancelled) {
          // Merge provider responses into retained prices. A failed refresh must
          // never erase a previously confirmed quote from this device.
          setHomeMarkets(previous => {
            const next = { ...(previous || {}) } as Record<Symbol, any>
            for (const [marketSymbol, quote] of results) {
              const prior = next[marketSymbol]
              const cached = readCachedQuote(marketSymbol)
              const hasQuotePrice = typeof quote.price === 'number' && Number.isFinite(quote.price) && quote.price > 0
              const priorPrice = typeof prior?.price === 'number' && Number.isFinite(prior.price) && prior.price > 0 ? prior.price : cached?.price ?? null
              const priorTimestamp = prior?.updated_at ? Date.parse(prior.updated_at) : cached?.updated_at ? Date.parse(cached.updated_at) : Number.NaN
              const incomingTimestamp = typeof quote.updated_at === 'string' ? Date.parse(quote.updated_at) : Number.NaN
              const incomingIsNotOlder = priorPrice == null || !Number.isFinite(priorTimestamp) ||
                (Number.isFinite(incomingTimestamp) && incomingTimestamp >= priorTimestamp)
              const useIncomingPrice = hasQuotePrice && incomingIsNotOlder
              const retainedPrice = useIncomingPrice ? quote.price : priorPrice
              next[marketSymbol] = {
                ...(prior || {}),
                ...quote,
                status: quote.status === 'LIVE' && useIncomingPrice ? 'LIVE' : 'OFFLINE',
                price: retainedPrice,
                bid: useIncomingPrice ? (quote.bid ?? prior?.bid ?? cached?.bid ?? null) : (prior?.bid ?? cached?.bid ?? null),
                ask: useIncomingPrice ? (quote.ask ?? prior?.ask ?? cached?.ask ?? null) : (prior?.ask ?? cached?.ask ?? null),
                spread: useIncomingPrice ? (quote.spread ?? prior?.spread ?? cached?.spread ?? null) : (prior?.spread ?? cached?.spread ?? null),
                updated_at: useIncomingPrice ? (typeof quote.updated_at === 'string' ? quote.updated_at : prior?.updated_at || cached?.updated_at || null) : (prior?.updated_at || cached?.updated_at || null),
                provider: useIncomingPrice ? (typeof quote.provider === 'string' ? quote.provider : prior?.provider || cached?.provider || null) : (prior?.provider || cached?.provider || null),
                last_known: quote.status !== 'LIVE' || !useIncomingPrice ? retainedPrice != null : false,
                signal: prior?.signal || quote.signal || { trend: 'UNKNOWN' },
              }
            }
            return next
          })
        }
      } finally {
        refreshInFlight = false
      }
    }
    let refreshTimer: number | undefined
    const startPolling = () => {
      if (cancelled || document.visibilityState !== 'visible' || refreshTimer !== undefined) return
      void refreshHomeMarkets()
      refreshTimer = window.setInterval(() => { void refreshHomeMarkets() }, 15000)
    }
    const stopPolling = () => {
      if (refreshTimer !== undefined) { window.clearInterval(refreshTimer); refreshTimer = undefined }
    }
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') stopPolling()
      else startPolling()
    }
    homeMarketsRefreshRef.current = refreshHomeMarkets
    startPolling()
    document.addEventListener('visibilitychange', handleVisibilityChange)
    return () => {
      cancelled = true
      stopPolling()
      document.removeEventListener('visibilitychange', handleVisibilityChange)
      homeMarketsRefreshRef.current = null
    }
  }, [])

  // Keep the priority instruments' displayed quotes independent from the slower
  // multi-timeframe analysis and broad market-watch refresh.
  useEffect(() => {
    let cancelled = false
    let inFlight = false
    let timer: number | undefined
    const refreshPriorityQuotes = async () => {
      if (cancelled || inFlight || document.visibilityState !== 'visible') return
      inFlight = true
      try {
        const symbols: Symbol[] = activeTab === 'home' ? ['XAUUSD', 'BTCUSD'] as Symbol[] : [symbol]
        await Promise.all(symbols.map(async marketSymbol => {
          try {
            const response = await fetch(`${API}/api/v1/quotes/${marketSymbol}`, { cache: 'no-store' })
            const quote = await response.json()
            rememberSharedProviderQuote(marketSymbol, quote)
            const stamp = typeof quote.updated_at === 'string' ? new Date(quote.updated_at).getTime() : NaN
            const age = Number.isFinite(stamp) ? (Date.now() - stamp) / 1000 : Infinity
            const live = response.ok && quote.status === 'LIVE'
              && typeof quote.price === 'number' && Number.isFinite(quote.price)
              && age >= -5 && age <= 30
            if (cancelled) return
            if (activeTab === 'home') {
              const hasServerPrice = typeof quote.price === 'number' && Number.isFinite(quote.price) && quote.price > 0
              setHomeMarkets(previous => ({
                ...previous,
                [marketSymbol]: (() => {
                  const prior = previous[marketSymbol] || {}
                  const cached = readCachedQuote(marketSymbol)
                  const priorPrice = typeof prior.price === 'number' && Number.isFinite(prior.price) && prior.price > 0 ? prior.price : cached?.price ?? null
                  const priorTimestamp = prior.updated_at ? Date.parse(prior.updated_at) : cached?.updated_at ? Date.parse(cached.updated_at) : Number.NaN
                  const incomingTimestamp = typeof quote.updated_at === 'string' ? Date.parse(quote.updated_at) : Number.NaN
                  const incomingIsNotOlder = priorPrice == null || !Number.isFinite(priorTimestamp) ||
                    (Number.isFinite(incomingTimestamp) && incomingTimestamp >= priorTimestamp)
                  const useIncomingPrice = hasServerPrice && incomingIsNotOlder
                  const retainedPrice = useIncomingPrice ? quote.price : priorPrice
                  return {
                    ...prior, ...quote,
                    status: live && useIncomingPrice ? 'LIVE' : 'OFFLINE',
                    price: retainedPrice,
                    bid: useIncomingPrice ? (quote.bid ?? prior.bid ?? cached?.bid ?? null) : (prior.bid ?? cached?.bid ?? null),
                    ask: useIncomingPrice ? (quote.ask ?? prior.ask ?? cached?.ask ?? null) : (prior.ask ?? cached?.ask ?? null),
                    spread: useIncomingPrice ? (quote.spread ?? prior.spread ?? cached?.spread ?? null) : (prior.spread ?? cached?.spread ?? null),
                    updated_at: useIncomingPrice ? (typeof quote.updated_at === 'string' ? quote.updated_at : prior.updated_at || cached?.updated_at || null) : (prior.updated_at || cached?.updated_at || null),
                    provider: useIncomingPrice ? (typeof quote.provider === 'string' ? quote.provider : prior.provider || cached?.provider || null) : (prior.provider || cached?.provider || null),
                    last_known: !live || !useIncomingPrice ? retainedPrice != null : false,
                    signal: prior.signal || quote.signal || { trend: 'UNKNOWN' },
                  }
                })(),
              }))
            }
            if (marketSymbol === symbol && activeTab !== 'home') {
              const nextQuote = live ? quote : null
              const applyQuote = (market: Market | null): Market | null => {
                if (!market || market.symbol !== marketSymbol) return market
                return nextQuote
                  ? { ...market, price: nextQuote.price, bid: nextQuote.bid ?? market.bid, ask: nextQuote.ask ?? market.ask, spread: getLastValidSpread(marketSymbol, nextQuote.spread, market.spread), updated_at: nextQuote.updated_at, quote_status: 'LIVE' }
                  : { ...market, quote_status: 'OFFLINE', status: 'OFFLINE' }
              }
              setData(current => applyQuote(current))
              setAllTf(previous => Object.fromEntries(Object.entries(previous).map(([tf, market]) => [tf, applyQuote(market || null)])) as Partial<Record<TF, Market>>)
              if (live) {
                const saved = { price: quote.price, bid: quote.bid ?? null, ask: quote.ask ?? null, spread: getLastValidSpread(marketSymbol, quote.spread), digits: quote.digits, updated_at: quote.updated_at, provider: quote.provider || null }
                try { window.localStorage.setItem(quoteCacheKey(marketSymbol), JSON.stringify(saved)) } catch {}
                setUpdatedAt(quote.updated_at)
              }
            }
          } catch {
            if (cancelled) return
            rememberSharedProviderQuote(marketSymbol, { status: 'OFFLINE', price: null, updated_at: null, provider: null })
            if (activeTab === 'home') {
              setHomeMarkets(previous => {
                const prior = previous[marketSymbol] || {}
                const cached = readCachedQuote(marketSymbol)
                const retainedPrice = prior.price ?? cached?.price ?? null
                return {
                  ...previous,
                  [marketSymbol]: {
                    ...prior, status: 'OFFLINE', price: retainedPrice,
                    updated_at: prior.updated_at || cached?.updated_at || null,
                    provider: prior.provider || cached?.provider || null,
                    last_known: retainedPrice != null,
                    signal: prior.signal || { trend: 'UNKNOWN' },
                  },
                }
              })
            } else if (marketSymbol === symbol) {
              setData(current => current?.symbol === marketSymbol ? { ...current, status: 'OFFLINE', quote_status: 'OFFLINE' } : current)
              setAllTf(previous => Object.fromEntries(Object.entries(previous).map(([tf, market]) => [tf, market?.symbol === marketSymbol ? { ...market, status: 'OFFLINE', quote_status: 'OFFLINE' } : market])) as Partial<Record<TF, Market>>)
            }
          }
        }))
      } finally {
        inFlight = false
      }
    }
    const start = () => {
      if (cancelled || document.visibilityState !== 'visible' || timer !== undefined) return
      void refreshPriorityQuotes()
      timer = window.setInterval(() => { void refreshPriorityQuotes() }, 15000)
    }
    const stop = () => {
      if (timer !== undefined) { window.clearInterval(timer); timer = undefined }
    }
    const onOnline = () => { if (document.visibilityState === 'visible') void refreshPriorityQuotes() }
    const onVisibility = () => {
      if (document.visibilityState === 'visible') { void refreshPriorityQuotes(); start() }
      else stop()
    }
    window.addEventListener('online', onOnline)
    window.addEventListener('offline', stop)
    window.addEventListener('focus', onOnline)
    document.addEventListener('visibilitychange', onVisibility)
    start()
    return () => {
      cancelled = true
      stop()
      window.removeEventListener('online', onOnline)
      window.removeEventListener('offline', stop)
      window.removeEventListener('focus', onOnline)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [activeTab, symbol, rememberSharedProviderQuote])

  useEffect(() => {
    let cancelled = false;
    const loadHistory = async () => {
      try {
        const localHistory = await fetchCompleteServerHistory();
        if (cancelled) return;
        setServerHistoryCount(localHistory.length);
        setHistory(localHistory);
        try { window.localStorage.setItem(setupHistoryCacheKey, JSON.stringify(localHistory)); } catch {}
        setHistoryStatus(localHistory.length
          ? `Device-local history · ${localHistory.length} saved setups`
          : "No setups have been saved on this device yet.");
      } catch (error) {
        if (!cancelled) setHistoryStatus(error instanceof Error ? error.message : "Local setup history is unavailable.");
      }
    };
    void loadHistory();
    const timer = window.setInterval(() => { void loadHistory(); }, 15000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [activeWorkspaceId, setupHistoryCacheKey]);

  useEffect(() => {
    if (!activeWorkspaceId) return;
    let cancelled = false;
    let running = false;
    let timer: number | undefined;

    const scanDeviceWorkspace = async () => {
      if (cancelled || running || document.visibilityState !== "visible") return;
      running = true;
      try {
        const workspace = await v1DeviceData.getWorkspace(activeWorkspaceId);
        const symbols = Array.from(new Set((workspace?.symbols || []).map(item => String(item).toUpperCase()).filter(Boolean)));
        // Keep the device scanner bounded. One delayed instrument must not block
        // the rest of the workspace's selected markets.
        for (let offset = 0; offset < symbols.length; offset += 3) {
          const batch = symbols.slice(offset, offset + 3);
          await Promise.all(batch.map(async marketSymbol => {
            try {
              const response = await fetch(`${API}/api/v1/market/${encodeURIComponent(marketSymbol)}/batch`, { cache: "no-store" });
              const payload = await response.json();
              if (!response.ok || !payload || typeof payload !== "object") return;
              if (cancelled) return;

              const quote = payload.live_market_watch_quote;
              const quoteStamp = typeof quote?.updated_at === "string" ? Date.parse(quote.updated_at) : Number.NaN;
              const quoteAge = Number.isFinite(quoteStamp) ? Date.now() - quoteStamp : Number.POSITIVE_INFINITY;
              if (quote?.status === "LIVE" && Number.isFinite(quote.price) && quote.price > 0 && quoteAge >= -5000 && quoteAge <= 30000) {
                await saveLocalQuote(marketSymbol, quote);
              }

              const frames = payload.timeframes && typeof payload.timeframes === "object" ? payload.timeframes : {};
              for (const [timeframe, market] of Object.entries(frames) as [string, any][]) {
                if (cancelled || market?.status !== "LIVE" || !market?.signal) continue;
                const signal = market.signal;
                const side = String(signal.status || signal.side || "").toUpperCase();
                if (side !== "BUY" && side !== "SELL") continue;
                const candleTail = Array.isArray(market.candles) && market.candles.length
                  ? market.candles[market.candles.length - 1]?.time
                  : null;
                const signalTime = signal.signal_time || signal.candle_time || market.last_completed_candle_time || candleTail || market.updated_at;
                await recordLocalSetup({
                  ...signal,
                  symbol: marketSymbol,
                  timeframe,
                  side,
                  status: "DETECTED",
                  signal_time: typeof signalTime === "number" ? new Date(signalTime * 1000).toISOString() : signalTime,
                  detected_at: signal.detected_at || new Date().toISOString(),
                  entry: signal.entry,
                  stop_loss: signal.stop_loss ?? signal.stopLoss,
                  take_profits: signal.take_profits ?? signal.takeProfits,
                  provider: signal.provider || market.provider || quote?.provider,
                  confidence: signal.confidence,
                });
              }
            } catch (error) {
              console.warn("Local setup scan skipped for " + marketSymbol + ":", error);
            }
          }));
        }
      } finally {
        running = false;
      }
    };

    const start = () => {
      if (cancelled || document.visibilityState !== "visible" || timer !== undefined) return;
      void scanDeviceWorkspace();
      timer = window.setInterval(() => { void scanDeviceWorkspace(); }, 30000);
    };
    const stop = () => {
      if (timer !== undefined) { window.clearInterval(timer); timer = undefined; }
    };
    const onVisibility = () => {
      if (document.visibilityState === "visible") { void scanDeviceWorkspace(); start(); }
      else stop();
    };
    start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [activeWorkspaceId]);

  useEffect(() => {
    if (activeTab !== "trade" || !activeWorkspaceId) return;
    let cancelled = false;
    const loadTradeHistory = async () => {
      try {
        const items = await fetchCompleteServerTradeHistory();
        if (!cancelled) {
          setTradeHistory(items);
          setTradeHistoryStatus(items.length ? "Device-local trade history loaded." : "No executed trades are saved on this device.");
        }
      } catch (error) {
        if (!cancelled) setTradeHistoryStatus(error instanceof Error ? error.message : "Local trade history is unavailable.");
      }
    };
    void loadTradeHistory();
    const timer = window.setInterval(() => { void loadTradeHistory(); }, 15000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [activeWorkspaceId, activeTab]);

  useEffect(() => {
    // News is event-driven: backend scans publisher feeds and emits SSE updates.
    // Keep this channel independent from market candle/signal refresh cadence.
    let stream: EventSource | null = null
    const onNews = () => {
      if (document.visibilityState === 'visible') window.dispatchEvent(new Event('tradesight:feed-refresh'))
    }
    const connect = () => {
      if (document.visibilityState !== 'visible' || stream) return
      stream = new EventSource(API + '/api/v1/opportunities/news/stream')
      stream.addEventListener('news', onNews)
      stream.onerror = () => {
        // EventSource automatically reconnects; manual refresh remains available.
      }
    }
    const disconnect = () => {
      if (!stream) return
      stream.removeEventListener('news', onNews)
      stream.close()
      stream = null
    }
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') disconnect()
      else connect()
    }
    connect()
    document.addEventListener('visibilitychange', handleVisibilityChange)
    return () => {
      disconnect()
      document.removeEventListener('visibilitychange', handleVisibilityChange)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    let refreshTimer: number | undefined
    const loadOpportunities = async () => {
      if (cancelled || opportunityRequestInFlight.current || document.visibilityState !== 'visible') return
      opportunityRequestInFlight.current = true
      try {
        const response = await fetch(API + '/api/v1/opportunities/news?limit=80', { cache: 'no-store' })
        const raw = await response.text()
        let json: { status?: string; updated_at?: string; items?: OpportunityItem[]; feeds?: Array<{source: string; status: string}> }
        try { json = raw ? JSON.parse(raw) : {} } catch { throw new Error('Tech and careers feed returned an invalid response (' + response.status + ').') }
        if (!response.ok) throw new Error('Tech and careers feed error ' + response.status)
        if (!cancelled) {
          const items = Array.isArray(json.items) ? json.items.filter((item: any) => item && typeof item === 'object' && typeof item.title === 'string' && typeof item.url === 'string') : []
          // Never blank the Android news panels when a live refresh temporarily returns an empty list.
          if (items.length) {
            setOpportunityItems(previous => {
              const merged = new Map(previous.map(item => [item.id, item]))
              items.forEach(item => merged.set(item.id, item))
              const next = Array.from(merged.values())
                .sort((a, b) => new Date(b.published_at || '').getTime() - new Date(a.published_at || '').getTime())
                .slice(0, 120)
              writeAppCache('goldsight-opportunity-news-cache', { saved_at: json.updated_at || new Date().toISOString(), items: next })
              return next
            })
          } else {
            try {
              const cached = JSON.parse(window.localStorage.getItem('goldsight-opportunity-news-cache') || 'null') as { items?: OpportunityItem[] } | null
              if (Array.isArray(cached?.items) && cached.items.length) setOpportunityItems(current => current.length ? current : cached.items!)
            } catch { /* storage may be unavailable */ }
          }
        }
      } catch (error) {
        // Keep the last usable list on network/CORS errors instead of silently clearing the feed.
        try {
          const cached = JSON.parse(window.localStorage.getItem('goldsight-opportunity-news-cache') || 'null') as { items?: OpportunityItem[] } | null
          if (Array.isArray(cached?.items) && cached.items.length) setOpportunityItems(current => current.length ? current : cached.items!)
        } catch { /* storage may be unavailable */ }
        console.warn('Tech and careers news refresh failed:', error)
      } finally {
        opportunityRequestInFlight.current = false
      }
    }
    const startPolling = () => {
      if (cancelled || document.visibilityState !== 'visible' || refreshTimer !== undefined) return
      void loadOpportunities()
      refreshTimer = window.setInterval(() => { void loadOpportunities() }, 30000)
    }
    const stopPolling = () => {
      if (refreshTimer !== undefined) { window.clearInterval(refreshTimer); refreshTimer = undefined }
    }
    const refreshListener = () => { if (document.visibilityState === 'visible') void loadOpportunities() }
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') stopPolling()
      else startPolling()
    }
    window.addEventListener('tradesight:feed-refresh', refreshListener)
    document.addEventListener('visibilitychange', handleVisibilityChange)
    startPolling()
    return () => {
      cancelled = true
      stopPolling()
      window.removeEventListener('tradesight:feed-refresh', refreshListener)
      document.removeEventListener('visibilitychange', handleVisibilityChange)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    // Hydrate the headlines immediately from the last successful response. This
    // keeps the News tab populated while the live request is in flight or offline.
    try {
      const cached = JSON.parse(window.localStorage.getItem('goldsight-fundamental-news-cache') || 'null') as { saved_at?: string; items?: FundamentalItem[] } | null
      if (Array.isArray(cached?.items) && cached.items.length) {
        setFundamentalItems(current => current.length ? current : cached.items!)
        const cachedAt = cached.saved_at ? new Date(cached.saved_at).toLocaleString() : 'previously'
        setFundamentalStatus(`Showing ${cached.items.length} saved headlines from ${cachedAt} while news sources refresh.`)
      }
    } catch { /* ignore invalid or unavailable cache */ }
    const loadFundamentals = async (forceRefresh = false) => {
      if (fundamentalRequestInFlight.current) return
      fundamentalRequestInFlight.current = true
      if (!cancelled) setFundamentalRefreshing(true)
      try {
        const refreshQuery = forceRefresh ? '&refresh=true' : ''
        const response = await fetch(`${API}/api/v1/fundamentals/news?all=true${refreshQuery}`, { cache: 'no-store' })
        const raw = await response.text()
        let json: { status: string; updated_at: string; items: FundamentalItem[]; feeds: Array<{source: string; status: string; count: number; error?: string | null}>; refresh_in_progress?: boolean; refresh_last_error?: string | null; africa_feed_health?: Record<string, AfricaFeedHealth>; africa_feed_coverage?: { country_count: number; covered_country_count: number; coverage_gap_country_codes: string[] }; note?: string }
        try { json = raw ? JSON.parse(raw) : {} as typeof json } catch { throw new Error(`Fundamental feed returned an invalid response (${response.status}).`) }
        if (!response.ok) throw new Error(`Fundamental feed error ${response.status}`)
        if (!cancelled) {
          const items = Array.isArray(json.items) ? json.items : []
          // Merge by stable article ID; partial or empty provider snapshots cannot
          // erase items already fetched in this session or restored from local cache.
          if (items.length) setFundamentalItems(previous => {
            const merged = new Map(previous.map(item => [item.id, item]))
            items.forEach(item => merged.set(item.id, item))
            return Array.from(merged.values())
              .sort((a, b) => new Date(b.published_at || '').getTime() - new Date(a.published_at || '').getTime())
          })
          if (items.length) {
            // The merged state is persisted by the snapshot effect; do not overwrite it with a partial response.
          }
          if (json.africa_feed_health && typeof json.africa_feed_health === 'object' && Object.keys(json.africa_feed_health).length) setAfricaFeedHealth(json.africa_feed_health)
          if (json.africa_feed_coverage && typeof json.africa_feed_coverage === 'object') setAfricaFeedCoverage(json.africa_feed_coverage)
          const liveFeeds = (json.feeds || []).filter(feed => feed.status === 'LIVE').length
          const offlineFeeds = (json.feeds || []).filter(feed => feed.status === 'OFFLINE').length
          const updatedLabel = json.updated_at ? new Date(json.updated_at).toLocaleTimeString() : 'not yet updated'
          const refreshLabel = json.refresh_in_progress ? ' · refresh running' : ''
          const errorLabel = json.refresh_last_error ? ` · refresh error: ${json.refresh_last_error}` : ''
          setFundamentalStatus(items.length ? `${items.length} headlines · ${liveFeeds}/${json.feeds?.length || 0} sources updated · updated ${updatedLabel}${refreshLabel}${errorLabel}` : fundamentalItems.length ? `Latest refresh returned no headlines; keeping previously saved headlines · ${liveFeeds} sources updated, ${offlineFeeds} offline · updated ${updatedLabel}${refreshLabel}${errorLabel}` : `No headlines returned · ${liveFeeds} sources updated, ${offlineFeeds} offline · updated ${updatedLabel}${refreshLabel}${errorLabel}`)
        }
      } catch (error) {
        if (!cancelled) {
          let cached: { saved_at?: string; items?: FundamentalItem[] } | null = null
          try { cached = JSON.parse(window.localStorage.getItem('goldsight-fundamental-news-cache') || 'null') } catch { /* ignore invalid cache */ }
          if (cached?.items?.length) {
            setFundamentalItems(cached.items)
            const cachedAt = cached.saved_at ? new Date(cached.saved_at).toLocaleString() : 'previously'
            setFundamentalStatus(`News source connection failed; showing ${cached.items.length} saved headlines from ${cachedAt}.`)
          } else {
            setFundamentalStatus(error instanceof Error ? error.message : 'Fundamental news is unavailable.')
          }
        }
      } finally {
        fundamentalRequestInFlight.current = false
        if (!cancelled) setFundamentalRefreshing(false)
      }
    }
    void loadFundamentals(newsRefreshKey > 0)

    // The fast API may return an empty snapshot while its RSS refresh worker is
    // still collecting publisher feeds. Poll so the UI picks up the completed
    // snapshot without requiring the user to leave and reopen the News tab.
    let refreshTimer: number | undefined
    const stopPolling = () => {
      if (refreshTimer !== undefined) {
        window.clearInterval(refreshTimer)
        refreshTimer = undefined
      }
    }
    const startPolling = () => {
      if (cancelled || document.visibilityState !== 'visible' || refreshTimer !== undefined) return
      refreshTimer = window.setInterval(() => { void loadFundamentals(false) }, 15000)
    }
    const refreshListener = () => {
      if (document.visibilityState === 'visible') void loadFundamentals(false)
    }
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') stopPolling()
      else {
        void loadFundamentals(false)
        startPolling()
      }
    }
    window.addEventListener('tradesight:feed-refresh', refreshListener)
    document.addEventListener('visibilitychange', handleVisibilityChange)
    startPolling()
    return () => {
      cancelled = true
      stopPolling()
      fundamentalRequestInFlight.current = false
      window.removeEventListener('tradesight:feed-refresh', refreshListener)
      document.removeEventListener('visibilitychange', handleVisibilityChange)
    }
  }, [newsRefreshKey, showAllNews])

  useEffect(() => {
    // Stock intelligence is a secondary Market-tab panel; don't request its
    // provider data while the user is still on the Home dashboard.
    if (activeTab !== 'market') return
    let cancelled = false
    let refreshInFlight = false
    const loadNgx = async () => {
      if (cancelled || refreshInFlight || document.visibilityState !== 'visible') return
      refreshInFlight = true
      setNgxStatus(`Loading ${stockCountry} market data…`)
      try {
        // Nigeria has a dedicated NGX provider; other markets use the multi-country screener.
        const endpoint = stockCountry === 'NG'
          ? '/api/v1/ngx/intelligence'
          : `/api/v1/stocks/intelligence?country=${encodeURIComponent(stockCountry)}`
        // Yahoo/NGX requests can stall while the free API service or provider wakes.
        // Bound the request so the section cannot remain stuck on Loading indefinitely.
        const stockRequest = new AbortController()
        const stockTimeout = window.setTimeout(() => stockRequest.abort(), 45000)
        let response: Response
        let raw: string
        try {
          response = await fetch(`${API}${endpoint}`, { cache: 'no-store', signal: stockRequest.signal })
          raw = await response.text()
        } finally {
          window.clearTimeout(stockTimeout)
        }
        let json: any
        try { json = raw ? JSON.parse(raw) : {} } catch { throw new Error(`Stock service returned an invalid response (${response.status}).`) }
        if (!response.ok) throw new Error(json?.detail || `Stock API error ${response.status}`)
        if (!json || typeof json !== 'object' || Array.isArray(json)) throw new Error('Stock service returned an unexpected data format.')
        const normalized = stockCountry === 'NG' ? {
          ...json,
          country: stockCountry,
          currency: 'NGN',
          market: json.market && typeof json.market === 'object' ? json.market : null,
          watchlist: Array.isArray(json.watchlist) ? json.watchlist.map((stock: any) => ({
            ...stock,
            ticker: stock.symbol || stock.ticker,
            change20_pct: stock.change_percent ?? stock.change20_pct,
            technical_score: stock.analysis?.score ?? stock.technical_score,
            signal: stock.analysis?.status || stock.signal || 'WAIT — INSUFFICIENT DATA',
            trend: stock.trend || stock.analysis?.trend || 'UNKNOWN',
            reason: stock.analysis?.reason || stock.reason || 'NGX provider snapshot; no verified multi-session technical history.',
            fresh: false,
            history_bars: 0,
            holding_horizon: stock.analysis?.suggested_horizon || stock.holding_horizon || 'Not assigned',
          })) : [],
        } : {
          ...json,
          country: stockCountry,
          market: typeof json.market === 'string' ? json.market : (typeof json.market?.name === 'string' ? json.market.name : 'International market'),
          watchlist: Array.isArray(json.watchlist) ? json.watchlist : [],
        }
        // Treat provider payloads as untrusted display data. A malformed row must not
        // crash the entire Stock Intelligence section during React rendering.
        normalized.watchlist = normalized.watchlist
          .filter((stock: any) => stock && typeof stock === 'object' && !Array.isArray(stock))
          .map((stock: any) => {
            const finiteNumber = (value: unknown): number | null => {
              const number = typeof value === 'number' ? value : Number(value)
              return Number.isFinite(number) ? number : null
            }
            const textValue = (value: unknown, fallback: string): string =>
              typeof value === 'string' || typeof value === 'number' ? String(value) : fallback
            return {
              ...stock,
              ticker: textValue(stock.ticker ?? stock.symbol, 'UNKNOWN'),
              name: textValue(stock.name, textValue(stock.ticker ?? stock.symbol, 'Unknown company')),
              price: finiteNumber(stock.price),
              change20_pct: finiteNumber(stock.change20_pct),
              rsi14: finiteNumber(stock.rsi14),
              technical_score: finiteNumber(stock.technical_score),
              history_bars: finiteNumber(stock.history_bars) ?? 0,
              signal: textValue(stock.signal, 'WAIT — INSUFFICIENT DATA'),
              trend: textValue(stock.trend, 'UNKNOWN'),
              reason: textValue(stock.reason, 'No additional research notes supplied.'),
              holding_horizon: textValue(stock.holding_horizon, 'Not assigned'),
            }
          })
        if (!cancelled) {
          if (normalized.watchlist.length) setNgxData(normalized)
          else setNgxData((current: any) => current || normalized)
          setNgxStatus(normalized.note || (normalized.watchlist.length ? 'Stock data loaded' : 'No usable stock data returned for this market; saved data retained.'))

          // Display prices/technical rows immediately. Enrich company ratios and
          // dividend details in a separate request that never blocks the list.
          if (stockCountry !== 'NG' && normalized.watchlist.length) {
            const fundamentalsController = new AbortController()
            const fundamentalsTimeout = window.setTimeout(() => fundamentalsController.abort(), 30000)
            void fetch(`${API}/api/v1/stocks/fundamentals?country=${encodeURIComponent(stockCountry)}`, {
              cache: 'no-store',
              signal: fundamentalsController.signal,
            }).then(async fundamentalsResponse => {
              if (!fundamentalsResponse.ok) throw new Error(`Fundamentals request failed (${fundamentalsResponse.status})`)
              return fundamentalsResponse.json()
            }).then(fundamentalsPayload => {
              if (cancelled || fundamentalsPayload?.country !== stockCountry || !Array.isArray(fundamentalsPayload.watchlist)) return
              const byTicker = new Map(fundamentalsPayload.watchlist.map((row: any) => [String(row.ticker), row]))
              setNgxData((current: any) => {
                if (!current || current.country !== stockCountry || !Array.isArray(current.watchlist)) return current
                return {
                  ...current,
                  watchlist: current.watchlist.map((row: any) => ({
                    ...row,
                    ...(byTicker.get(String(row.ticker)) || {}),
                  })),
                }
              })
            }).catch(error => {
              if (!cancelled && error?.name !== 'AbortError') {
                console.warn('[TradeSight] Company fundamentals are unavailable; technical stock data remains visible.', error)
              }
            }).finally(() => window.clearTimeout(fundamentalsTimeout))
          }
        }
      } catch (error) {
        if (!cancelled) {
          // Retain the last successful watchlist; show an offline message separately.
          setNgxData((current: any) => current || { status: 'OFFLINE', country: stockCountry, market: stockCountry === 'NG' ? 'NGX' : 'International market', watchlist: [], currency: stockCountry === 'NG' ? 'NGN' : '—', note: error instanceof Error ? error.message : 'Stock data unavailable.' })
          setNgxStatus(error instanceof Error ? error.message : 'Stock data unavailable.')
        }      } finally {
        refreshInFlight = false
      }
    }
    let refreshTimer: number | undefined
    const startPolling = () => {
      if (cancelled || document.visibilityState !== 'visible' || refreshTimer !== undefined) return
      void loadNgx()
      refreshTimer = window.setInterval(() => { void loadNgx() }, 300000)
    }
    const stopPolling = () => {
      if (refreshTimer !== undefined) { window.clearInterval(refreshTimer); refreshTimer = undefined }
    }
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') stopPolling()
      else startPolling()    }
    startPolling()
    document.addEventListener('visibilitychange', handleVisibilityChange)
    return () => { cancelled = true; stopPolling(); document.removeEventListener('visibilitychange', handleVisibilityChange) }
  }, [stockCountry, activeTab])

  useEffect(() => {
    // Switch the visible account snapshot immediately with the workspace.
    // Reset notification baselines so old trades in the new workspace are not
    // misclassified as newly opened trades.
    const cached = activeWorkspaceId ? readAppCache<any>(demoAccountCacheKey, null) : null
    setDemoAccount(cached)
    demoTradeSnapshotInitializedRef.current = Array.isArray(cached?.trades)
    seenDemoTradeIdsRef.current = new Set(
      (Array.isArray(cached?.trades) ? cached.trades : [])
        .map((trade: any) => String(trade?.id ?? ''))
        .filter((id: string) => id.length > 0),
    )
    setDemoStatus('Loading the selected workspace trading account…')
  }, [activeWorkspaceId, demoAccountCacheKey])

  useEffect(() => {
    let cancelled = false
    let requestInFlight = false
    let interval: number | undefined
    const loadDemo = async () => {
      if (cancelled || requestInFlight || (document.visibilityState === 'hidden' && !overlayEnabled)) return
      requestInFlight = true
      const refreshVersionAtStart = demoAccountRefreshVersionRef.current
      try {
        const response = await demoApiFetch(`${API}/api/v1/demo/account`, { cache: 'no-store' })
        const json = await response.json()
        if (!response.ok) throw new Error(json.detail || 'Trading account unavailable.')
        if (!cancelled) {
          if (refreshVersionAtStart === demoAccountRefreshVersionRef.current) {
            recordDemoTradeSnapshot(json)
            setDemoAccount(json)
            writeAppCache(demoAccountCacheKey, json)
            setDemoStatus('Trading account · device-local position management')
          }
          setDemoRecorderStatus({ status: "DEVICE_LOCAL", last_error: null })
        }
      } catch (error) {
        if (!cancelled) setDemoStatus(error instanceof Error ? error.message : 'Trading account unavailable.')
      } finally {
        requestInFlight = false
      }
    }
    const startPolling = () => {
      if (cancelled || (document.visibilityState === 'hidden' && !overlayEnabled) || interval !== undefined) return
      void loadDemo()
      interval = window.setInterval(() => { void loadDemo() }, 15000)
    }
    const stopPolling = () => {
      if (interval !== undefined) { window.clearInterval(interval); interval = undefined }
    }
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden' && !overlayEnabled) stopPolling()
      else startPolling()
    }
    startPolling()
    document.addEventListener('visibilitychange', handleVisibilityChange)
    return () => {
      cancelled = true
      stopPolling()
      document.removeEventListener('visibilitychange', handleVisibilityChange)
    }
  }, [overlayEnabled, activeWorkspaceId])

  const saveDemoRisk = async (riskPct: number): Promise<number> => {
    const response = await demoApiFetch(API + '/api/v1/demo/risk?risk_pct=' + encodeURIComponent(riskPct), { method: 'POST' })
    const json = await response.json()
    if (!response.ok) throw new Error(json.detail || 'Could not update demo risk setting.')
    const savedRiskPct = Number(json.risk_per_trade_pct)
    if (!Number.isFinite(savedRiskPct) || Math.abs(savedRiskPct - riskPct) > 0.001) {
      throw new Error('The server did not confirm the requested demo risk. The previous setting was kept.')
    }
    acceptDemoAccountSnapshot(json)
    setDemoStatus('Demo risk per trade saved at ' + savedRiskPct.toFixed(2) + '%.')
    return savedRiskPct
  }

  const saveDemoMaxOpenTrades = async (maxOpenTrades: number): Promise<number> => {
    const response = await demoApiFetch(API + '/api/v1/demo/max-open-trades?max_open_trades=' + encodeURIComponent(maxOpenTrades), { method: 'POST' })
    const json = await response.json()
    if (!response.ok) throw new Error(json.detail || 'Could not update maximum open demo trades.')
    const savedLimit = Number(json.max_open_trades)
    if (!Number.isInteger(savedLimit) || savedLimit !== maxOpenTrades || savedLimit < 1 || savedLimit > 3) {
      throw new Error('The server did not confirm the requested open-trade limit. The previous setting was kept.')
    }
    acceptDemoAccountSnapshot(json)
    setDemoStatus('Maximum open demo trades saved at ' + savedLimit + '.')
    return savedLimit
  }

  const toggleDemoAutoTrade = async () => {
    if (!demoAccount || demoBusy) return
    const enabled = !Boolean(demoAccount.auto_trade)
    setDemoBusy(true)
    setDemoAutoTradeMessage('')
    try {
      const response = await demoApiFetch(API + '/api/v1/demo/automation?enabled=' + String(enabled), { method: 'POST' })
      const json = await response.json()
      if (!response.ok) throw new Error(json.detail || 'Could not update demo Auto Trade setting.')
      if (json.auto_trade !== enabled) throw new Error('The server did not confirm the demo Auto Trade change. Your previous setting remains active.')
      acceptDemoAccountSnapshot(json)
      setDemoAutoTradeMessage(enabled
        ? 'Demo Auto Trading enabled. Validated setups can open in the simulated account.'
        : 'Demo Auto Trading disabled. Setups now wait for manual approval.')
    } catch (error) {
      setDemoAutoTradeMessage(error instanceof Error ? error.message : 'Could not update demo Auto Trade setting.')
    } finally {
      setDemoBusy(false)
    }
  }

  const resetDemo = async () => {
    if (!window.confirm('Reset this workspace’s local demo account to its chosen starting balance and clear its executed demo trades? Saved setups will remain in Setup History.')) return
    setDemoBusy(true)
    try {
      const response = await demoApiFetch(`${API}/api/v1/demo/reset`, { method: 'POST' })
      const json = await response.json()
      if (!response.ok) throw new Error(json.detail || 'Could not reset this workspace trading account.')
      acceptDemoAccountSnapshot(json)
      setTradeHistory([])
      setTradeHistoryStatus('No executed demo trades yet.')
      const startingBalance = Number(json.starting_balance)
      const formattedBalance = Number.isFinite(startingBalance)
        ? new Intl.NumberFormat('en-NG', { style: 'currency', currency: 'NGN', maximumFractionDigits: 2 }).format(startingBalance)
        : 'its saved starting balance'
      setDemoStatus('This workspace was reset to ' + formattedBalance + '. Other device workspaces were left unchanged.')
    } catch (error) {
      setDemoStatus(error instanceof Error ? error.message : 'Workspace account reset failed.')
    } finally { setDemoBusy(false) }
  }

  const takeDemoSetup = async (setupId: number) => {
    if (!Number.isInteger(setupId) || demoBusy) return;
    setDemoBusy(true);
    try {
      const response = await demoApiFetch(`${API}/api/v1/demo/trades/${setupId}/take`, { method: 'POST' });
      const json = await response.json();
      if (!response.ok) throw new Error(json.detail || 'Could not open this demo trade.');
      acceptDemoAccountSnapshot(json);
      markNotificationUnread('TRADE')
      try { setTradeHistory(await fetchCompleteServerTradeHistory()) } catch {}
      setDemoStatus('Setup opened in the demo account. No broker order was sent.');
      try {
        const refreshedHistory = await fetchCompleteServerHistory();
        setHistory(previous => {
          const merged = mergeSetupHistory(refreshedHistory, previous);
          try { window.localStorage.setItem(setupHistoryCacheKey, JSON.stringify(merged)); } catch {}
          return merged;
        });
      } catch {}
    } catch (error) {
      setDemoStatus(error instanceof Error ? error.message : 'Could not open this demo trade.');
      try {
        const refreshedHistory = await fetchCompleteServerHistory();
        setHistory(previous => mergeSetupHistory(refreshedHistory, previous));
      } catch {}
    } finally { setDemoBusy(false); }
  };

  const exitDemoTrade = async (tradeId: number) => {
    if (!Number.isInteger(tradeId) || demoBusy) return;
    setDemoBusy(true);
    try {
      const response = await demoApiFetch(`${API}/api/v1/demo/trades/${tradeId}/exit`, { method: 'POST' });
      const json = await response.json();
      if (!response.ok) throw new Error(json.detail || 'Could not exit this demo trade.');
      acceptDemoAccountSnapshot(json);
      try { setTradeHistory(await fetchCompleteServerTradeHistory()) } catch {}
      setDemoStatus('Demo trade exited. No broker order was sent.');
    } catch (error) {
      setDemoStatus(error instanceof Error ? error.message : 'Could not exit this demo trade.');
    } finally { setDemoBusy(false); }
  };
  const demoMarkPrices = useMemo(() => {
    const prices: Record<string, { price: number; bid: number | null; ask: number | null; updated_at: string; provider: string | null; status: string }> = {}
    const rememberMark = (marketSymbol: string, raw: { status?: string; price?: number | null; bid?: number | null; ask?: number | null; updated_at?: string | null; provider?: string | null }) => {
      if (raw.status !== 'LIVE' || typeof raw.price !== 'number' || !Number.isFinite(raw.price) || raw.price <= 0) return
      if (!raw.updated_at || !Number.isFinite(Date.parse(raw.updated_at))) return
      const prior = prices[marketSymbol]
      if (!prior || Date.parse(raw.updated_at) > Date.parse(prior.updated_at)) {
        prices[marketSymbol] = {
          price: raw.price, bid: raw.bid ?? null, ask: raw.ask ?? null,
          updated_at: raw.updated_at, provider: raw.provider ?? null, status: raw.status,
        }
      }
    }
    // Prefer the latest valid tick; chart snapshots are a fallback only.
    for (const [marketSymbol, quote] of Object.entries(sharedProviderQuotes) as [Symbol, SharedProviderQuote][]) {
      rememberMark(marketSymbol, quote)
    }
    for (const market of Object.values(allTf) as Market[]) {
      rememberMark(market.symbol, market)
    }
    return prices
  }, [allTf, sharedProviderQuotes])
  const demoOpenTrades = (demoAccount?.trades || []).filter((trade: any) => trade.status === 'OPEN')
  const demoOpenSymbolKey = [...new Set(demoOpenTrades.map((trade: any) => String(trade.symbol || '').toUpperCase()).filter(Boolean))].sort().join('|')
  useEffect(() => {
    if ((activeTab !== 'trade' && !overlayEnabled) || !demoOpenSymbolKey) return
    const symbols = demoOpenSymbolKey.split('|') as Symbol[]
    let cancelled = false
    let inFlight = false
    let timer: number | undefined

    const refreshOpenDemoQuotes = async () => {
      if (cancelled || inFlight || (document.visibilityState !== 'visible' && !overlayEnabled)) return
      inFlight = true
      try {
        await Promise.all(symbols.map(async marketSymbol => {
          try {
            const response = await fetch(`${API}/api/v1/quotes/${marketSymbol}`, { cache: 'no-store' })
            const quote = await response.json()
            const sourceTimeMs = typeof quote.updated_at === 'string' ? Date.parse(quote.updated_at) : Number.NaN
            const ageMs = Date.now() - sourceTimeMs
            const maximumAgeMs = marketSymbol === 'BTCUSD' ? 5_000 : 30_000
            const live = response.ok &&
              quote.status === 'LIVE' &&
              typeof quote.price === 'number' && Number.isFinite(quote.price) && quote.price > 0 &&
              Number.isFinite(sourceTimeMs) && ageMs >= -5_000 && ageMs <= maximumAgeMs
            if (live) await saveLocalQuote(marketSymbol, quote)
            if (!cancelled) rememberSharedProviderQuote(marketSymbol, { ...quote, status: live ? 'LIVE' : 'OFFLINE' })
          } catch {
            if (!cancelled) rememberSharedProviderQuote(marketSymbol, {
              status: 'OFFLINE', price: null, updated_at: null, provider: null,
            })
          }
        }))
      } finally {
        inFlight = false
      }
    }

    const stop = () => {
      if (timer !== undefined) {
        window.clearInterval(timer)
        timer = undefined
      }
    }
    const start = () => {
      if (cancelled || (document.visibilityState !== 'visible' && !overlayEnabled) || timer !== undefined) return
      void refreshOpenDemoQuotes()
      const refreshInterval = document.visibilityState === 'visible' ? 2_000 : 5_000
      timer = window.setInterval(() => { void refreshOpenDemoQuotes() }, refreshInterval)
    }
    const onVisibility = () => {
      stop()
      if (document.visibilityState === 'visible' || overlayEnabled) start()
    }
    const onResume = () => {
      if (document.visibilityState === 'visible' || overlayEnabled) void refreshOpenDemoQuotes()
    }

    window.addEventListener('online', onResume)
    window.addEventListener('focus', onResume)
    window.addEventListener('offline', stop)
    document.addEventListener('visibilitychange', onVisibility)
    start()
    return () => {
      cancelled = true
      stop()
      window.removeEventListener('online', onResume)
      window.removeEventListener('focus', onResume)
      window.removeEventListener('offline', stop)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [activeTab, demoOpenSymbolKey, rememberSharedProviderQuote, overlayEnabled])

  const demoMarks = demoOpenTrades.map((trade: any) => {
    const liveMark = calculateDemoPositionMark(trade, demoMarkPrices[trade.symbol] || null)
    // The demo backend also persists its latest mark after checking the setup's
    // original provider. Use it when the browser has no current quote, but only
    // while its server timestamp remains fresh.
    return liveMark.pnl != null ? liveMark : calculateDemoStoredPositionMark(trade)
  })
  const demoMarkByTradeId = new Map<string, any>(
    demoOpenTrades.map((trade: any, index: number) => [String(trade.id), demoMarks[index]]),
  )
  const demoPnlSummary = summarizeDemoPnl(
    Number(demoAccount?.balance ?? 300000),
    Number(demoAccount?.starting_balance ?? 300000),
    demoMarks,
    demoOpenTrades.length,
  )
  const demoFreshMarkCount = demoMarks.filter((mark: any) => mark.pnl != null && mark.fresh !== false).length
  const demoLastMarkCount = demoMarks.filter((mark: any) => mark.pnl != null && mark.fresh === false).length
  const demoPnlCoverage = demoOpenTrades.length === 0
    ? 'No open positions'
    : demoLastMarkCount > 0
      ? `${demoFreshMarkCount}/${demoOpenTrades.length} live · ${demoLastMarkCount} last mark`
      : demoPnlSummary.complete
        ? `${demoPnlSummary.pricedCount}/${demoPnlSummary.totalOpen} open positions priced · estimated`
        : demoPnlSummary.available
          ? `${demoPnlSummary.pricedCount}/${demoPnlSummary.totalOpen} priced · partial estimate`
          : `0/${demoPnlSummary.totalOpen} open positions priced`
  const demoPnlApproximate = demoPnlSummary.partial || demoLastMarkCount > 0 || demoMarks.some((mark: any) => mark.reference)
  const demoPnlMarkNote = demoLastMarkCount > 0
    ? 'Last-known mark · waiting for a fresh market quote'
    : demoPnlSummary.partial
      ? 'Partial estimate · unpriced positions excluded'
      : 'Balance + floating P/L'
  const demoPnlText = (value: number | null) =>
    value == null ? '—' : `${demoPnlApproximate ? '≈' : ''}₦${fmt(value, 2)}`
  const demoEquityValue = typeof demoAccount?.equity === 'number' && Number.isFinite(demoAccount.equity)
    ? demoAccount.equity
    : demoPnlSummary.equity
  const demoEquityText = demoPnlText(demoEquityValue)
  const overlayBalanceText = `₦${fmt(Number(demoAccount?.balance ?? 300000), 2)}`
  const overlayEquityText = demoEquityValue == null ? '—' : demoEquityText
  const overlayActivePnlText = demoPnlText(demoPnlSummary.floatingPnl)
  const overlayOpenTrades = demoOpenTrades.slice(0, 3).map((trade: any) => {
    const mark = demoMarkByTradeId.get(String(trade.id))
    const pnl = typeof mark?.pnl === 'number' && Number.isFinite(mark.pnl) ? mark.pnl : null
    return {
      symbol: String(trade.symbol || 'Unknown').toUpperCase(),
      side: String(trade.side || '').toUpperCase(),
      volume: trade.lot_size ?? trade.volume ?? null,
      pnlText: pnl == null ? '—' : demoPnlText(pnl),
      pnlValue: pnl,
    }
  })
  const overlayOpenTradesJson = JSON.stringify(overlayOpenTrades)

  const nigeriaFxRateSummary = typeof nigeriaFxSummary.rate === 'number'
    ? '₦' + nigeriaFxSummary.rate.toLocaleString('en-NG', { minimumFractionDigits: 2, maximumFractionDigits: 4 })
    : '—'
  const nigeriaFxMetaSummary = nigeriaFxSummary.date
    ? (nigeriaFxSummary.cacheFallback ? 'Last saved CBN NFEM fixing' : 'CBN NFEM publication') + ' · ' + nigeriaFxSummary.date + ' · Volume-weighted average'
    : 'Latest CBN NFEM fixing unavailable'
  const current = data?.symbol === symbol && data?.timeframe === timeframe
    ? data
    : allTf[timeframe]?.symbol === symbol
      ? allTf[timeframe]
      : null
  const marketState = marketDisplayState(current, marketSessions[symbol])
  const marketClosed = marketState === 'MARKET_CLOSED'
  const quoteAgeNow = useQuoteAgeClock()
  const sharedProviderQuote = sharedProviderQuotes[symbol]
  const sharedProviderQuoteTimestamp = sharedProviderQuote?.updated_at ? Date.parse(sharedProviderQuote.updated_at) : Number.NaN
  const sharedProviderQuoteAgeSeconds = Number.isFinite(sharedProviderQuoteTimestamp) ? (quoteAgeNow - sharedProviderQuoteTimestamp) / 1000 : Number.POSITIVE_INFINITY
  const isLive = !marketClosed && sharedProviderQuote?.status === 'LIVE' && sharedProviderQuote.price != null &&
    sharedProviderQuoteAgeSeconds >= -5 && sharedProviderQuoteAgeSeconds <= 30
  // Liquidity Delivery is symbol-wide batch research. Always read it from
  // the refreshed 5M batch snapshot, not whichever chart timeframe is selected.
  const liquidityBatchMarket = allTf['5m']?.symbol === symbol ? allTf['5m'] : current
  const currentLiquidityDelivery = liquidityBatchMarket?.symbol === symbol && liquidityBatchMarket?.liquidity_delivery?.symbol === symbol
    ? liquidityBatchMarket.liquidity_delivery
    : null
  const liveLiquidityDelivery = currentLiquidityDelivery?.status === 'RESEARCH_CANDIDATE'
    && Number.isFinite(currentLiquidityDelivery.entry)
    && Number.isFinite(currentLiquidityDelivery.stop_loss)
    && Array.isArray(currentLiquidityDelivery.take_profits)
    && currentLiquidityDelivery.take_profits.length === 4
    && currentLiquidityDelivery.take_profits.every(Number.isFinite)
    && Array.isArray(currentLiquidityDelivery.rr)
    && currentLiquidityDelivery.rr.length === 4
    && currentLiquidityDelivery.rr.every(Number.isFinite)
    ? currentLiquidityDelivery
    : null
  useEffect(() => {
    if (!liveLiquidityDelivery) return
    const nextStamp = Date.parse(liveLiquidityDelivery.analysis_time || liveLiquidityDelivery.signal_time || '')
    if (!Number.isFinite(nextStamp)) return
    const existing = liquidityDeliverySnapshots[symbol]
    const previousStamp = Date.parse(existing?.data?.analysis_time || existing?.data?.signal_time || existing?.saved_at || '')
    if (Number.isFinite(previousStamp) && nextStamp <= previousStamp) return
    const nextSnapshot: LiquidityDeliverySnapshot = {
      data: liveLiquidityDelivery,
      saved_at: new Date(nextStamp).toISOString(),
    }
    setLiquidityDeliverySnapshots(previous => {
      const next = { ...previous, [symbol]: nextSnapshot }
      writeAppCache('goldsight-v1-liquidity-delivery-last-generated-v1', next)
      return next
    })
  }, [symbol, liveLiquidityDelivery, liquidityDeliverySnapshots])
  const liveLiquidityReference = currentLiquidityDelivery
    && Number.isFinite(currentLiquidityDelivery.reference_price)
    ? {
        price: Number(currentLiquidityDelivery.reference_price),
        price_basis: currentLiquidityDelivery.price_basis || 'UNKNOWN',
        reference_timeframe: currentLiquidityDelivery.reference_timeframe || null,
        analysis_time: currentLiquidityDelivery.analysis_time || '',
      }
    : null
  useEffect(() => {
    if (!liveLiquidityReference || !liveLiquidityReference.analysis_time) return
    const nextStamp = Date.parse(liveLiquidityReference.analysis_time)
    if (!Number.isFinite(nextStamp)) return
    const existing = liquidityReferenceSnapshots[symbol]
    const previousStamp = Date.parse(existing?.analysis_time || '')
    if (Number.isFinite(previousStamp) && nextStamp <= previousStamp) return
    setLiquidityReferenceSnapshots(previous => {
      const next = { ...previous, [symbol]: liveLiquidityReference }
      writeAppCache('goldsight-v1-liquidity-reference-v1', next)
      return next
    })
  }, [symbol, liveLiquidityReference, liquidityReferenceSnapshots])
  const cachedLiquidityReference = liquidityReferenceSnapshots[symbol]
  const cachedLiquidityDelivery = liquidityDeliverySnapshots[symbol]
  const displayedLiquidityDelivery = liveLiquidityDelivery || cachedLiquidityDelivery?.data || null

  // If the batch response is temporarily missing, render truthful diagnostics
  // from the already-cached candles. This fallback never creates DOL, POI,
  // entry, stop-loss or target prices.
  const localLiquidityDiagnostics = useMemo<LiquidityDeliveryResearch>(() => {
    const nowSeconds = Date.now() / 1000
    const alignment: Record<string, {trend: string; status: string; candles: number; required_candles: number}> = {}
    const counts: Record<string, number> = {}
    const available: string[] = []
    const usable: string[] = []
    const missing: string[] = []
    for (const tf of ['1M','1w','1d','4h'] as ContextTF[]) {
      const market = allTf[tf]?.symbol === symbol ? allTf[tf] : null
      const bars = (market?.candles || []).filter(candle =>
        Number.isFinite(Number(candle.time)) &&
        timeframeCloseSeconds(Number(candle.time), tf) <= nowSeconds &&
        candle.closed !== false &&
        [candle.open,candle.high,candle.low,candle.close].every(value => Number.isFinite(Number(value)) && Number(value) > 0)
      )
      const count = bars.length
      const rawTrend = String(market?.signal?.trend || 'UNKNOWN').toUpperCase()
      const trend = ['BULLISH','BEARISH','RANGE'].includes(rawTrend) ? rawTrend : 'UNKNOWN'
      const status = count < 40 ? (market ? 'INSUFFICIENT' : 'OFFLINE') : market?.status === 'LIVE' ? 'LIVE' : 'STALE'
      alignment[tf] = { trend, status, candles: count, required_candles: 40 }
      counts[tf] = count
      if (count >= 40) usable.push(tf)
      if (count >= 40 && status === 'LIVE') available.push(tf)
      if (status !== 'LIVE') missing.push(tf)
    }
    return {
      symbol, model: 'LOCAL_CACHE_DIAGNOSTICS', label: 'Cached timeframe diagnostics',
      status: 'WAITING_FOR_DATA', side: null, research_only: true, execution_enabled: false,
      entry: null, stop_loss: null, take_profits: [], rr: [],
      timeframe_alignment: alignment,
      data_coverage: { minimum_candles_per_timeframe: 40, available_timeframes: available, usable_timeframes: usable, missing_timeframes: missing, candle_counts: counts },
      primary_dol: null, secondary_dol: null, poi: null,
      confirmation: { confirmed: false, reason: 'Server-side liquidity mapping has not returned. Cached candles are shown for diagnostics only.' },
      reasons: ['Local candle snapshots are being used for continuity only; no server-confirmed liquidity map is available.'],
      pending_conditions: missing.length
        ? ['Waiting for fresh completed candles on: ' + missing.map(tf => formatTimeframeLabel(tf)).join(', ') + '.']
        : ['Waiting for the server-side liquidity analysis response.'],
    }
  }, [allTf, symbol])

  // A saved broker quote or last completed saved candle may be displayed as
  // a clearly-labelled research reference, never as a live executable price.
  const localLiquidityReference = useMemo(() => {
    const quote = sharedProviderQuote
    if (quote && typeof quote.price === 'number' && Number.isFinite(quote.price) && quote.price > 0) {
      return {
        price: quote.price,
        price_basis: 'SHARED_BACKEND_QUOTE_SNAPSHOT',
        reference_timeframe: null,
        analysis_time: quote.updated_at || '',
      }
    }
    const nowSeconds = Date.now() / 1000
    let latest: { close: number; closeTime: number; timeframe: ContextTF } | null = null
    for (const tf of ['1M','1w','1d','4h'] as ContextTF[]) {
      const market = allTf[tf]?.symbol === symbol ? allTf[tf] : null
      for (const candle of market?.candles || []) {
        const stamp = Number(candle.time)
        const closeTime = timeframeCloseSeconds(stamp, tf)
        const close = Number(candle.close)
        if (!Number.isFinite(stamp) || !Number.isFinite(closeTime) || closeTime > nowSeconds || candle.closed === false || !Number.isFinite(close) || close <= 0) continue
        if (!latest || closeTime > latest.closeTime) latest = { close, closeTime, timeframe: tf }
      }
    }
    return latest ? {
      price: latest.close,
      price_basis: 'LAST_SAVED_COMPLETED_CANDLE',
      reference_timeframe: latest.timeframe,
      analysis_time: new Date(latest.closeTime * 1000).toISOString(),
    } : null
  }, [allTf, symbol, sharedProviderQuote])
  const displayedLiquidityReference = liveLiquidityReference || localLiquidityReference || cachedLiquidityReference
  const displayedLiquidityResearch = currentLiquidityDelivery?.data_coverage
    ? currentLiquidityDelivery
    : (currentLiquidityDelivery?.timeframe_alignment
      ? currentLiquidityDelivery
      : displayedLiquidityDelivery || currentLiquidityDelivery || localLiquidityDiagnostics)
  const displayedLiquidityContext = displayedLiquidityResearch
  const liquidityDeliveryIsRetained = !liveLiquidityDelivery && Boolean(cachedLiquidityDelivery?.data)
  // All client sites read the same provider timestamp from the shared backend snapshot.
  // Device-local localStorage/IndexedDB timestamps are deliberately excluded.
  const displayedQuote = sharedProviderQuote
  const lastProviderUpdateAt = sharedProviderQuote?.updated_at || null
  const latestDemoChecks = (
    Array.isArray(demoRecorderStatus?.scan_diagnostics_last_poll)
      ? demoRecorderStatus.scan_diagnostics_last_poll
      : []
  ).filter((item: any) => ['BUY', 'SELL'].includes(String(item.signal_status || '').toUpperCase())).slice(-6).reverse()
  const displayedSpread = sharedProviderQuote?.spread ?? null
  const digits = priceDigitsFor(symbol)
  const trendRows = useMemo(() => (['1M', '1w', '1d', '4h'] as TF[]).map(tf => {
    const market = allTf[tf]?.symbol === symbol ? allTf[tf] : null;
    // Use the same authoritative timeframe trend in every dashboard location.
    return { tf, trend: marketTrendLabel(market) };
  }), [allTf, symbol])
  const selectedContextTrend = trendRows.find(row => row.tf === timeframe)
  const selectedTrendMarket = allTf[timeframe]?.symbol === symbol
    ? allTf[timeframe]
    : current?.symbol === symbol && current?.timeframe === timeframe ? current : null
  const selectedChartTrend = selectedContextTrend?.trend ?? marketTrendLabel(selectedTrendMarket)


  const latestSetupForUi = useMemo<{ signal: Signal; timeframe: TF | null }>(() => {
    if (marketClosed) {
      return {
        signal: {
          ...emptySignal,
          signal_fresh: false,
          trend: 'UNKNOWN',
          reasons: [`${symbol} market is closed. Fresh setups resume when its session reopens.`],
        },
        timeframe: null,
      }
    }
    // The batch endpoint scans every execution timeframe and publishes the
    // validated trade on its selected trade timeframe. Do not bind this card
    // to the chart timeframe currently selected by the user.
    const executionTimeframes: TF[] = ['1M', '1w', '1d', '4h', '2h', '1h', '45m', '30m', '15m', '5m', '1m']
    const candidates = executionTimeframes.flatMap((tf, priority) => {
      const market = allTf[tf]
      const signal = market?.signal
      const side = String(signal?.status || signal?.side || '').toUpperCase()
      if (!marketHasActionableSetup(market) || !signal || !['BUY', 'SELL'].includes(side)) return []
      const stamp = Date.parse(signal.signal_time || '')
      return [{
        signal,
        timeframe: signal.timeframe || tf,
        priority,
        timestamp: Number.isFinite(stamp) ? stamp : 0,
      }]
    })
    candidates.sort((a, b) => b.timestamp - a.timestamp || a.priority - b.priority)
    const latest = candidates[0]
    if (latest) return { signal: latest.signal, timeframe: latest.timeframe }
    return {
      signal: {
        ...emptySignal,
        signal_fresh: true,
        trend: 'UNKNOWN',
        reasons: ['No confirmed setup across the 11 chart and setup timeframes.'],
      },
      timeframe: null,
    }
  }, [allTf, marketClosed, symbol])
  const signalForUi = latestSetupForUi.signal
  const signalForUiTimeframe = latestSetupForUi.timeframe
  // Local-only V1 keeps notification preferences and delivery on this device.
  useEffect(() => {
    let active = true;
    let actionHandle: { remove: () => Promise<void> } | null = null;
    const setupLocalNotifications = async () => {
      if (!Capacitor.isNativePlatform()) {
        setPushEnabled(false);
        setPushStatus("Notification preferences are saved on this device. Remote push is disabled in local-only V1.");
        return;
      }
      try {
        await LocalNotifications.createChannel({
          id: "tradesight-local-alerts",
          name: "TradeSight local alerts",
          description: "On-device TradeSight notifications while the app is running",
          importance: 5,
          visibility: 1,
          sound: "default",
          vibration: true,
          lights: true,
          lightColor: "#27d6a0",
        });
        const permission = await LocalNotifications.checkPermissions();
        if (!active) return;
        setPushEnabled(permission.display === "granted");
        setPushStatus(permission.display === "granted"
          ? "Android local notifications are permitted. Preferences are stored on this device."
          : "Android local notification permission is not enabled.");
        actionHandle = await LocalNotifications.addListener("localNotificationActionPerformed", action => {
          const extra = action.notification.extra as Record<string, unknown> | undefined;
          openNotificationTarget(extra?.url);
        });
      } catch (error) {
        if (active) {
          setPushEnabled(false);
          setPushStatus(error instanceof Error ? error.message : "Local notification permission is unavailable.");
        }
      }
    };
    void setupLocalNotifications();
    return () => {
      active = false;
      if (actionHandle) void actionHandle.remove();
    };
  }, []);

  useEffect(() => {
    if (!Capacitor.isNativePlatform()) {
      let cancelled = false
      const restorePushSubscription = async () => {
        try {
          if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) return
          if (Notification.permission !== 'granted') {
            if (!cancelled) {
              setPushEnabled(false)
              setPushStatus('Notifications are not permitted by this browser.')
            }
            return
          }
          const registration = await navigator.serviceWorker.register('/sw.js')
          const subscription = await registration.pushManager.getSubscription()
          if (!subscription) {
            if (!cancelled) {
              setPushEnabled(false)
              setPushStatus('No device subscription found. Enable browser push notifications.')
            }
            return
          }
          const response = await demoApiFetch(`${API}/api/v1/push/subscribe`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ...subscription.toJSON(), preferences: pushPreferences })
          })
          if (!response.ok) throw new Error('Could not sync the existing device subscription with TradeSight.')
          if (!cancelled) {
            setPushEnabled(true)
            setPushStatus('This device is connected. Category approvals are controlled separately below.')
          }
        } catch (error) {
          if (!cancelled) {
            setPushEnabled(false)
            setPushStatus(error instanceof Error ? error.message : 'Could not restore push subscription.')
          }
        }
      }
      void restorePushSubscription()
      return () => { cancelled = true }
    }

    let active = true
    let handles: Array<{ remove: () => Promise<void> }> = []
    const saveNativeToken = async (token: Token) => {
      fcmTokenRef.current = token.value
      try {
        const response = await demoApiFetch(`${API}/api/v1/push/fcm/register`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ token: token.value, preferences: pushPreferences })
        })
        const result = await response.json().catch(() => ({}))
        if (!response.ok) throw new Error(result.detail || 'Could not register this Android device with TradeSight.')
        if (active) {
          setPushEnabled(true)
          setPushConnectBusy(false)
          setPushStatus('This Android device is connected to Firebase notifications.')
        }
      } catch (error) {
        if (active) {
          setPushEnabled(false)
          setPushStatus(error instanceof Error ? error.message : 'Could not register the Firebase device token.')
        }
      }
    }
    void (async () => {
      try {
        await LocalNotifications.createChannel({
          id: 'tradesight-alerts-v2',
          name: 'TradeSight priority alerts',
          description: 'High-priority trading setups, breaking market news and career updates',
          importance: 5,
          visibility: 1,
          sound: 'default',
          vibration: true,
          lights: true,
          lightColor: '#27d6a0',
        })
      } catch (error) {
        console.warn('Could not create TradeSight notification channel', error)
      }
      handles = await Promise.all([
        PushNotifications.addListener('registration', saveNativeToken),
        PushNotifications.addListener('registrationError', error => {
          if (active) {
            setPushConnectBusy(false)
            setPushEnabled(false)
            setPushStatus(`Firebase registration failed: ${error.error || 'Unknown error'}`)
          }
        }),
        PushNotifications.addListener('pushNotificationReceived', notification => {
          if (!active) return
          setPushStatus(`Notification received: ${notification.title || 'TradeSight alert'}`)
          markNotificationUnread(notification.data?.type)
          // Android does not automatically show FCM notification payloads while the
          // app is foregrounded. Re-present them through the native notification API.
          void LocalNotifications.schedule({
            notifications: [{
              id: Math.floor(Date.now() % 2147483000),
              title: notification.title || 'TradeSight alert',
              body: notification.body || 'You have a new TradeSight update.',
              // Android BigTextStyle exposes the full article preview when the
              // user expands the notification. The compact line stays concise.
              largeBody: [
                notification.body || 'You have a new TradeSight update.',
                typeof notification.data?.summary === 'string' ? notification.data.summary.trim() : '',
              ].filter(Boolean).join('\n\n'),
              summaryText: typeof notification.data?.source === 'string' && notification.data.source
                ? notification.data.source
                : 'TradeSight news preview',
              channelId: 'tradesight-alerts-v2',
              schedule: { at: new Date(Date.now() + 250) },
              sound: 'default',
              smallIcon: 'ic_stat_icon_config_sample',
              extra: notification.data || {},
            }]
          }).catch(error => setPushStatus(`Notification arrived, but Android could not display it: ${String(error)}`))
        }),
        PushNotifications.addListener('pushNotificationActionPerformed', action => {
          markNotificationUnread(action.notification.data?.type)
          openNotificationTarget(action.notification.data?.url)
        }),
        // Foreground FCM messages are re-presented as local notifications above;
        // their taps arrive through LocalNotifications, not the FCM action listener.
        LocalNotifications.addListener('localNotificationActionPerformed', action => {
          const extra = action.notification.extra as Record<string, unknown> | undefined
          openNotificationTarget(extra?.url)        }),
      ])
      // Restore the native FCM registration on app launch without prompting the
      // user again. Android returns the current token through the registration
      // listener, which syncs the connection state and device token with API.
      try {
        const permission = await PushNotifications.checkPermissions()
        if (active && permission.receive === 'granted') {
          await PushNotifications.register()
        } else if (active) {
          setPushEnabled(false)
          setPushStatus('Android notification permission is not enabled for this device.')
        }
      } catch (error) {
        if (active) {
          setPushEnabled(false)
          setPushStatus(error instanceof Error ? error.message : 'Could not restore Android push registration.')
        }
      }
    })()
    return () => {
      active = false
      handles.forEach(handle => { void handle.remove() })
    }
  }, [activeWorkspaceId])

  useEffect(() => {
    if (!Capacitor.isNativePlatform() || !overlayEnabled) return
    void TradeSightOverlay.update({
      balance: overlayBalanceText,
      equity: overlayEquityText,
      activePnl: overlayActivePnlText,
      activePnlValue: demoPnlSummary.floatingPnl == null ? '' : String(demoPnlSummary.floatingPnl),
      openTrades: overlayOpenTradesJson,
    }).catch(error => setOverlayStatus(error instanceof Error ? error.message : 'Could not update floating panel.'))
  }, [overlayEnabled, overlayBalanceText, overlayEquityText, overlayActivePnlText, demoPnlSummary.floatingPnl, overlayOpenTradesJson])


  useEffect(() => {
    if (!isAndroidNative) return
    let active = true
    const refreshStatus = async () => {
      if (!active || document.visibilityState !== 'visible') return
      try {
        const status = await TradeSightBackgroundMonitor.getStatus()
        if (active) setAndroidMonitorStatus(status)
      } catch (error) {
        if (active) setAndroidMonitorStatus(previous => ({
          ...previous,
          message: error instanceof Error ? error.message : 'Could not read Android monitoring status.',
        }))
      }
    }
    void refreshStatus()
    const timer = window.setInterval(() => { void refreshStatus() }, 15000)
    const onVisibilityChange = () => { if (document.visibilityState === 'visible') void refreshStatus() }
    document.addEventListener('visibilitychange', onVisibilityChange)
    return () => {
      active = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [isAndroidNative])

  const toggleAndroidBackgroundMonitor = async () => {
    if (!isAndroidNative) {
      setAndroidMonitorStatus(previous => ({
        ...previous, message: 'V1 Android background monitoring is available in the installed Android APK only.',
      }))
      return
    }
    if (androidMonitorBusy) return
    setAndroidMonitorBusy(true)
    try {
      if (androidMonitorStatus.running) {
        await TradeSightBackgroundMonitor.stop()
      } else {
        await TradeSightBackgroundMonitor.start()
      }
      setAndroidMonitorStatus(await TradeSightBackgroundMonitor.getStatus())
    } catch (error) {
      setAndroidMonitorStatus(previous => ({
        ...previous,
        message: error instanceof Error ? error.message : 'Could not change Android background monitoring.',
      }))
    } finally {
      setAndroidMonitorBusy(false)
    }
  }

  const toggleFloatingOverlay = async () => {
    if (!Capacitor.isNativePlatform()) {
      setOverlayStatus('Floating panel is available in the Android app only.')
      return
    }
    try {
      if (overlayEnabled) {
        await TradeSightOverlay.stop()
        setOverlayEnabled(false)
        writeAppCache('tradesight-floating-panel-enabled-v1', false)
        setOverlayStatus('Floating panel stopped.')
        return
      }
      const notificationPermission = await PushNotifications.checkPermissions()
      if (notificationPermission.receive !== 'granted') {
        const requested = await PushNotifications.requestPermissions()
        if (requested.receive !== 'granted') {
          setOverlayStatus('Allow TradeSight notifications so the Trading Account spotlight can stay in your notification panel.')
          return
        }
      }
      const permission = await TradeSightOverlay.checkPermission()
      if (!permission.granted) {
        await TradeSightOverlay.requestPermission()
        setOverlayStatus('Allow TradeSight in Android Display over other apps, then return and tap Enable floating panel again.')
        return
      }
      await TradeSightOverlay.start({
        balance: overlayBalanceText,
        equity: overlayEquityText,
        activePnl: overlayActivePnlText,
        activePnlValue: demoPnlSummary.floatingPnl == null ? '' : String(demoPnlSummary.floatingPnl),
        openTrades: overlayOpenTradesJson,
      })
      setOverlayEnabled(true)
      writeAppCache('tradesight-floating-panel-enabled-v1', true)
      setOverlayStatus('Trading Account panel is active. Use the − button to minimize it to a bubble.')
    } catch (error) {
      setOverlayStatus(error instanceof Error ? error.message : 'Could not start floating panel.')
    }
  }

  const updatePushPreference = async (category: 'setups' | 'stocks' | 'news' | 'tech_news' | 'web_development' | 'ai_news' | 'remote_jobs', enabled: boolean, newsKey?: keyof typeof pushPreferences.news) => {
    let next = pushPreferences
    if (category === 'news') {
      if (!newsKey) return
      next = { ...pushPreferences, news: { ...pushPreferences.news, [newsKey]: enabled } }
    } else if (category === 'setups') {
      next = { ...pushPreferences, setups: enabled }
    } else if (category === 'stocks') {
      next = { ...pushPreferences, stocks: enabled }
    } else {
      next = { ...pushPreferences, [category]: enabled }
    }
    setPushPreferences(next)
    try {
      window.localStorage.setItem('tradesight-push-preferences', JSON.stringify(next))
      if (Capacitor.isNativePlatform()) {
        if (!fcmTokenRef.current) return
        const response = await demoApiFetch(`${API}/api/v1/push/fcm/register`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ token: fcmTokenRef.current, preferences: next })
        })
        const result = await response.json().catch(() => ({}))
        if (!response.ok) throw new Error(result.detail || 'Could not sync notification preferences.')
        setPushStatus('Your notification choices have been saved for this Android device.')
        return
      }
      if (!('serviceWorker' in navigator) || !('PushManager' in window)) return
      const registration = await navigator.serviceWorker.register('/sw.js')
      const subscription = await registration.pushManager.getSubscription()
      if (!subscription) return
      const response = await demoApiFetch(`${API}/api/v1/push/subscribe`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...subscription.toJSON(), preferences: next })
      })
      if (!response.ok) throw new Error('Could not sync notification preferences with the server.')
      setPushStatus('Your notification choices have been saved for this device.')
    } catch (error) {
      setPushStatus(error instanceof Error ? error.message : 'Could not save notification preferences.')
    }
  }

  const enablePushNotifications = async () => {
    if (pushConnectBusy || pushEnabled) return
    setPushConnectBusy(true)
    setPushStatus('Starting device notification connection…')
    try {
      if (Capacitor.isNativePlatform()) {
        let permission = await PushNotifications.checkPermissions()
        if (permission.receive !== 'granted') permission = await PushNotifications.requestPermissions()
        let localPermission = await LocalNotifications.checkPermissions()
        if (localPermission.display !== 'granted') localPermission = await LocalNotifications.requestPermissions()
        if (permission.receive !== 'granted' || localPermission.display !== 'granted') {
          setPushStatus('Android notification permission was not granted. Enable it in Android Settings to continue.')
          setPushConnectBusy(false)
          return
        }
        setPushStatus('Connecting this Android device to Firebase…')
        await PushNotifications.register()
        return
      }
      if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
        setPushStatus('This browser does not support web push. Install/open TradeSight in Chrome on Android.')
        return
      }
      const permission = await Notification.requestPermission()
      if (permission !== 'granted') {
        setPushStatus('Notification permission was not granted.')
        setPushConnectBusy(false)
        return
      }
      const keyResponse = await fetch(`${API}/api/v1/push/public-key`, { cache: 'no-store' })
      const keyJson = await keyResponse.json()
      if (!keyResponse.ok || !keyJson.enabled || !keyJson.public_key) throw new Error(keyJson.note || 'Web Push is not fully configured on the server yet.')
      const decodeKey = (value: string) => {
        const padding = '='.repeat((4 - value.length % 4) % 4)
        const raw = atob((value + padding).replace(/-/g, '+').replace(/_/g, '/'))
        return Uint8Array.from(raw, char => char.charCodeAt(0))
      }
      const registration = await navigator.serviceWorker.register('/sw.js')
      const existingSubscription = await registration.pushManager.getSubscription()
      const subscription = existingSubscription || await registration.pushManager.subscribe({
        userVisibleOnly: true, applicationServerKey: decodeKey(keyJson.public_key)
      })
      const saveResponse = await demoApiFetch(`${API}/api/v1/push/subscribe`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...subscription.toJSON(), preferences: pushPreferences })
      })
      if (!saveResponse.ok) {
        const error = await saveResponse.json().catch(() => ({}))
        throw new Error(error.detail || 'Could not save this device subscription.')
      }
      setPushEnabled(true)
      setPushStatus('This device is subscribed to trading setup and news alerts.')
      setPushConnectBusy(false)
    } catch (error) {
      setPushStatus(error instanceof Error ? error.message : 'Could not enable push notifications.')
      setPushConnectBusy(false)
    }
  }

  const sendPushTest = async () => {
    setPushTestBusy(true)
    setPushStatus('Sending a test notification to this device…')
    try {
      if (Capacitor.isNativePlatform()) {
        if (!fcmTokenRef.current) throw new Error('This Android device has not registered with Firebase yet. Tap Connect notifications first.')
        const response = await demoApiFetch(`${API}/api/v1/push/fcm/test`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ token: fcmTokenRef.current })
        })
        const result = await response.json().catch(() => ({}))
        if (!response.ok) throw new Error(result.detail || 'Firebase test notification failed.')
        setPushStatus('Firebase accepted the test message. If TradeSight is open, it should now appear as a foreground notification; otherwise check Android notification history.')
      } else {
        if (!('serviceWorker' in navigator) || !('PushManager' in window)) throw new Error('This browser does not support Web Push.')
        const registration = await navigator.serviceWorker.register('/sw.js')
        const subscription = await registration.pushManager.getSubscription()
        if (!subscription) throw new Error('No device subscription found. Enable browser notifications again.')
        const response = await demoApiFetch(`${API}/api/v1/push/test`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(subscription)
        })
        const result = await response.json().catch(() => ({}))
        if (!response.ok) throw new Error(result.detail || 'The test notification could not be sent.')
        setPushStatus('Test notification accepted by the push provider. Check your notification shade.')
      }
    } catch (error) {
      setPushStatus(error instanceof Error ? error.message : 'Could not send the test notification.')
    } finally {
      setPushTestBusy(false)
    }
  }

  const todayLagosKey = lagosDayKey(new Date())
  const todaysTopSetups = useMemo(() => [...history]
    .filter(item => lagosDayKey(item.time) === todayLagosKey
      && (item.side === 'BUY' || item.side === 'SELL')
      && ['DETECTED','ACTIVE'].includes(String(item.status || 'DETECTED').toUpperCase())
      && item.entry != null && item.stop_loss != null)
    .sort((a, b) => {
      const confidenceA = Number.isFinite(a.confidence) ? (a.confidence as number) : -1
      const confidenceB = Number.isFinite(b.confidence) ? (b.confidence as number) : -1
      return confidenceB - confidenceA || new Date(b.time).getTime() - new Date(a.time).getTime()
    })
    .slice(0, 3), [history, todayLagosKey])
  const NEWS_RETENTION_MS = 24 * 60 * 60 * 1000
  const freshFundamentalItems = useMemo(() => fundamentalItems.filter(item => {
    if (!item.published_at) return false
    const publishedAt = new Date(item.published_at).getTime()
    const age = Date.now() - publishedAt
    return Number.isFinite(publishedAt) && age >= 0 && age < NEWS_RETENTION_MS
  }), [fundamentalItems])
  const africanCountryCodes = ['AF','DZ','AO','BJ','BW','BF','BI','CV','CM','CF','TD','KM','CD','CG','CI','DJ','EG','GQ','ER','SZ','ET','GA','GM','GH','GN','GW','KE','LS','LR','LY','MG','MW','ML','MR','MU','MA','MZ','NA','NE','NG','RW','ST','SN','SC','SL','SO','ZA','SS','SD','TZ','TG','TN','UG','ZM','ZW']
  const filteredNews = freshFundamentalItems
    .filter(item => newsCountry === 'ALL'
      || (newsCountry === 'NG' ? (item.country || '') === 'NG'
      : newsCountry === 'AF' ? africanCountryCodes.includes(item.country || '')
      : newsCountry === 'GLOBAL' ? !africanCountryCodes.includes(item.country || '')
      : (item.country || 'GLOBAL') === newsCountry))
    .filter(item => newsFocus === 'ALL' || (newsFocus === 'INCOME' ? item.income_relevance === 'INCOME' : item.impact === 'HIGH'))
    .filter(item => !newsSearchQuery.trim() || [item.title, item.summary, item.source, item.country || ''].some(value => value.toLowerCase().includes(newsSearchQuery.trim().toLowerCase())))
    .sort((a, b) => new Date(b.published_at || 0).getTime() - new Date(a.published_at || 0).getTime())

  const visibleManagedNews = filteredNews.filter(item => !hiddenNewsIds.includes(item.id) && (newsReadFilter === 'ALL' || (newsReadFilter === 'READ' ? readNewsIds.includes(item.id) : !readNewsIds.includes(item.id))))

  useEffect(() => {
    const purgeExpiredNews = () => setFundamentalItems(items => items.filter(item => {
      if (!item.published_at) return false
      const publishedAt = new Date(item.published_at).getTime()
      const age = Date.now() - publishedAt
      return Number.isFinite(publishedAt) && age >= 0 && age < NEWS_RETENTION_MS
    }))
    let timer: number | undefined
    const start = () => {
      if (document.visibilityState !== 'visible' || timer !== undefined) return
      purgeExpiredNews()
      timer = window.setInterval(purgeExpiredNews, 60_000)
    }
    const stop = () => {
      if (timer !== undefined) { window.clearInterval(timer); timer = undefined }
    }
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') start()
      else stop()
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    start()
    return () => { stop(); document.removeEventListener('visibilitychange', onVisibilityChange) }
  }, [])

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const requestedSymbol = params.get('setup')
    const requestedTf = params.get('tf')
    const requestedTime = params.get('signal_time')
    if (!requestedSymbol || !requestedTf || !requestedTime || !history.length) return
    const match = history.find(item => item.symbol === requestedSymbol && item.tf === requestedTf && item.candleTime === requestedTime)
    if (match) {
      const currentSetup = ['DETECTED','ACTIVE'].includes(String(match.status || 'DETECTED').toUpperCase())
      if (currentSetup) {
        setActiveTab('forecast')
        setSelectedSetup(match)
      } else {
        markTabViewed('trade')
        setHistoryFilter('ALL')
        setShowAllHistory(true)
      }
      window.history.replaceState({}, '', window.location.pathname)
    }
  }, [history])

  const switchMarket = (s: Symbol) => {
    setSymbol(s)
    setLastError('')
    const remembered = marketMemoryRef.current[s]
    if (remembered && Object.keys(remembered).length) {
      setAllTf(remembered)
      setData(remembered[timeframe] || remembered['15m'] || null)
      setLoading(false)
      return
    }
    const cached: Partial<Record<TF, Market>> = readCachedMarkets(s)
    setAllTf(cached)
    setData(cached[timeframe] || cached['15m'] || null)
    setLoading(!Object.keys(cached).length)
  }
  const marketOrder: Symbol[] = ['XAUUSD', 'BTCUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'USDCAD', 'USDCHF', 'NZDUSD', 'USDNGN', 'EURGBP']
  const marketLabels: Record<Symbol, string> = { XAUUSD: '✦ GOLD', BTCUSD: '₿ BITCOIN', EURUSD: '🇪🇺 EUR/USD', GBPUSD: '🇬🇧 GBP/USD', USDJPY: '🇯🇵 USD/JPY', AUDUSD: '🇦🇺 AUD/USD', USDCAD: '🇨🇦 USD/CAD', USDCHF: '🇨🇭 USD/CHF', NZDUSD: '🇳🇿 NZD/USD', USDNGN: '🇳🇬 USD/NGN', EURGBP: '🇪🇺 EUR/🇬🇧 GBP' }
  const stockOverview = stockCountry === 'NG'
    ? {
        benchmark: { name: 'NGX All-Share Index', value: ngxData?.market?.asi ?? null, change1d_pct: ngxData?.market?.pct_change ?? null },
        market_cap: ngxData?.market?.market_cap ?? null,
        advancers: ngxData?.market?.advancers ?? null,
        decliners: ngxData?.market?.decliners ?? null,
        breadth_basis: 'Full NGX market snapshot',
        volume: ngxData?.market?.volume ?? null,
        volume_basis: 'Full NGX market snapshot',
      }
    : (ngxData?.overview || {})
  const stockCurrency = ngxData?.currency || (stockCountry === 'NG' ? 'NGN' : '')
  const formatStockNumber = (value: unknown, digits = 2) => typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString('en-US', { maximumFractionDigits: digits })
    : '—'
  return <main className={`shell ${activeTab === 'home' ? 'is-home-screen' : ''}`}>
    {showLaunchScreen && <div className="tradesight-launch-screen" role="status" aria-label="Launching TradeSight"><img src="/tradesight-splash.png" alt="TradeSight — Markets Beyond Borders" /><span className="tradesight-launch-spinner" /><span className="tradesight-launch-label">Loading TradeSight...</span></div>}
    {selectedSetup && <TradeSetupChart setup={selectedSetup} theme={theme} onClose={() => setSelectedSetup(null)} />}
    <header className="topbar"><a className="brand" href="#"><span className="brand-mark"><img src="/tradesight-header-logo.png" alt="TradeSight — Markets Beyond Borders" /></span><span>TradeSight<small>REAL-TIME MARKET INTELLIGENCE</small></span></a><div className="topbar-actions"><div className={`status ${pageActive ? 'is-live' : 'is-offline'}`}><span className="dot" />{pageActive ? 'APP ACTIVE' : 'IN BACKGROUND'} <span className="divider">|</span> <span>{pageActive ? 'Market updates enabled' : 'Updates paused in background'}</span></div></div></header>
    <section className="home-dashboard" style={{display: activeTab === 'home' ? 'block' : 'none'}}>
      <div className="home-command-center">
      <section className="dashboard-welcome">
        <div className="dashboard-welcome-copy">
          <p className="eyebrow">TRADESIGHT WORKSPACE</p>
          <div className="dashboard-greeting-row">
            {profilePhoto ? <img className="dashboard-profile-avatar" src={profilePhoto} alt="Your profile" /> : <span className="dashboard-profile-avatar dashboard-profile-placeholder" aria-hidden="true">{(profileName || 'T').charAt(0).toUpperCase()}</span>}
            <div><p className="dashboard-greeting-kicker">{dashboardGreeting}</p><h1>{profileName || 'Trader'}</h1><p className="muted">Your markets, setups and trading activity in one place.</p></div>
          </div>
        </div>
      </section>
      <section className="dashboard-account-card" aria-label="Trading account summary">
        <div className="dashboard-account-top">
          <div><span>TRADING ACCOUNT</span><small>ACCOUNT EQUITY · NGN</small></div>
        </div>
        <strong className="dashboard-balance">{demoEquityText}</strong>
        <div className="dashboard-account-bottom">
          <span>Floating P/L <b className={demoPnlTone(demoPnlSummary.floatingPnl) === 'profit' ? 'positive' : demoPnlTone(demoPnlSummary.floatingPnl) === 'loss' ? 'negative' : ''}>{demoPnlText(demoPnlSummary.floatingPnl)}</b></span>
          <span>Open positions <b>{demoAccount?.open_count ?? demoOpenTrades.length}</b></span>
        </div>
        <button className="dashboard-account-connect" type="button" onClick={() => { markTabViewed('trade'); window.scrollTo({ top: 0, behavior: 'smooth' }) }}>View trading account</button>
      </section>
      </div>
      <section className="dashboard-quick-actions" aria-label="Quick access">
        <button type="button" onClick={() => markTabViewed('market')}>
          <span className="dashboard-action-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M4 19V5M4 19h17M7 15l4-4 3 2 6-7" /></svg></span><b>Market watch</b><small>Prices & market watch</small>
        </button>
        <button type="button" onClick={() => setActiveTab("forecast")}>
          <span className="dashboard-action-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M4 18h16M6 15l4-5 3 3 5-7M17 6h1v1" /></svg></span><b>Trade setups</b><small>Analysis & entry levels</small>
        </button>
        <button type="button" onClick={() => markTabViewed('trade')}>
          <span className="dashboard-action-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M4 7h16v13H4zM8 7V4h8v3M8 12h8M8 16h5" /></svg></span><b>Trading account</b><small>Positions & performance</small>
        </button>
        <button type="button" onClick={() => markTabViewed('news')}>
          <span className="dashboard-action-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M5 4h14v16H5zM8 8h8M8 12h8M8 16h5" /></svg></span><b>Market news</b><small>Nigeria, Africa & global</small>
        </button>
      </section>
      <section className="dashboard-top-setups" aria-labelledby="dashboard-top-setups-title">
        <div className="dashboard-top-setups-heading">
          <div><p className="eyebrow">SAVED SIGNALS · NIGERIA TIME</p><h2 id="dashboard-top-setups-title">Today’s Top Setups</h2><p className="muted">Your three strongest saved setups for today, ranked by setup evidence.</p></div>
          <span className="dashboard-today-count">{todaysTopSetups.length} / 3</span>
        </div>
        {todaysTopSetups.length ? <div className="dashboard-top-setups-list">
          {todaysTopSetups.map(item => <button type="button" className="dashboard-top-setup-card" key={item.key} onClick={() => { setSelectedSetup(item) }}>
            <div className="dashboard-top-setup-top">
              <div className="dashboard-top-setup-market"><span className={`dashboard-side-badge ${item.side.toLowerCase()}`}>{item.side}</span><div><b>{item.symbol}</b><small>{formatTimeframeLabel(item.tf)} · {dateFmt(item.time)}</small></div></div>
            </div>
            <div className="dashboard-top-setup-levels">
              <span>ENTRY <b>{fmt(item.entry, priceDigitsFor(item.symbol))}</b></span>
              <span>STOP LOSS <b>{fmt(item.stop_loss, priceDigitsFor(item.symbol))}</b></span>
              {item.take_profits.slice(0, 4).map((tp, index) => <span key={`${item.key}-tp${index + 1}`}>TP{index + 1} <b>{fmt(tp, priceDigitsFor(item.symbol))}</b></span>)}
            </div>
            <div className="dashboard-top-setup-footer"><span>{targetProgressLabel(item)}</span><b>View setup ↗</b></div>
          </button>)}
        </div> : <div className="dashboard-top-setups-empty"><span aria-hidden="true">⌁</span><div><b>No confirmed setups saved today</b><p>When a BUY or SELL setup is saved today, it will appear here. No signals are fabricated.</p></div></div>}
        <button type="button" className="dashboard-top-setups-action" onClick={() => setActiveTab("forecast")}>Open trade analysis ↗</button>
      </section>
      <section className="panel history-panel home-signal-history">
        <div className="panel-head"><div><p className="eyebrow">RECENT SETUPS · PRICE-TRACKED</p><h2>Setup history</h2></div><span className="history-count">{history.length} saved</span></div>
        {history.length ? <div className="home-history-list">{[...history].sort((a,b)=>new Date(b.time).getTime()-new Date(a.time).getTime()).slice(0,5).map(item => <button type="button" className="home-history-row" key={item.key} onClick={() => { setHistoryFilter('ALL'); setShowAllHistory(true); markTabViewed('trade') }}>
          <span className={item.side === 'BUY' ? 'buy' : 'sell'}>{item.side}</span>
          <b className="home-history-symbol">{item.symbol}</b>
          <span className="home-history-entry">{item.entry == null ? '—' : fmt(item.entry, priceDigitsFor(item.symbol))}</span>
          <span className={`history-outcome outcome-${(item.status || 'DETECTED').toLowerCase()}`}>{historyProgressLabel(item)}</span>
          <span className="home-history-meta">{formatTimeframeLabel(item.tf)} · {dateFmt(item.time)} <span>View history ↗</span></span>
        </button>)}</div> : <div className="history-empty">No saved setups yet. {historyStatus}</div>}
        {history.length > 5 && <button className="refresh history-toggle" onClick={() => markTabViewed('trade')}>View all</button>}
      </section>
    {activeTab === 'forecast' && <Suspense fallback={<p className="muted">Loading learning resources…</p>}><Education /></Suspense>}
</section>
    <nav className="market-tabs" aria-label="Markets" style={{display: activeTab === 'forecast' ? 'flex' : 'none'}}>{marketOrder.map(market => <button key={market} data-market-symbol={market} className={symbol === market ? 'active' : ''} onClick={() => switchMarket(market)}>{marketLabels[market]} <small>{market}</small></button>)}<button className="refresh" onClick={() => void load(true)}>↻ Refresh</button></nav>
    <section className="reference-trade-heading" style={{display: activeTab === 'forecast' ? 'flex' : 'none'}}>
      <div><p className="eyebrow">MARKET OVERVIEW</p><h1>{symbol}</h1><p>{marketLabels[symbol]}</p></div>
      <button type="button" className="reference-icon-button" onClick={() => markTabViewed('trade')} aria-label="Open trading account">⇄</button>
    </section>
    <section className="intro" style={{display: activeTab === 'forecast' ? 'flex' : 'none'}}><div><p className="eyebrow">MARKET OVERVIEW / {symbol}</p><h1>Trade the evidence.<br/><em>Not the impulse.</em></h1><p className="muted">Confirmed-candle analysis with transparent entry, risk and invalidation levels.</p></div></section>
    <section className="metrics" style={{display: activeTab === 'forecast' ? 'grid' : 'none'}}>
      <article className="metric"><span>{isLive ? `PRICE · ${symbol}` : `LAST PRICE · ${symbol}`}</span><strong className="forecast-price-value">{displayedQuote?.price != null ? fmt(displayedQuote.price, priceDigitsFor(symbol)) : '—'}</strong></article>
      <article className="metric"><span>MARKET TREND · {formatTimeframeLabel(timeframe)}</span><strong className={`trend ${trendToneClass(selectedChartTrend)}`}>{selectedChartTrend}</strong></article>
      <article className="metric"><span>SPREAD</span><strong className="forecast-spread-value">{displayedSpread != null ? fmt(displayedSpread, priceDigitsFor(symbol)) : '—'}</strong></article>
      <article className="metric"><span>LAST PROVIDER UPDATE</span><strong className="time-value">{dateFmt(lastProviderUpdateAt)}</strong></article>
    </section>
    {marketClosed && <section className="market-session-banner" style={{display: activeTab === 'forecast' ? 'flex' : 'none'}} role="status" aria-live="polite">
      <div className="market-session-banner-title"><span aria-hidden="true">⏸</span><strong>MARKET CLOSED</strong></div>
      <span>{(marketSessions[symbol]?.market_phase || current?.market_phase || 'SCHEDULED CLOSURE').replace(/_/g, ' ')}</span>
      {(marketSessions[symbol]?.next_open_at || current?.next_open_at) && <span>Next open · {dateFmt(marketSessions[symbol]?.next_open_at || current?.next_open_at || null)}</span>}
    </section>}
    <section className="panel" style={{display: activeTab === 'forecast' ? 'block' : 'none'}}>
      <div className="panel-head">
        <div><p className="eyebrow">PRICE ACTION</p><h2>{`${({XAUUSD:'Gold',BTCUSD:'Bitcoin',EURGBP:'Euro / British Pound',EURUSD:'Euro / US Dollar',GBPUSD:'British Pound / US Dollar',USDJPY:'US Dollar / Japanese Yen',AUDUSD:'Australian Dollar / US Dollar',USDCAD:'US Dollar / Canadian Dollar',USDCHF:'US Dollar / Swiss Franc',NZDUSD:'New Zealand Dollar / US Dollar',USDNGN:'US Dollar / Nigerian Naira'} as Partial<Record<Symbol,string>>)[symbol] || symbol} candlestick chart`}</h2></div>
        <div className="timeframes">{(['1m', '5m', '15m', '30m', '45m', '1h', '2h', '4h', '1d', '1w', '1M'] as TF[]).map(tf => <button key={tf} className={timeframe === tf ? 'selected' : ''} onClick={() => setTimeframe(tf)}>{formatTimeframeLabel(tf)}</button>)}</div>
      </div>
      <div className="chart-label"><span><b className="legend-dot" /> {symbol} · {formatTimeframeLabel(timeframe)}</span></div>
      {current?.candles?.length ? <PriceChart data={current.candles} digits={digits} theme={theme} livePrice={displayedQuote?.price ?? null} livePriceState={isLive ? 'LIVE' : 'STALE'} livePriceProvider={displayedQuote?.provider} candleProvider={current?.provider} /> : <div className="chart" aria-label="Chart unavailable" />}
      {isLive && <p className="chart-foot">{`Last update: ${dateFmt(lastProviderUpdateAt)} · Source: ${displayedQuote?.provider || current?.provider}`}</p>}
    </section>
    
    <section className="bottom-grid" style={{display: activeTab === 'forecast' ? 'grid' : 'none'}}><SignalCard signal={signalForUi} digits={digits} symbol={symbol} signalTimeframe={signalForUiTimeframe} timeframeCandidates={current?.timeframe_candidates} developingZoneOpportunities={current?.developing_zone_opportunities} setupCapacity={current?.setup_capacity} />
      <section className="panel insight"><p className="eyebrow">MULTI-TIMEFRAME CONTEXT</p><h2>Trend alignment</h2>
        {trendRows.map(row => <div className="context-row" key={row.tf}><span>{formatTimeframeLabel(row.tf)}</span><b className={row.trend === 'RANGE' ? 'neutral' : row.trend.toLowerCase()}>{row.trend}</b></div>)}
        
        <div className="context-row"><span>Active signal method</span><b>Rule-based SMC baseline</b></div><div className="context-row"><span>Parallel research</span><b>Liquidity Delivery · non-executing</b></div><div className="context-row"><span>Order execution</span><b>Disabled</b></div>
        <details><summary>Analysis details</summary><p>Rule-based signal alignment is a scoring method, not a calibrated probability of profit.</p></details>
      </section>
    </section>
    <section className="instrument-cycle-host" style={{display: activeTab === 'forecast' ? 'block' : 'none'}}>
      {activeTab === 'forecast' && <Suspense fallback={<section className="panel history-panel"><p className="muted">Loading cycle analysis…</p></section>}>
        {symbol === 'XAUUSD'
          ? <GoldCycleIndex />
          : <MultiAssetCycleIndex key={symbol} symbol={symbol as import('./multiAssetCycleLocal').MciSymbol} />}
      </Suspense>}
    </section>
    <section className="panel liquidity-delivery-panel" style={{display: activeTab === 'forecast' ? 'block' : 'none'}}>
      <div className="panel-head">
        <div><p className="eyebrow">PARALLEL STRATEGY RESEARCH</p><h2>Liquidity Delivery</h2><p className="muted">Top-down map → primary/secondary liquidity → POI revisit → 5M confirmation.</p></div>
        <span className={`liquidity-delivery-state ${currentLiquidityDelivery?.status === 'RESEARCH_CANDIDATE' ? 'candidate' : ''}`}>{(currentLiquidityDelivery?.status || displayedLiquidityDelivery?.status || 'WAITING_FOR_DATA').replace(/_/g,' ')}</span>
      </div>
      {displayedLiquidityDelivery && <p className={`liquidity-delivery-retained ${liquidityDeliveryIsRetained ? 'is-retained' : 'is-fresh'}`}>
        {liquidityDeliveryIsRetained
          ? `LAST GENERATED · ${dateFmt(cachedLiquidityDelivery?.data?.analysis_time || cachedLiquidityDelivery?.data?.signal_time || cachedLiquidityDelivery?.saved_at || null)} · Retained for ${symbol}; not a fresh signal.`
          : `NEW RESEARCH PRICE · ${dateFmt(displayedLiquidityDelivery.analysis_time || displayedLiquidityDelivery.signal_time || null)}`}
      </p>}
      <div className="liquidity-delivery-reference">
        <small>RESEARCH REFERENCE PRICE</small>
        <b>{fmt(displayedLiquidityReference?.price, digits)}</b>
        <span>{liveLiquidityReference
          ? (liveLiquidityReference.price_basis === 'LIVE_QUOTE'
            ? 'Current verified quote'
            : `Last completed ${(liveLiquidityReference.reference_timeframe ? formatTimeframeLabel(liveLiquidityReference.reference_timeframe) : String(liveLiquidityReference.price_basis).replace('LAST_COMPLETED_','').replace('_CLOSE','').toUpperCase())} close · research only`)
          : displayedLiquidityReference?.price_basis === 'SAVED_QUOTE_SNAPSHOT'
            ? 'Saved verified quote snapshot · context only, not a current quote'
            : displayedLiquidityReference?.price_basis === 'LAST_SAVED_COMPLETED_CANDLE'
              ? `Last saved completed ${formatTimeframeLabel(displayedLiquidityReference.reference_timeframe || 'market')} close · research only`
              : displayedLiquidityReference ? 'Retained reference · not a current quote' : 'Waiting for a valid completed candle or live quote'}</span>
      </div>
      <div className="liquidity-delivery-alignment">
        {(['1M','1w','1d','4h'] as const).map(tf => {
          const item = displayedLiquidityContext?.timeframe_alignment?.[tf]
          const trend = item?.trend && item.trend !== 'UNKNOWN' ? item.trend : '—'
          return <div className="liquidity-delivery-frame" key={tf}><small>{formatTimeframeLabel(tf)}</small><b className={trend === 'BULLISH' ? 'bullish' : trend === 'BEARISH' ? 'bearish' : 'neutral'}>{trend}</b><span style={{display:'block',fontSize:8,opacity:0.7,marginTop:3}}>{item?.status || 'NO DATA'}{typeof item?.candles === 'number' ? ` · ${item.candles}/${item.required_candles || 40}` : ''}</span></div>
        })}
      </div>
      <div className="liquidity-delivery-objectives">
        {[{title:'PRIMARY DOL',pool:displayedLiquidityResearch?.primary_dol},{title:'SECONDARY DOL',pool:displayedLiquidityResearch?.secondary_dol}].map(item => <div className="liquidity-delivery-objective" key={item.title}>
          <small>{item.title}</small>
          {item.pool ? <><b>{item.pool.pool_type.replace(/_/g,' ')}</b><strong>{fmt(item.pool.lower,digits)} – {fmt(item.pool.upper,digits)}</strong><span>Reference {fmt(item.pool.level,digits)} · {item.pool.pivot_count} pivot(s)</span></> : <span>Not mapped yet</span>}
        </div>)}
      </div>
      <div className="liquidity-delivery-poi">
        <small>POINT OF INTEREST</small>
        {displayedLiquidityResearch?.poi ? <><b>{displayedLiquidityResearch.poi.type.replace(/_/g,' ')} · {formatTimeframeLabel(displayedLiquidityResearch.poi.source_timeframe)}</b><span>{fmt(displayedLiquidityResearch.poi.lower,digits)} – {fmt(displayedLiquidityResearch.poi.upper,digits)} · Strength {displayedLiquidityResearch.poi.strength_score}/100 · {displayedLiquidityResearch.poi.distance_atr} ATR away</span></> : <span>Waiting for a nearby confirmed supply/demand zone.</span>}
      </div>
      <div className="liquidity-delivery-confirmation">
        <small>5M EXECUTION CONFIRMATION</small>
        <b>{displayedLiquidityResearch?.confirmation?.confirmed ? (displayedLiquidityResearch?.confirmation?.trigger || 'CONFIRMED').replace(/_/g,' ') : 'WAITING'}</b>
        <span>{displayedLiquidityResearch?.confirmation?.reason || 'Waiting for a POI revisit and completed-candle confirmation.'}</span>
      </div>
      {Boolean(displayedLiquidityDelivery) && <div className="liquidity-delivery-levels">
        <div><small>RESEARCH ENTRY</small><b>{fmt(displayedLiquidityDelivery?.entry,digits)}</b></div>
        <div><small>INVALIDATION / SL</small><b>{fmt(displayedLiquidityDelivery?.stop_loss,digits)}</b></div>
        {displayedLiquidityDelivery?.take_profits.map((target,index) => <div key={index}><small>TP{index+1} · {displayedLiquidityDelivery?.rr?.[index] ?? '—'}R</small><b>{fmt(target,digits)}</b></div>)}
      </div>}

    </section>
    <section className="reference-markets-screen" style={{display: activeTab === 'market' ? 'block' : 'none'}}>
      <div className="reference-screen-heading"><div><p className="eyebrow">MARKET WATCH</p><h1>Markets</h1><p>Track your favourite instruments in real time.</p></div><button type="button" className="reference-icon-button" aria-label="Refresh market prices" onClick={() => { void load(true); void homeMarketsRefreshRef.current?.() }}>↻</button></div>
      <label className="reference-market-search"><span>⌕</span><input value={marketSearch} onChange={event => setMarketSearch(event.target.value)} placeholder="Search instruments" aria-label="Search instruments" /></label>
      <div className="reference-market-categories" role="group" aria-label="Market category">
        {[{id:'ALL',label:'Watchlist'},{id:'FOREX',label:'Forex'},{id:'COMMODITIES',label:'Commodities'}].map(item => <button key={item.id} type="button" className={marketCategory === item.id ? 'selected' : ''} onClick={() => setMarketCategory(item.id as typeof marketCategory)}>{item.label}</button>)}
      </div>
      <div className="reference-market-list">
        {(['XAUUSD','BTCUSD','EURGBP','EURUSD','GBPUSD','USDJPY','AUDUSD','USDCAD','USDCHF','NZDUSD','USDNGN'] as Symbol[])
          .filter(item => marketCategory === 'ALL' || (marketCategory === 'COMMODITIES' ? item === 'XAUUSD' || item === 'BTCUSD' : item !== 'XAUUSD' && item !== 'BTCUSD'))
          .filter(item => !marketSearch.trim() || item.toLowerCase().includes(marketSearch.trim().toLowerCase()) || ({XAUUSD:'gold',BTCUSD:'bitcoin',EURGBP:'euro pound',EURUSD:'euro dollar',GBPUSD:'pound dollar',USDJPY:'dollar yen',AUDUSD:'australian dollar',USDCAD:'canadian dollar',USDCHF:'swiss franc',NZDUSD:'new zealand dollar',USDNGN:'nigerian naira'} as Record<Symbol,string>)[item].includes(marketSearch.trim().toLowerCase()))
          .map(marketSymbol => {
            const sharedQuote = sharedProviderQuotes[marketSymbol]
            const price = sharedQuote?.price
            const title = ({XAUUSD:'Gold',BTCUSD:'Bitcoin',EURGBP:'Euro / British Pound',EURUSD:'Euro / US Dollar',GBPUSD:'British Pound / US Dollar',USDJPY:'US Dollar / Japanese Yen',AUDUSD:'Australian Dollar / US Dollar',USDCAD:'US Dollar / Canadian Dollar',USDCHF:'US Dollar / Swiss Franc',NZDUSD:'New Zealand Dollar / US Dollar',USDNGN:'US Dollar / Nigerian Naira'} as Record<Symbol,string>)[marketSymbol]
            return <button type="button" className="reference-market-row" key={marketSymbol} onClick={() => { switchMarket(marketSymbol); setActiveTab('forecast') }}>
              <span className={`reference-market-coin ${marketSymbol === 'BTCUSD' ? 'bitcoin' : marketSymbol === 'XAUUSD' ? 'gold' : 'fx'}`}>{marketSymbol === 'XAUUSD' ? 'Au' : marketSymbol === 'BTCUSD' ? '₿' : marketSymbol.slice(0,2)}</span>
              <span className="reference-market-name"><b>{marketSymbol}</b><small>{title}</small></span>
              <span className="reference-market-value"><b>{typeof price === 'number' ? fmt(price, priceDigitsFor(marketSymbol)) : '—'}</b></span>
              <span className="reference-market-spark" aria-hidden="true">⌁⌁⌁</span>
            </button>
          })}
        {!(['XAUUSD','BTCUSD','EURGBP','EURUSD','GBPUSD','USDJPY','AUDUSD','USDCAD','USDCHF','NZDUSD','USDNGN'] as Symbol[]).some(item => (marketCategory === 'ALL' || (marketCategory === 'COMMODITIES' ? item === 'XAUUSD' || item === 'BTCUSD' : item !== 'XAUUSD' && item !== 'BTCUSD')) && (!marketSearch.trim() || item.toLowerCase().includes(marketSearch.trim().toLowerCase()))) && marketSearch.trim() && <div className="history-empty">No instruments match “{marketSearch}”.</div>}
      </div>
      <p className="reference-market-footnote">The last confirmed price remains visible until a newer provider quote replaces it.</p>
      <button type="button" className="reference-secondary-link" onClick={() => setActiveTab('forecast')}>Open full trade analysis ↗</button>
    </section>
    <CollapsibleSection
      title="Nigeria economy"
      visible={activeTab === 'market'}
      keepMounted
      summary={
        <span className="compact-summary-nigeria">
          <span className="compact-summary-nigeria-copy">
            <span className="compact-summary-nigeria-label">OFFICIAL CBN / NFEM · USD/NGN</span>
            <strong className="compact-summary-nigeria-rate">{nigeriaFxRateSummary}</strong>
            <small>{nigeriaFxMetaSummary}</small>
          </span>
          <span className="compact-summary-nigeria-brand">
            <span aria-hidden="true">🇳🇬</span>
            <strong>NIGERIAN NAIRA</strong>
            <small>NGN</small>
          </span>
        </span>
      }
    >
      <div className="stocks-portfolio-first" style={{display: activeTab === 'market' ? 'block' : 'none'}}>
        {activeTab === 'market' && <Suspense fallback={<p className="muted">Loading market intelligence…</p>}>
          <StockPortfolio onSummaryChange={handleNigeriaFxSummaryChange} showFxCard={false} />
        </Suspense>}
      </div>
    </CollapsibleSection>
    <StockSectionErrorBoundary country={stockCountry}><CollapsibleSection title="Stock market intelligence" visible={activeTab === 'market'}><section className="panel history-panel ngx-panel" style={{display: activeTab === 'market' ? 'block' : 'none'}}>
      <div className="panel-head"><div><p className="eyebrow">GLOBAL EQUITIES · SIGNALS ONLY</p><h2>{ngxData?.flag || "🌐"} Stock Intelligence</h2></div></div>
      <div className="news-filters stock-market-filters">{[{id:"NG",label:"🇳🇬 Nigeria"},{id:"US",label:"🇺🇸 USA"},{id:"GB",label:"🇬🇧 UK"},{id:"CA",label:"🇨🇦 Canada"},{id:"ZA",label:"🇿🇦 South Africa"},{id:"IN",label:"🇮🇳 India"},{id:"DE",label:"🇩🇪 Germany"},{id:"AU",label:"🇦🇺 Australia"}].map(x=><button key={x.id} className={stockCountry===x.id?"selected":""} type="button" onClick={()=>{ if (stockCountry !== x.id) { setNgxData(null); setNgxStatus(`Loading ${x.id} market data…`); setStockCountry(x.id) } }}>{x.label}</button>)}</div>
      <div className="metrics ngx-metrics">
        <article className="metric"><span>{stockOverview.benchmark?.name || 'BENCHMARK INDEX'}</span><strong>{formatStockNumber(stockOverview.benchmark?.value)}</strong><small>{stockOverview.benchmark?.change1d_pct != null ? `${Number(stockOverview.benchmark.change1d_pct).toFixed(2)}% daily` : 'Index value unavailable'}</small></article>
        <article className="metric"><span>MARKET CAPITALISATION</span><strong>{stockOverview.market_cap != null ? `${stockOverview.market_cap_currency || stockCurrency} ${formatStockNumber(stockOverview.market_cap / (stockCountry === 'NG' ? 1e12 : 1e9))}${stockCountry === 'NG' ? 'T' : 'B'}` : '—'}</strong><small>{stockOverview.market_cap != null ? `${stockOverview.market_cap_source || 'Provider snapshot'} · ${stockOverview.market_cap_as_of || 'Latest snapshot'}${stockOverview.market_cap_exchanges ? ` · ${stockOverview.market_cap_exchanges}` : ''}` : (stockOverview.market_cap_status || 'Comparable exchange-wide figure unavailable')}</small></article>
        <article className="metric"><span>ADVANCERS / DECLINERS</span><strong>{stockOverview.advancers ?? '—'} / {stockOverview.decliners ?? '—'}</strong><small>{stockOverview.breadth_basis || 'Market breadth unavailable'}</small></article>
        <article className="metric"><span>TRADING VOLUME</span><strong>{formatStockNumber(stockOverview.volume, 0)}</strong><small>{stockOverview.volume_basis || 'Volume unavailable'}</small></article>
      </div>
      {ngxData?.watchlist?.length ? <div className="stock-list">{ngxData.watchlist.map((stock:any) => <article className="stock-card" key={stock.ticker}>
        {(() => { const ticker = String(stock.ticker || '').toUpperCase(); const logoDomain = stockLogoDomain(ticker); const brand = ticker.startsWith('GTCO') ? ['Financial services','Banking · payments · financial services'] : ticker.startsWith('ZENITH') ? ['Banking','Commercial banking · corporate and retail finance'] : ticker.startsWith('UBA') ? ['Banking','Retail · corporate · pan-African banking'] : ticker.startsWith('DANGCEM') ? ['Building materials','Cement manufacturing and distribution'] : ticker.startsWith('MTNN') || ticker.startsWith('MTN') ? ['Telecommunications','Mobile network · data · digital services'] : ticker.startsWith('SEPLAT') || ticker.startsWith('SHEL') || ticker.startsWith('BP') ? ['Energy','Oil · gas · energy production'] : ticker.startsWith('PRESCO') ? ['Agriculture','Palm oil production and agro-industrial processing'] : ticker.startsWith('AAPL') ? ['Consumer technology','Devices · software · digital services'] : ticker.startsWith('MSFT') ? ['Software & cloud','Software · cloud computing · enterprise services'] : ticker.startsWith('NVDA') ? ['Semiconductors','AI computing · GPUs · data-centre chips'] : ticker.startsWith('AMZN') ? ['E-commerce & cloud','Online retail · logistics · cloud computing'] : ticker.startsWith('GOOGL') ? ['Internet & technology','Search · advertising · cloud · AI'] : ticker.startsWith('JPM') || ticker.startsWith('HSB') || ticker.startsWith('RY') || ticker.startsWith('TD') || ticker.startsWith('HDFCBANK') || ticker.startsWith('SBK') || ticker.startsWith('CBA') || ticker.startsWith('WBC') ? ['Banking','Consumer · business · investment banking'] : ticker.startsWith('SHOP') ? ['E-commerce software','Merchant tools · online commerce platform'] : ticker.startsWith('ENB') ? ['Energy infrastructure','Pipelines · gas utilities · energy transport'] : ticker.startsWith('BHP') || ticker.startsWith('AGL') ? ['Mining & resources','Minerals · metals · natural resources'] : ticker.startsWith('AZN') || ticker.startsWith('CSL') ? ['Healthcare','Biopharmaceuticals · healthcare products'] : ticker.startsWith('ULVR') ? ['Consumer goods','Food · personal care · household brands'] : ticker.startsWith('SAP') || ticker.startsWith('TCS') || ticker.startsWith('INFY') ? ['Enterprise technology','Business software · IT consulting'] : ticker.startsWith('SIE') ? ['Industrial technology','Automation · electrification · engineering'] : ticker.startsWith('ALV') ? ['Insurance','Insurance · asset management'] : ticker.startsWith('DTE') ? ['Telecommunications','Telecom networks · connectivity'] : ticker.startsWith('RELIANCE') ? ['Energy & retail','Energy · retail · digital services'] : ticker.startsWith('NPN') ? ['Technology investment','Digital platforms · internet businesses'] : ['Public company','Listed equity · company profile']; return <div className="stock-brand-panel" style={{display:'flex',alignItems:'center',gap:14,minHeight:104,padding:'18px 20px',borderRadius:16,background:'linear-gradient(120deg, rgba(39,214,160,.16), rgba(31,54,82,.72))',border:'1px solid rgba(125,170,190,.22)'}}><div className="stock-brand-logo" aria-hidden="true"><span>{String(stock.name || stock.ticker || 'S').trim().charAt(0).toUpperCase()}</span>{logoDomain && <img src={`https://logoapi.sh/${logoDomain}.svg`} alt="" loading="lazy" decoding="async" onError={event => { event.currentTarget.style.display = 'none' }} />}</div><div style={{minWidth:0,flex:1}}><small style={{display:'block',fontSize:10,letterSpacing:1.4,color:'#70dabb',fontWeight:700,marginBottom:5}}>{brand[0].toUpperCase()}</small><b style={{display:'block',fontSize:17,color:'var(--text-primary, #f4f7fb)'}}>{stock.name}</b><span style={{display:'block',fontSize:12,color:'var(--text-secondary, #aab7c8)',marginTop:4,lineHeight:1.45}}>{brand[1]}</span></div><span style={{fontSize:12,color:'#aab7c8',fontWeight:700}}>{stockCountry}</span></div>; })()}<div className="stock-head"><div><b>{stock.ticker}</b><small>{stock.name} · {stockMarketLabel(ngxData?.market, stockCountry === 'NG' ? 'NGX' : stockCountry)}</small></div><span className={Number(stock.change20_pct) >= 0 ? 'green' : 'red'}>{stock.change20_pct == null ? '—' : `${Number(stock.change20_pct)>0?'+':''}${Number(stock.change20_pct).toFixed(2)}% / 20D`}</span></div>
        <div className="stock-numbers"><div><small>PRICE · {ngxData.currency}</small><b>{stock.price == null ? '—' : Number(stock.price).toLocaleString('en-US',{maximumFractionDigits:3})}</b></div><div><small>RSI · 14</small><b>{stock.rsi14 ?? '—'}</b></div><div><small>TECH SCORE</small><b>{stock.technical_score ?? '—'}/100</b></div></div>
        <div className="stock-verdict">{stock.signal || 'WAIT — INSUFFICIENT DATA'} · <span className={trendToneClass(stock.trend)}>{trendDirectionLabel(stock.trend)}</span></div>        <p className="score-note">{stock.reason}</p>
        <small className="score-note">{stock.fresh ? "Recent daily data" : "Saved daily data"} · {stock.history_bars} daily bars</small>
        <details className="stock-fundamental-details">
          <summary>Fundamentals, valuation & dividends</summary>
          <div className="stock-research-coverage" style={{display:'flex',alignItems:'center',justifyContent:'space-between',gap:12,margin:'10px 0',padding:'10px 12px',borderRadius:10,background:'var(--surface-muted, rgba(120,140,160,.08))'}}>
            <div><small style={{display:'block'}}>FUNDAMENTAL DATA COVERAGE</small><b>{stock.research_coverage?.available_fields ?? 0}/{stock.research_coverage?.total_fields ?? 9} metrics available</b></div>
            <b>{stock.research_coverage?.coverage_percent ?? 0}%</b>
          </div>
          <div className="stock-fundamental-grid">
            <div><small>P/E</small><b>{typeof stock.fundamentals?.pe_ratio === 'number' ? formatStockNumber(stock.fundamentals.pe_ratio) : '—'}</b></div>
            <div><small>P/B</small><b>{typeof stock.fundamentals?.pb_ratio === 'number' ? formatStockNumber(stock.fundamentals.pb_ratio) : '—'}</b></div>
            <div><small>EPS</small><b>{typeof stock.fundamentals?.eps === 'number' ? `${stock.fundamentals?.reported_currency || ngxData.currency || ''} ${formatStockNumber(stock.fundamentals.eps)}` : '—'}</b></div>
            <div><small>ROE</small><b>{typeof stock.fundamentals?.roe === 'number' ? `${formatStockNumber(stock.fundamentals.roe)}%` : '—'}</b></div>
            <div><small>NET MARGIN</small><b>{typeof stock.fundamentals?.profit_margin === 'number' ? `${formatStockNumber(stock.fundamentals.profit_margin)}%` : '—'}</b></div>
            <div><small>DEBT / EQUITY</small><b>{typeof stock.fundamentals?.debt_equity === 'number' ? formatStockNumber(stock.fundamentals.debt_equity) : '—'}</b></div>
            <div><small>DIVIDEND YIELD</small><b>{typeof stock.fundamentals?.dividend_yield === 'number' ? `${formatStockNumber(stock.fundamentals.dividend_yield)}%` : '—'}</b></div>
            <div><small>DIVIDEND / SHARE</small><b>{typeof stock.fundamentals?.dividend_per_share === 'number' ? formatStockNumber(stock.fundamentals.dividend_per_share) : '—'}</b></div>
          </div>
          <p className="stock-fundamental-status">Coverage measures provider-supplied ratio fields; it is not a company quality score or BUY recommendation.</p>
          {stock.next_dividend ? <p className="stock-dividend-next"><b>Next ex-dividend:</b> {stock.next_dividend.ex_dividend_date || stock.next_dividend.date || '—'} · <b>Pay date:</b> {stock.next_dividend.pay_date || stock.next_dividend.payment_date || '—'} · <b>Amount:</b> {stock.next_dividend.dividend_per_share == null ? '—' : `${stock.next_dividend.currency || stock.fundamentals?.reported_currency || ngxData.currency || ''} ${formatStockNumber(stock.next_dividend.dividend_per_share)}`}</p> : <p className="stock-dividend-next">No verified upcoming dividend event is currently supplied.</p>}
          {!stock.fundamentals || !Object.values(stock.fundamentals).some((value:any) => typeof value === 'number' && Number.isFinite(value)) ? <p className="stock-fundamental-status">{stock.fundamental_status === 'PENDING' ? 'Company ratios and dividend details are loading in the background. Technical data is already available.' : stock.fundamental_status === 'PLAN_REQUIRED' ? 'This NGX fundamentals feed requires a Kobo Terminal Starter plan or above.' : stock.fundamental_status === 'NOT_CONFIGURED' ? `Configure ${stockCountry === 'NG' ? 'NGX_KOBO_API_KEY' : 'FMP_API_KEY'} on the backend to load verified company ratios.` : stock.fundamental_status === 'RATE_LIMITED' ? 'The provider rate limit was reached. Cached data will be used when available.' : 'Verified company ratios are not currently available for this company.'}</p> : <small className="score-note">Source: {stock.fundamentals?.source || 'Provider'} · Period: {stock.fundamentals?.period || stock.fundamentals?.updated_at || stock.fundamentals_updated_at || 'Not supplied'}</small>}
        </details>
        <details><summary>Screening details</summary><p>Holding horizon: {stock.holding_horizon || 'Not assigned'} · Entry, stop-loss and take-profit levels are not generated in this research view.</p></details>
      </article>)}</div> : <div className="ngx-empty" aria-hidden="true" />}
      <details><summary>Stock research details</summary><p>Research screening only. Market data may be delayed; this section is not a buy recommendation.</p></details>
    </section></CollapsibleSection></StockSectionErrorBoundary>
    <section className="panel history-panel news-panel news-standalone" style={{display: activeTab === 'news' ? 'block' : 'none'}}>      <div className="panel-head" style={{marginBottom:8,alignItems:'center',gap:8}}><div style={{minWidth:0,flex:1}}><h2 style={{fontSize:18,margin:0,lineHeight:1.2}}>Market News</h2><small className="muted">Global macro & company intelligence</small></div><div style={{display:'flex',alignItems:'center',gap:7,flex:'0 0 auto'}}><span className="history-count" style={{whiteSpace:'nowrap',fontSize:11,padding:'4px 8px'}}>{fundamentalItems.length} headlines</span><button type="button" aria-label="Refresh market news" title={fundamentalRefreshing ? "Refreshing market news…" : "Refresh market news"} disabled={fundamentalRefreshing} onClick={() => setNewsRefreshKey(current => current + 1)} style={{width:34,height:34,minWidth:34,padding:0,borderRadius:10,display:'inline-flex',alignItems:'center',justifyContent:'center',fontSize:20,lineHeight:1,opacity:fundamentalRefreshing ? 0.6 : 1,cursor:fundamentalRefreshing ? 'wait' : 'pointer'}}>{fundamentalRefreshing ? '⟳' : '↻'}</button></div></div>
      
      <div className="news-filters news-region-filters news-section-tabs" role="tablist" aria-label="News categories">
        {[{id:'ALL',label:'All'},{id:'NG',label:'🇳🇬 Nigeria'},{id:'AF',label:'🌍 Africa'},{id:'GLOBAL',label:'Global'},{id:'TECH',label:'Technology'},{id:'WEB',label:'Web Dev'},{id:'AI',label:'AI'},{id:'JOBS',label:'Remote Jobs'}].map(option => <button type="button" role="tab" key={option.id} className={newsSection === option.id ? 'selected' : ''} aria-selected={newsSection === option.id} onClick={() => {
           setNewsSection(option.id as typeof newsSection);
           setShowAllNews(false);
           if (['NG', 'AF', 'GLOBAL', 'ALL'].includes(option.id)) {
             setNewsCountry(option.id);
           } else {
             setNewsCountry('ALL');
             setNewsSearchQuery('');
             setNewsReadFilter('ALL');
             setNewsFocus('ALL');
             setSelectedNewsIds([]);
           }
         }}>{option.label}</button>)}
      </div>
      {['ALL', 'NG', 'AF', 'GLOBAL'].includes(newsSection) && <>
      {(newsCountry === 'AF' || africanCountryCodes.includes(newsCountry)) && <>
        <label className="news-country-select-label" htmlFor="africa-country-select" style={{fontSize:12,margin:"6px 0",display:"block"}}>Narrow Africa by country</label>
        <select id="africa-country-select" aria-label="Filter African news by country" value={["DZ","AO","BJ","BW","BF","BI","CV","CM","CF","TD","KM","CG","CD","CI","DJ","EG","GQ","ER","SZ","ET","GA","GM","GH","GN","GW","KE","LS","LR","LY","MG","MW","ML","MR","MU","MA","MZ","NA","NE","NG","RW","ST","SN","SC","SL","SO","ZA","SS","SD","TZ","TG","TN","UG","ZM","ZW"].includes(newsCountry) ? newsCountry : ''} onChange={event => { if (!event.target.value) { setNewsCountry('AF'); return }; setNewsCountry(event.target.value); setShowAllNews(false) }}>
        <option value="">All African countries</option>
        <option value="DZ">Algeria</option>
        <option value="AO">Angola</option>
        <option value="BJ">Benin</option>
        <option value="BW">Botswana</option>
        <option value="BF">Burkina Faso</option>
        <option value="BI">Burundi</option>
        <option value="CV">Cabo Verde</option>
        <option value="CM">Cameroon</option>
        <option value="CF">Central African Republic</option>
        <option value="TD">Chad</option>
        <option value="KM">Comoros</option>
        <option value="CG">Republic of the Congo</option>
        <option value="CD">DR Congo</option>
        <option value="CI">Côte d’Ivoire</option>
        <option value="DJ">Djibouti</option>
        <option value="EG">Egypt</option>
        <option value="GQ">Equatorial Guinea</option>
        <option value="ER">Eritrea</option>
        <option value="SZ">Eswatini</option>
        <option value="ET">Ethiopia</option>
        <option value="GA">Gabon</option>
        <option value="GM">Gambia</option>
        <option value="GH">Ghana</option>
        <option value="GN">Guinea</option>
        <option value="GW">Guinea-Bissau</option>
        <option value="KE">Kenya</option>
        <option value="LS">Lesotho</option>
        <option value="LR">Liberia</option>
        <option value="LY">Libya</option>
        <option value="MG">Madagascar</option>
        <option value="MW">Malawi</option>
        <option value="ML">Mali</option>
        <option value="MR">Mauritania</option>
        <option value="MU">Mauritius</option>
        <option value="MA">Morocco</option>
        <option value="MZ">Mozambique</option>
        <option value="NA">Namibia</option>
        <option value="NE">Niger</option>
        <option value="NG">Nigeria</option>
        <option value="RW">Rwanda</option>
        <option value="ST">São Tomé and Príncipe</option>
        <option value="SN">Senegal</option>
        <option value="SC">Seychelles</option>
        <option value="SL">Sierra Leone</option>
        <option value="SO">Somalia</option>
        <option value="ZA">South Africa</option>
        <option value="SS">South Sudan</option>
        <option value="SD">Sudan</option>
        <option value="TZ">Tanzania</option>
        <option value="TG">Togo</option>
        <option value="TN">Tunisia</option>
        <option value="UG">Uganda</option>
        <option value="ZM">Zambia</option>
        <option value="ZW">Zimbabwe</option>
      </select>
      </>}
       <input aria-label="Search news headlines" placeholder="Search headlines, publishers or country…" value={newsSearchQuery} onChange={event => setNewsSearchQuery(event.target.value)} style={{width:'100%',boxSizing:'border-box',margin:'10px 0',padding:'12px 14px',borderRadius:10,border:'1px solid var(--border)',background:'var(--card-soft)',color:'var(--text)'}} />
       <div className="news-management-toolbar" style={{display:'flex',gap:8,flexWrap:'wrap',alignItems:'center',margin:'12px 0'}}>
        <div className="news-filters"><button className={newsReadFilter === 'ALL' ? 'selected' : ''} onClick={() => setNewsReadFilter('ALL')}>All</button><button className={newsReadFilter === 'UNREAD' ? 'selected' : ''} onClick={() => setNewsReadFilter('UNREAD')}>Unread <span className="news-unread-count" aria-label={`${filteredNews.filter(item => !hiddenNewsIds.includes(item.id) && !readNewsIds.includes(item.id)).length} unread headlines`}>{filteredNews.filter(item => !hiddenNewsIds.includes(item.id) && !readNewsIds.includes(item.id)).length}</span></button><button className={newsReadFilter === 'READ' ? 'selected' : ''} onClick={() => setNewsReadFilter('READ')}>Read</button></div>
        <button type="button" className="refresh news-refresh-button" aria-label="Refresh news headlines" title="Refresh news headlines" disabled={fundamentalRefreshing} onClick={() => setNewsRefreshKey(current => current + 1)} style={{display:"inline-flex",alignItems:"center",justifyContent:"center",minWidth:42,padding:"8px 12px"}}><svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" style={{animation:fundamentalRefreshing?"news-refresh-spin 1s linear infinite":"none"}}><path d="M20 7v5h-5M4 17v-5h5M5.6 9A7 7 0 0 1 17.8 6.2L20 12M4 12l2.2 5.8A7 7 0 0 0 18.4 15" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/></svg></button>
        <button className="refresh" onClick={() => { setReadNewsIds(current => [...new Set([...current, ...visibleManagedNews.map(item => item.id)])]); }}>Mark visible as read</button>
        <button className="refresh" disabled={!selectedNewsIds.length} onClick={markSelectedNewsRead}>Mark selected read ({selectedNewsIds.length})</button>
        <button className="refresh" disabled={!selectedNewsIds.length} onClick={deleteSelectedNews}>Delete selected ({selectedNewsIds.length})</button>
        <button className="refresh" onClick={() => { setReadNewsIds(current => [...new Set([...current, ...filteredNews.map(item => item.id)])]); }}>Mark all filtered as read</button>
      </div>
      <div className="news-filters news-focus-filters"><button className={newsFocus === "ALL" ? "selected" : ""} onClick={()=>setNewsFocus("ALL")}>All coverage</button><button className={newsFocus === "INCOME" ? "selected" : ""} onClick={()=>setNewsFocus("INCOME")}>Dividends · Earnings · Yields</button><button className={newsFocus === "HIGH" ? "selected" : ""} onClick={()=>setNewsFocus("HIGH")}>High impact</button></div>
      {visibleManagedNews.length ? <div className="history-list">{visibleManagedNews.slice(0, showAllNews ? visibleManagedNews.length : 20).map(item => <article className="news-card" key={item.id} style={{opacity: readNewsIds.includes(item.id) ? 0.78 : 1}}>
        <img className="news-card-image" src={item.image_url || item.source_image_url || ''} onError={event => { if (item.source_image_url && event.currentTarget.src !== item.source_image_url) event.currentTarget.src = item.source_image_url }} alt="" loading="lazy" />
        <div className="news-meta"><label style={{display:'inline-flex',gap:5,alignItems:'center'}}><input type="checkbox" aria-label={`Select headline: ${item.title}`} checked={selectedNewsIds.includes(item.id)} onChange={event => setSelectedNewsIds(current => event.target.checked ? [...new Set([...current,item.id])] : current.filter(id => id !== item.id))} /><span>{readNewsIds.includes(item.id) ? 'READ' : 'UNREAD'}</span></label><button className="refresh" style={{padding:'4px 8px',margin:0}} onClick={() => markNewsRead(item.id)}>Mark read</button><button className="refresh" style={{padding:'4px 8px',margin:0}} onClick={() => setHiddenNewsIds(current => [...new Set([...current,item.id])])}>Delete</button><span className="news-flag">{item.country === 'NG' ? '🇳🇬' : item.country === 'US' ? '🇺🇸' : item.country === 'GB' ? '🇬🇧' : item.country === 'EU' ? '🇪🇺' : item.country === 'AF' ? '🌍' : ['ZA','GH','EG','MA','KE','ML','BF','NE','NG','RW','ET','TZ','UG','SN','CI','DZ','AO','BW','ZM','ZW'].includes(item.country || '') ? '🌍' : '🌍'}</span><span className="news-country">{item.country === 'NG' ? 'NIGERIA' : item.country === 'US' ? 'UNITED STATES' : item.country === 'GB' ? 'UNITED KINGDOM' : item.country === 'EU' ? 'EUROPE' : item.country === 'AF' ? 'AFRICA' : ({"DZ":"ALGERIA","AO":"ANGOLA","BJ":"BENIN","BW":"BOTSWANA","BF":"BURKINA FASO","BI":"BURUNDI","CV":"CABO VERDE","CM":"CAMEROON","CF":"CENTRAL AFRICAN REPUBLIC","TD":"CHAD","KM":"COMOROS","CG":"REPUBLIC OF THE CONGO","CD":"DR CONGO","CI":"CÔTE D’IVOIRE","DJ":"DJIBOUTI","EG":"EGYPT","GQ":"EQUATORIAL GUINEA","ER":"ERITREA","SZ":"ESWATINI","ET":"ETHIOPIA","GA":"GABON","GM":"GAMBIA","GH":"GHANA","GN":"GUINEA","GW":"GUINEA-BISSAU","KE":"KENYA","LS":"LESOTHO","LR":"LIBERIA","LY":"LIBYA","MG":"MADAGASCAR","MW":"MALAWI","ML":"MALI","MR":"MAURITANIA","MU":"MAURITIUS","MA":"MOROCCO","MZ":"MOZAMBIQUE","NA":"NAMIBIA","NE":"NIGER","NG":"NIGERIA","RW":"RWANDA","ST":"SÃO TOMÉ AND PRÍNCIPE","SN":"SENEGAL","SC":"SEYCHELLES","SL":"SIERRA LEONE","SO":"SOMALIA","ZA":"SOUTH AFRICA","SS":"SOUTH SUDAN","SD":"SUDAN","TZ":"TANZANIA","TG":"TOGO","TN":"TUNISIA","UG":"UGANDA","ZM":"ZAMBIA","ZW":"ZIMBABWE"} as Record<string,string>)[item.country || 'GLOBAL'] || 'GLOBAL'}</span><span className={`impact-${item.impact.toLowerCase()}`}>{item.impact} IMPACT</span>{item.income_relevance === "INCOME" && <span className="income-tag">DIVIDENDS / EARNINGS</span>}<span>{item.source}</span><time>{dateFmt(item.published_at)}</time></div>
        {item.language && item.language !== 'en' && <div className="news-translation-actions" style={{display:'flex',gap:8,alignItems:'center',flexWrap:'wrap',marginTop:8}}>
          <button className="refresh" style={{padding:'6px 10px',margin:0}} disabled={newsTranslationBusy[item.id] === true} onClick={async () => {
            if (newsTranslations[item.id]) {
              setShowOriginalNewsIds(current => current.includes(item.id) ? current.filter(id => id !== item.id) : [...current, item.id])
              return
            }
            setNewsTranslationBusy(current => ({...current,[item.id]:true})); setNewsTranslationErrors(current => { const next = {...current}; delete next[item.id]; return next });            try {
              const response = await fetch(`${API}/api/v1/fundamentals/news/translate`, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:decodeHtmlEntities(item.title),summary:decodeHtmlEntities(item.summary || ''),source_language:item.language || 'autodetect'})});
              const payload = await response.json() as {title?:string;summary?:string;source_language?:string;detail?:string};
              if (!response.ok || !payload.title) throw new Error(payload.detail || 'Translation unavailable. Please try again later.');
              setNewsTranslations(current => ({...current,[item.id]:{title:payload.title!,summary:payload.summary || '',source_language:payload.source_language || 'autodetect'}}));
            } catch (error) { setNewsTranslationErrors(current => ({...current,[item.id]:error instanceof Error ? error.message : 'Translation failed.'})) }
            finally { setNewsTranslationBusy(current => ({...current,[item.id]:false})) }
          }}>{newsTranslationBusy[item.id] ? 'Translating…' : newsTranslations[item.id] ? (showOriginalNewsIds.includes(item.id) ? 'Show English' : 'Show original') : 'Translate to English'}</button>
          {newsTranslations[item.id] && <small className="muted">Machine translation · English</small>}
          {newsTranslationErrors[item.id] && <small role="status" style={{color:'var(--danger, #e57373)'}}>{newsTranslationErrors[item.id]}</small>}
        </div>}
        <a href={item.url} target="_blank" rel="noreferrer" className="news-title">{item.language !== 'en' && newsTranslations[item.id] && !showOriginalNewsIds.includes(item.id) ? newsTranslations[item.id].title : item.title}</a>
        {(item.language !== 'en' && newsTranslations[item.id] && !showOriginalNewsIds.includes(item.id) ? newsTranslations[item.id].summary : item.summary) && <p className="muted">{decodeHtmlEntities(item.language !== 'en' && newsTranslations[item.id] && !showOriginalNewsIds.includes(item.id) ? newsTranslations[item.id].summary : item.summary)}</p>}
      </article>)}</div> : <div className="history-empty">No matching headlines published in the last 24 hours. {fundamentalStatus}</div>}
      {!showAllNews && <button className="refresh" disabled={fundamentalRefreshing} onClick={() => { setShowAllNews(true); setNewsRefreshKey(key => key + 1) }}>{fundamentalRefreshing ? 'Loading fresh headlines…' : 'View More · Fetch all fresh news'}</button>}
      {showAllNews && <button className="refresh" disabled={fundamentalRefreshing} onClick={() => { setNewsRefreshKey(key => key + 1) }}>{fundamentalRefreshing ? 'Refreshing…' : 'Refresh all news'}</button>}
      </>}
    </section>
    {([{id:'TECH',title:'Technology',eyebrow:'TECHNOLOGY NEWS',description:'Technology industry and innovation updates'},{id:'WEB',title:'Web Development',eyebrow:'DEVELOPER ECOSYSTEM',description:'Web development tools, frameworks and ecosystem updates'},{id:'AI',title:'AI News',eyebrow:'ARTIFICIAL INTELLIGENCE',description:'AI models, research, tools and industry developments'},{id:'JOBS',title:'Remote Jobs',eyebrow:'CAREER OPPORTUNITIES',description:'Remote roles and career opportunities'}] as const).map(category => {
      const items = opportunityItems.filter(item => item.category === category.id)
      return <section key={category.id} className="panel history-panel opportunity-panel news-standalone" style={{display: activeTab === 'news' && newsSection === category.id ? 'block' : 'none'}}>
        <div className="panel-head"><div><p className="eyebrow">{category.eyebrow}</p><h2>{category.title}</h2><p className="muted">{category.description}</p></div><span className="history-count">{items.length} updates</span></div>
        {items.length ? <div className="history-list">{items.slice(0, 50).map(item => <article className="news-card opportunity-card" key={item.id}>
          {(item.image_url || item.source_image_url) && <img className="news-card-image" src={item.image_url || item.source_image_url || undefined} onError={event => { if (item.source_image_url && event.currentTarget.src !== item.source_image_url) event.currentTarget.src = item.source_image_url; else event.currentTarget.style.display = 'none' }} alt="" loading="lazy" />}
          <div className="news-meta"><span className="opportunity-category">{category.id === 'JOBS' ? 'REMOTE JOB' : category.id === 'WEB' ? 'WEB & DEVELOPMENT' : category.id === 'AI' ? 'ARTIFICIAL INTELLIGENCE' : 'TECHNOLOGY'}</span><span>{item.source}</span><time>{dateFmt(item.published_at)}</time></div>
          <a href={item.url} target="_blank" rel="noreferrer" className="news-title">{item.title}</a>
          {category.id === 'JOBS' && <div className={item.eligibility === 'Potentially open to Nigeria' ? 'job-eligibility likely' : 'job-eligibility'}>{item.eligibility === 'Potentially open to Nigeria' ? <><span aria-hidden="true">✓ </span>Potentially available for Nigerians</> : item.eligibility || 'Not confirmed · check employer policy'}</div>}
          {item.summary && <p className="muted">{decodeHtmlEntities(item.summary)}</p>}
          <div className="news-bottom"><span>{category.id === 'JOBS' ? 'Check role requirements & location rules' : category.id === 'WEB' ? 'Developer ecosystem' : category.id === 'AI' ? 'Artificial intelligence' : 'Technology industry'}</span><small>{item.interpretation}</small></div>
        </article>)}</div> : <div className="history-empty">No items in this category right now.</div>}
      </section>
    })}


    <section className="reference-demo-heading" style={{display: activeTab === 'trade' ? 'block' : 'none'}}>
      <p className="eyebrow">ACCOUNT OVERVIEW</p><h1>Trading account</h1><p>Review your balance, open positions and completed trades.</p>
    </section>
    <CollapsibleSection
      title="Trading account"
      visible={activeTab === 'trade'}
      defaultOpen={true}
      storageKeyOverride="tradesight-trading-account-open-v1"
      summary={
        <span className="compact-summary-account">
          <span className="compact-summary-account-label">AVAILABLE BALANCE</span>
          <strong className="compact-summary-account-value">₦{fmt(demoAccount?.balance ?? 300000, 2)}</strong>
          <span className="compact-summary-account-equity">
            <span>EQUITY</span>
            <strong>{demoEquityText}</strong>
          </span>
          <span className="compact-summary-account-active">
            <span>ACTIVE P/L</span>
            <strong className={demoPnlTone(demoPnlSummary.floatingPnl)}>{demoPnlText(demoPnlSummary.floatingPnl)}</strong>
          </span>
        </span>
      }
    ><section className="panel demo-panel" style={{display: activeTab === 'trade' ? 'block' : 'none'}}>
      <div className="panel-head"><div><p className="eyebrow">ACCOUNT ACTIVITY</p><h2>Trading account</h2></div></div>
      
      <div className="demo-balance"><span>AVAILABLE BALANCE</span><strong>₦{fmt(demoAccount?.balance ?? 300000, 2)}</strong><small>Active P/L: <b className={demoPnlTone(demoPnlSummary.floatingPnl)}>{demoPnlText(demoPnlSummary.floatingPnl)}</b></small></div>
      <div className="metrics demo-metrics">
        <article className="metric"><span>FLOATING P/L</span><strong className={demoPnlTone(demoPnlSummary.floatingPnl)}>{demoPnlText(demoPnlSummary.floatingPnl)}</strong><small>{demoPnlCoverage}</small></article>
        <article className="metric"><span>ACCOUNT EQUITY</span><strong className={demoPnlTone(demoPnlSummary.totalPnl)}>{demoPnlText(demoPnlSummary.equity)}</strong><small>{demoLastMarkCount > 0 ? 'Includes last-known P/L · not live' : demoPnlSummary.partial ? 'Partial estimate · unpriced positions excluded' : demoPnlMarkNote}</small></article>
        <article className="metric"><span>TODAY'S REALIZED P/L</span><strong className={demoPnlTone(Number(demoAccount?.today_realized_pnl ?? 0))}>₦{fmt(demoAccount?.today_realized_pnl ?? 0, 2)}</strong><small>TP and SL exits booked today</small></article>
        <article className="metric"><span>TOTAL P/L</span><strong className={demoPnlTone(demoPnlSummary.totalPnl)}>{demoPnlText(demoPnlSummary.totalPnl)}</strong><small>{demoLastMarkCount > 0 ? 'Includes last-known P/L · not live' : demoPnlSummary.partial ? 'Partial estimate · unpriced positions excluded' : 'Net account P/L'}</small></article>
      </div>
      <div className="metrics demo-metrics">
        <article className="metric"><span>OPEN POSITIONS</span><strong>{demoAccount?.open_count ?? 0} / 3</strong></article>
        <article className="metric"><span>RISK PER TRADE</span><strong>{demoAccount?.risk_per_trade_pct ?? 1}%</strong><small>Of current balance</small></article>
      </div>
      <details className="demo-diagnostics">
        <summary>Latest automatic demo checks</summary>
        <p className="muted">Recorder: {demoRecorderStatus?.running ? 'RUNNING' : demoRecorderStatus?.enabled ? 'NOT RUNNING' : 'UNAVAILABLE'} · Last poll: {dateFmt(demoRecorderStatus?.last_poll_at || null)}</p>
        {latestDemoChecks.length ? <div className="demo-diagnostic-list">
          {latestDemoChecks.map((item: any, index: number) => <article className="demo-diagnostic-row" key={`${item.symbol}-${item.timeframe}-${item.last_completed_candle_time || index}`}>
            <div className="demo-diagnostic-heading"><b>{item.symbol} · {formatTimeframeLabel(String(item.timeframe || ''))}</b><span>{item.signal_status} · {item.demo_status}</span></div>
            <p>{item.demo_reason || 'No demo-entry reason was reported.'}</p>
          </article>)}
        </div> : <p className="muted">No BUY/SELL candidate was reported in the latest recorder poll.</p>}
        {demoRecorderStatus?.last_error && <p className="muted">Recorder warning: {demoRecorderStatus.last_error}</p>}
      </details>

      <div className="panel-head demo-trades-head"><h2>Open Positions ({demoOpenTrades.length} / {demoAccount?.max_open_trades ?? 3})</h2><button className="refresh" onClick={() => void resetDemo()} disabled={demoBusy}>{demoBusy ? 'Resetting…' : 'Reset account'}</button></div>
      {demoOpenTrades.length ? <div className="demo-trade-card-list">{demoOpenTrades.slice(0, 3).map((trade: any) => {
        const isOpen = trade.status === 'OPEN'
        let targetLevels: number[] = []
        try {
          const rawTargets = Array.isArray(trade.target_levels) ? trade.target_levels : JSON.parse(trade.target_levels || '[]')
          targetLevels = Array.isArray(rawTargets) ? rawTargets.map(Number).filter((value: number) => Number.isFinite(value) && value > 0) : []
        } catch { targetLevels = [] }
        if (!targetLevels.length && Number(trade.take_profit) > 0) targetLevels = [Number(trade.take_profit)]
        const reachedTargets = new Set<number>([
          ...(trade.tp1_done ? [1] : []), ...(trade.tp2_done ? [2] : []), ...(trade.tp3_done ? [3] : []),
          ...(trade.tp_events || []).flatMap((event: any) => {
            const match = String(event.event_type || '').toUpperCase().match(/^TP([1-4])$/)
            return match ? [Number(match[1])] : []
          }),
        ])
        const eventTypes = (trade.tp_events || []).map((event: any) => String(event.event_type || '').toUpperCase())
        const closeReason = String(trade.close_reason || 'CLOSED').toUpperCase()
        const stopLossHit = eventTypes.includes('SL') || closeReason === 'SL'
        const livePositionMark = isOpen ? demoMarkByTradeId.get(String(trade.id)) : null
        const totalPnl = isOpen
          ? Number(trade.partial_pnl || 0) + Number(livePositionMark?.pnl ?? 0)
          : Number(trade.pnl ?? trade.partial_pnl ?? 0)
        const hasRealisedPnl = isOpen
          ? typeof livePositionMark?.pnl === 'number' && Number.isFinite(totalPnl)
          : (trade.pnl != null || trade.partial_pnl != null) && Number.isFinite(totalPnl)
        const resultTone = demoPnlTone(hasRealisedPnl ? totalPnl : null)
        const highestReachedTarget = reachedTargets.size ? Math.max(...reachedTargets) : 0
        const targetBeforeStop = stopLossHit && highestReachedTarget > 0
        const statusLabel = isOpen
          ? 'OPEN'
          : targetBeforeStop
            ? `TP${highestReachedTarget} + SL`
            : stopLossHit
              ? 'STOP LOSS'
              : closeReason.startsWith('TP')
                ? closeReason.replace('_', ' ') + ' HIT'
                : closeReason === 'MANUAL'
                  ? 'MANUAL EXIT'
                  : closeReason.replace(/_/g, ' ')
        const statusTone = isOpen ? 'open' : targetBeforeStop ? resultTone : stopLossHit ? 'stop-loss' : resultTone
        const footerLabel = isOpen
          ? reachedTargets.size
            ? 'Partial targets secured · Floating P/L'
            : 'Floating P/L'
          : targetBeforeStop
            ? `TP${highestReachedTarget} secured · Remaining position stopped`
            : stopLossHit
              ? 'Remaining position stopped'
              : closeReason.startsWith('TP')
                ? 'All targets completed'
                : closeReason === 'MANUAL'
                  ? 'Position exited manually'
                  : resultTone === 'profit'
                    ? 'Trade closed in profit'
                    : 'Trade closed'
        const riskBudget = Number(trade.risk_amount)
        const riskBudgetText = Number.isFinite(riskBudget) && riskBudget >= 0
          ? '₦' + fmt(riskBudget, 2)
          : '—'
        const signedAmount = (value: number) => (value > 0 ? '+' : value < 0 ? '−' : '') + '₦' + fmt(Math.abs(value), 2)
        return <article className="history-row demo-trade-card" key={trade.id}>
          <div className="demo-trade-card-header">
            <div className="demo-trade-card-identity">
              <strong>{trade.symbol}</strong>
              <span className={'demo-trade-card-side ' + String(trade.side).toLowerCase()}>{trade.side} · {formatTimeframeLabel(trade.timeframe)}</span>
            </div>
            <span className={'demo-trade-card-status ' + statusTone}>{statusLabel}</span>
          </div>
          <div className="demo-trade-card-metrics">
            <div><span>ENTRY</span><strong>{fmt(trade.entry, priceDigitsFor(trade.symbol))}</strong></div>
            <div><span>STOP LOSS</span><strong>{fmt(trade.stop_loss, priceDigitsFor(trade.symbol))}</strong></div>
            <div><span>RISK BUDGET</span><strong>{riskBudgetText}</strong></div>
          </div>
          <div className="demo-trade-card-targets" aria-label="Take-profit progress">
            {[1, 2, 3, 4].map((target) => {
              const hit = reachedTargets.has(target)
              return <span key={target} className={hit ? 'hit' : 'pending'}>TP{target}{hit ? ' ✓' : ''}</span>
            })}
          </div>
          <div className="demo-trade-card-footer">
            <span>{footerLabel}</span>
            <strong className={resultTone}>{hasRealisedPnl ? signedAmount(totalPnl) : '—'}</strong>
          </div>
          {isOpen ? <div className="demo-trade-card-actions">
            <button type="button" className="refresh demo-summary-exit" disabled={demoBusy} onClick={() => void exitDemoTrade(Number(trade.id))}>{demoBusy ? 'Processing…' : 'Exit trade'}</button>
          </div> : null}
        </article>
      })}</div> : <div className="history-empty">No open positions. Your active demo trades will appear here.</div>}
      <p className="chart-foot">Showing open simulated positions only. Past setups and their outcomes are kept in Setup History.</p>
    </section>
      <section className="panel history-panel" style={{display: activeTab === 'trade' ? 'block' : 'none'}}>
        <div className="panel-head">
          <div><h2>Trade History</h2></div>
          <span className="history-count">{tradeHistory.length} trades</span>
        </div>
        <p className="muted">Only positions that were actually opened appear here.</p>
        {tradeHistory.length ? <div className="history-groups">
          {[...tradeHistory].map((trade: any) => {
            const reached = new Set<number>([
              ...(trade.tp1_done ? [1] : []), ...(trade.tp2_done ? [2] : []), ...(trade.tp3_done ? [3] : []),
              ...(trade.tp_events || []).flatMap((event: any) => {
                const match = String(event.event_type || '').toUpperCase().match(/^TP([1-4])$/);
                return match ? [Number(match[1])] : [];
              }),
            ]);
            const status = String(trade.status || '').toUpperCase();
            const closeReason = String(trade.close_reason || '').toUpperCase();
            const pnl = Number(trade.pnl ?? trade.partial_pnl ?? 0);
            const hasPnl = Number.isFinite(pnl) && (status === 'CLOSED' || Number(trade.partial_pnl || 0) !== 0);
            const tone = status === 'OPEN' ? 'open' : demoPnlTone(hasPnl ? pnl : null);
            const resultLabel = status === 'OPEN' ? 'OPEN' :
              closeReason.startsWith('TP') ? closeReason.replace(/_/g, ' ') :
              closeReason === 'MANUAL' ? 'MANUAL EXIT' :
              closeReason === 'SL' ? 'STOP LOSS' : closeReason.replace(/_/g, ' ') || 'CLOSED';
            const signedPnl = hasPnl ? (pnl > 0 ? '+' : pnl < 0 ? '−' : '') + '₦' + fmt(Math.abs(pnl), 2) : '—';
            return <article className="history-row demo-trade-card" key={trade.id}>
              <div className="demo-trade-card-header">
                <div className="demo-trade-card-identity">
                  <strong>{trade.symbol}</strong>
                  <span className={'demo-trade-card-side ' + String(trade.side).toLowerCase()}>
                    {trade.side} · {formatTimeframeLabel(String(trade.timeframe || ''))}
                  </span>
                </div>
                <span className={'demo-trade-card-status ' + tone}>{resultLabel}</span>
              </div>
              <div className="demo-trade-card-metrics">
                <div><span>EXECUTED ENTRY</span><strong>{fmt(Number(trade.entry), priceDigitsFor(trade.symbol))}</strong></div>
                <div><span>STOP LOSS</span><strong>{fmt(Number(trade.stop_loss), priceDigitsFor(trade.symbol))}</strong></div>
                <div><span>LOT SIZE</span><strong>{trade.lot_size == null ? '—' : fmt(Number(trade.lot_size), 2)}</strong></div>
              </div>
              <div className="demo-trade-card-targets" aria-label="Executed trade target progress">
                {[1,2,3,4].map(target => <span key={target} className={reached.has(target) ? 'hit' : 'pending'}>
                  TP{target}{reached.has(target) ? ' ✓' : ''}
                </span>)}
              </div>
              <div className="demo-trade-card-footer">
                <span>{status === 'OPEN' ? 'Opened ' + dateFmt(trade.opened_at || null) : 'Closed ' + dateFmt(trade.closed_at || null)}</span>
                <strong className={tone}>{signedPnl}</strong>
              </div>
              <div className="history-trade-meta">
                <small>Trade #{trade.id}{trade.setup_id ? ' · Setup #' + trade.setup_id : ''}</small>
                {status === 'OPEN' && <button type="button" className="refresh demo-summary-exit" disabled={demoBusy}
                  onClick={() => void exitDemoTrade(Number(trade.id))}>{demoBusy ? 'Processing…' : 'Exit trade'}</button>}
              </div>
            </article>;
          })}
        </div> : <div className="history-empty">No trades have been executed yet. {tradeHistoryStatus}</div>}
      </section>
    </CollapsibleSection>


    <CollapsibleSection title="Setup History" visible={activeTab === 'trade'} defaultOpen={true} storageKeyOverride="tradesight-setup-history-open-v1">
      <section className="panel history-panel" style={{display: activeTab === 'trade' ? 'block' : 'none'}}>
        <div className="panel-head">
          <div><p className="eyebrow">EVERY GENERATED V1 SIGNAL</p><h2>Setup History</h2></div>
          <span className="history-count">{history.length} saved</span>
        </div>
        <p className="muted">This ledger records every valid setup generated by V1, whether demo execution accepts, rejects, skips or never takes it.</p>
        <div className="news-filters history-status-filters">
          {[{id:'ALL',label:'All'},{id:'ACTIVE',label:'Active'},{id:'VOID',label:'Void'},{id:'SL_HIT',label:'SL hit'},{id:'TP_HIT',label:'TP hit'}].map(filter =>
            <button key={filter.id} className={historyFilter===filter.id?'selected':''}
              onClick={() => {setHistoryFilter(filter.id as typeof historyFilter);setShowAllHistory(false)}}>{filter.label}</button>
          )}
        </div>
        {history.length ? (() => {
          const matchesFilter = (item: typeof history[number]) =>
            historyFilter === 'ALL' ||
            (historyFilter === 'ACTIVE' ? ['DETECTED','ACTIVE'].includes(item.status || 'DETECTED') :
            historyFilter === 'TP_HIT' ? ((item.targetsHit?.length || 0) > 0 || (item.status || '').startsWith('TP')) :
            item.status === historyFilter);
          const sorted = [...history].filter(matchesFilter).sort((a, b) => new Date(b.time).getTime() - new Date(a.time).getTime());
          const visible = showAllHistory ? sorted : sorted.slice(0, 10);
          const demoStatusLabel = (value: string) => ({
            NOT_EVALUATED: 'NOT EVALUATED',
            MANUAL_APPROVAL_REQUIRED: 'WAITING FOR MANUAL APPROVAL',
            QUEUED: 'QUEUED FOR DEMO',
            ALREADY_QUEUED: 'ALREADY QUEUED',
            OPENED: 'TAKEN BY DEMO',
            ALREADY_EXECUTED: 'ALREADY EXECUTED',
            REJECTED: 'DEMO REJECTED',
            EXPIRED: 'DEMO EXPIRED',
            WAITING_FOR_CAPACITY: 'WAITING FOR DEMO CAPACITY',
            WAITING_FOR_SYMBOL: 'WAITING FOR SYMBOL',
            TRIGGERED: 'DEMO ORDER TRIGGERED',
            SETUP_NOT_PERSISTED: 'SETUP LINK ERROR',
            CAPACITY_BLOCKED: 'SCANNER CAPACITY BLOCKED',
            ERROR: 'DEMO PROCESSING ERROR',
            DISABLED: 'DEMO DISABLED',
            SKIPPED: 'DEMO SKIPPED',
          } as Record<string, string>)[value] || value.replace(/_/g, ' ');
          return <div className="history-groups">
            {visible.map(item => {
              const status = String(item.status || 'DETECTED').toUpperCase();
              const demoStatus = String(item.demoExecutionStatus || 'NOT_EVALUATED').toUpperCase();
              const targetMatch = status.match(/^TP([1-4])_HIT$/);
              const targetNumbers = new Set<number>([
                ...(item.targetsHit || []).filter(Number.isInteger).map(index => Number(index) + 1),
                ...(Number(item.reachedTarget || 0) > 0 ? [Number(item.reachedTarget)] : []),
                ...(targetMatch ? [Number(targetMatch[1])] : []),
              ].filter(value => value >= 1 && value <= 4));
              const highestTarget = targetNumbers.size ? Math.max(...targetNumbers) : 0;
              const outcomeLabel = status === 'SL_HIT' ? 'STOP LOSS' :
                highestTarget ? `TP${highestTarget} HIT` :
                status === 'CAPACITY_BLOCKED' ? 'CAPACITY BLOCKED' :
                status === 'VOID' ? 'INVALIDATED' : historyProgressLabel(item);
              const outcomeTone = status === 'SL_HIT' ? 'stop-loss' :
                highestTarget ? 'profit' : status === 'VOID' || status === 'CAPACITY_BLOCKED' ? 'neutral' : 'open';
              const demoTone = ['OPENED','ALREADY_EXECUTED','TRIGGERED'].includes(demoStatus) ? 'taken' :
                ['REJECTED','EXPIRED','ERROR','SETUP_NOT_PERSISTED'].includes(demoStatus) ? 'stop-loss' : 'open';
              const canTakeTrade = !demoAccount?.auto_trade &&
                (item.side === 'BUY' || item.side === 'SELL') &&
                Number.isInteger(item.id) &&
                ['DETECTED','ACTIVE'].includes(status) &&
                !['OPENED','ALREADY_EXECUTED'].includes(demoStatus);
              return <article className="history-row demo-trade-card history-trade-card" key={item.key}>
                <div className="demo-trade-card-header">
                  <div className="demo-trade-card-identity">
                    <strong>{item.symbol}</strong>
                    <span className={'demo-trade-card-side ' + String(item.side).toLowerCase()}>
                      {item.side} · {formatTimeframeLabel(item.tf)}{item.entry_style === 'SNIPER' ? ' · SNIPER' : ''}
                    </span>
                  </div>
                  <span className={'demo-trade-card-status ' + outcomeTone}>{outcomeLabel}</span>
                </div>
                <div className="demo-trade-card-metrics">
                  <div><span>ENTRY</span><strong>{item.entry == null ? '—' : fmt(item.entry, priceDigitsFor(item.symbol))}</strong></div>
                  <div><span>STOP LOSS</span><strong>{item.stop_loss == null ? '—' : fmt(item.stop_loss, priceDigitsFor(item.symbol))}</strong></div>
                </div>
                <div className="demo-trade-card-targets history-trade-targets" aria-label="Generated setup targets">
                  {[1,2,3,4].map(target => {
                    const hit = targetNumbers.has(target);
                    const level = item.take_profits[target - 1];
                    return <span key={target} className={hit ? 'hit' : 'pending'}>
                      <b>TP{target}{hit ? ' ✓' : ''}</b>
                      <small>{level == null ? '—' : fmt(level, priceDigitsFor(item.symbol))}</small>
                    </span>;
                  })}
                </div>
                <div className="demo-trade-card-footer">
                  <span className={'demo-trade-card-status ' + demoTone}>{demoStatusLabel(demoStatus)}</span>
                  <span className="muted">{dateFmt(item.time)}</span>
                </div>
                {item.demoExecutionReason &&
                  <p className="chart-foot">Demo decision: {item.demoExecutionReason}</p>}
                {canTakeTrade && <div className="demo-trade-card-actions">
                  <button type="button" className="refresh demo-summary-exit" disabled={demoBusy}
                    onClick={() => void takeDemoSetup(item.id!)}>{demoBusy ? 'Processing…' : 'Take This Trade'}</button>
                </div>}
              </article>;
            })}
          </div>;
        })() : <div className="history-empty">No generated setups saved yet. {historyStatus}</div>}
        {history.length > 10 && <button className="refresh history-toggle" onClick={() => setShowAllHistory(value => !value)}>
          {showAllHistory ? 'Show less' : 'View more setups'}
        </button>}
        <p className="chart-foot">{historyStatus}</p>
      </section>

    </CollapsibleSection>


    <CollapsibleSection title="Trading tools" visible={activeTab === 'trade'}><div className="tools-tab" style={{display: activeTab === 'trade' ? 'block' : 'none'}}><div className="tab-hero tools-hero"><p className="eyebrow">PLAN BEFORE YOU TRADE</p><h2>Trading tools</h2></div><PositionSizer symbol={symbol} /><PipCalculator symbol={symbol} /><CurrencyConverter /></div></CollapsibleSection>
    <section className="panel settings-panel profile-account-panel" style={{display: activeTab === 'settings' ? 'block' : 'none'}}>
      <div className="profile-account-heading"><div><p className="eyebrow">YOUR ACCOUNT</p><h2>Profile & preferences</h2><p className="muted">Manage your details, workspace and alerts in one place.</p></div></div>
            <div className="settings-group profile-settings-group profile-settings-compact">
        <div className="profile-compact-heading">
          <div><span>Profile details</span><p className="muted">Your public TradeSight identity</p></div>
        </div>
        <div className="profile-compact-summary">
          {profilePhotoDraft
            ? <img src={profilePhotoDraft} alt="Profile photo" className="profile-settings-avatar" />
            : <span className="profile-settings-avatar profile-settings-placeholder" aria-hidden="true">{(profileNameDraft || 'T').charAt(0).toUpperCase()}</span>}
          <div className="profile-compact-name">
            <strong>{profileNameDraft || 'TradeSight user'}</strong>
            <span>Display name</span>
          </div>
        </div>
        <div className="profile-edit-fields profile-edit-fields-standalone">
          <label className="profile-upload-button">Change photo<input type="file" accept="image/*" onChange={event => handleProfilePhoto(event.target.files?.[0])} /></label>
          <label className="profile-name-label" htmlFor="tradesight-profile-name">Display name</label>
          <input id="tradesight-profile-name" className="profile-name-input" type="text" maxLength={40} value={profileNameDraft} placeholder="Enter your name" onChange={event => { setProfileNameDraft(event.target.value); setProfileSaveStatus('') }} />
          <div className="profile-settings-actions">
            <button type="button" className="refresh" onClick={saveProfile}>Save changes</button>
            <button type="button" className="refresh" onClick={() => { setProfilePhotoDraft(''); setProfileSaveStatus('Photo removed from preview. Save to apply.') }}>Remove photo</button>
          </div>
        </div>
        <p className="muted profile-save-status" role="status" aria-live="polite">{profileSaveStatus || 'Your profile is stored on this device.'}</p>
      </div>

      <div className="profile-settings-divider"></div>
      <div className="profile-account-subsection"><p className="eyebrow">WORKSPACE</p></div>
            <WorkspaceManager visible={activeTab === 'settings'} demoRiskPct={Number(demoAccount?.risk_per_trade_pct ?? 1)} maxOpenTrades={Number(demoAccount?.max_open_trades ?? 3)} demoAutoTradeEnabled={Boolean(demoAccount?.auto_trade)} demoAutoTradeBusy={demoBusy} demoAutoTradeCanToggle={Boolean(demoAccount)} demoAutoTradeMessage={demoAutoTradeMessage} onToggleDemoAutoTrade={toggleDemoAutoTrade} onSaveDemoRisk={saveDemoRisk} onSaveMaxOpenTrades={saveDemoMaxOpenTrades} />
      <BiometricUnlockControl />
      <div className="settings-group"><span>Account access</span><p className="muted">Your workspaces and demo-trading histories are tied to your signed-in name.</p><SignOutButton /></div>
      <div className="settings-group"><span>Appearance</span><div className="settings-actions"><button type="button" className={themePreference === 'system' ? 'selected' : ''} aria-pressed={themePreference === 'system'} onClick={() => setThemePreference('system')}>🖥️ System</button><button type="button" className={themePreference === 'light' ? 'selected' : ''} aria-pressed={themePreference === 'light'} onClick={() => setThemePreference('light')}>☀️ Light mode</button><button type="button" className={themePreference === 'dark' ? 'selected' : ''} aria-pressed={themePreference === 'dark'} onClick={() => setThemePreference('dark')}>🌙 Dark mode</button></div><p className="muted">{themePreference === 'system' ? 'Follows your phone’s system appearance and updates automatically.' : 'Your theme choice is saved on this device and applied across every tab.'}</p></div>
      <div className="settings-group"><span>Default market</span><div className="settings-actions"><button className={symbol === 'XAUUSD' ? 'selected' : ''} onClick={() => switchMarket('XAUUSD')}>Gold · XAUUSD</button><button className={symbol === 'BTCUSD' ? 'selected' : ''} onClick={() => switchMarket('BTCUSD')}>Bitcoin · BTCUSD</button><button className={symbol === 'EURUSD' ? 'selected' : ''} onClick={() => switchMarket('EURUSD')}>EUR/USD</button><button className={symbol === 'GBPUSD' ? 'selected' : ''} onClick={() => switchMarket('GBPUSD')}>GBP/USD</button><button className={symbol === 'EURGBP' ? 'selected' : ''} onClick={() => switchMarket('EURGBP')}>EUR/GBP</button><button className={symbol === 'USDNGN' ? 'selected' : ''} onClick={() => switchMarket('USDNGN')}>USD/NGN</button></div></div>
      <div className="settings-group"><span>Analysis timeframe</span><div className="settings-actions">{(['5m','15m','1h','4h'] as TF[]).map(tf => <button key={tf} className={timeframe === tf ? 'selected' : ''} onClick={() => setTimeframe(tf)}>{formatTimeframeLabel(tf)}</button>)}</div></div>
      
      <div className="settings-group">
        <span>Floating trading panel</span>
        <p className="muted">Keep your selected market price and latest signal visible over other apps. Android will ask you to grant Display over other apps permission.</p>
        <button className="refresh" onClick={() => void toggleFloatingOverlay()}>{overlayEnabled ? 'Turn off floating panel' : 'Enable floating panel'}</button>
        <p className="muted">{overlayStatus}</p>
      </div>
      <div className="settings-group"><span>Data refresh</span><p className="muted">BTCUSD uses its automatic Binance price stream. Other instruments use their configured backend market-data providers. News, technology and remote-job feeds share one 10-second refresh scheduler while the app is visible. Refreshing checks for new items; it does not guarantee a new headline every 10 seconds.</p><button className="refresh" type="button" disabled={settingsMarketRefreshing} aria-busy={settingsMarketRefreshing} onClick={() => void refreshMarketDataFromSettings()}>{settingsMarketRefreshing ? 'Refreshing market data…' : '↻ Refresh market data now'}</button><p className="muted" role="status" aria-live="polite">{settingsMarketRefreshStatus || 'Tap refresh to request fresh quotes and candle analysis. The result will appear here.'}</p></div>
      
    
      <div className="profile-settings-divider"></div>
      <section className="settings-notifications settings-notifications-compact">
        <div className="profile-subsection-heading">
          <div>
            <p className="eyebrow">ANDROID BACKGROUND CHECKS</p>
            <h3>Background monitoring</h3>
            <p className="muted">Schedule battery-aware checks of the existing TradeSight server scanner.</p>
          </div>
          <span className="history-count">{!isAndroidNative ? 'APK ONLY' : androidMonitorStatus.running ? androidMonitorStatus.backendStatus : 'STOPPED'}</span>
        </div>
        <p className="muted" role="status" aria-live="polite">{androidMonitorStatus.message}</p>
        <button className="refresh" type="button" onClick={() => void toggleAndroidBackgroundMonitor()} disabled={!isAndroidNative || androidMonitorBusy}>
          {androidMonitorBusy ? 'Updating monitoring…' : androidMonitorStatus.running ? 'Stop background monitoring' : 'Start background monitoring'}
        </button>
        <p className="muted">Android schedules an immediate check and then checks approximately every 15 minutes when network and power conditions allow. The operating system may delay checks, especially with battery saver or app force-stop. Signal scanning and demo position management remain on the backend; V1 does not start a second local scanner.</p>
      </section>
      <div className="profile-settings-divider"></div>
      <section className="settings-notifications settings-notifications-compact">
      <div className="profile-subsection-heading"><div><p className="eyebrow">ALERT DELIVERY</p><h3>Notifications</h3><p className="muted">Choose what TradeSight can alert you about.</p></div><span className="history-count">{pushEnabled ? 'PUSH ON' : 'PUSH OFF'}</span></div>
      <p className="muted">{pushStatus}. Choose exactly which categories may send push alerts to this device. Each category is off until you approve it.</p>
      <div className="settings-group">
        <span>News regions</span>
        <div className="settings-actions">
          {([{key:'nigeria',label:'🇳🇬 Nigeria'},{key:'africa',label:'🌍 Other African countries'},{key:'usa',label:'🇺🇸 USA'},{key:'uk',label:'🇬🇧 UK'},{key:'global',label:'🌐 Global'}] as const).map(option => <button key={option.key} className={pushPreferences.news[option.key] ? 'selected' : ''} aria-pressed={pushPreferences.news[option.key]} onClick={() => void updatePushPreference('news', !pushPreferences.news[option.key], option.key)}>{option.label} · {pushPreferences.news[option.key] ? 'Approved' : 'Off'}</button>)}
        </div>
      </div>
      <div className="settings-group">
        <span>News topics</span>
        <div className="settings-actions">
          {([{key:'economic',label:'📊 Economic news'},{key:'football',label:'⚽ Football news'}] as const).map(option => <button key={option.key} className={pushPreferences.news[option.key] ? 'selected' : ''} aria-pressed={pushPreferences.news[option.key]} onClick={() => void updatePushPreference('news', !pushPreferences.news[option.key], option.key)}>{option.label} · {pushPreferences.news[option.key] ? 'Approved' : 'Off'}</button>)}
        </div>
      </div>
      <div className="settings-group">
        <span>Technology & careers</span>
        <div className="settings-actions">
          {([{key:'tech_news',label:'💻 Technology news'},{key:'web_development',label:'🌐 Web development'},{key:'ai_news',label:'🤖 AI news'},{key:'remote_jobs',label:'💼 Remote jobs'}] as const).map(option => <button key={option.key} className={pushPreferences[option.key] ? 'selected' : ''} aria-pressed={pushPreferences[option.key]} onClick={() => void updatePushPreference(option.key, !pushPreferences[option.key])}>{option.label} · {pushPreferences[option.key] ? 'Approved' : 'Off'}</button>)}
        </div>
        <p className="muted">Choose each feed separately. Remote-job alerts may include roles that require employer confirmation of eligibility in Nigeria.</p>
      </div>
      <div className="settings-group">
        <span>Other notifications</span>
        <div className="settings-actions">
          <button className={pushPreferences.setups ? 'selected' : ''} aria-pressed={pushPreferences.setups} onClick={() => void updatePushPreference('setups', !pushPreferences.setups)}>📈 Setup detected + activated · {pushPreferences.setups ? 'Approved' : 'Off'}</button>
          <button className={pushPreferences.stocks ? 'selected' : ''} aria-pressed={pushPreferences.stocks} onClick={() => void updatePushPreference('stocks', !pushPreferences.stocks)}>🏦 Stock suggestions · {pushPreferences.stocks ? 'Approved' : 'Off'}</button>
        </div>
        <p className="muted">Every option starts OFF. Africa means African countries outside Nigeria. Android/browser permission is separate from these approvals.</p>
      </div>
      <button className="refresh" onClick={() => void enablePushNotifications()} disabled={pushEnabled || pushConnectBusy}>{pushEnabled ? 'Android push connected' : pushConnectBusy ? 'Connecting this device…' : 'Connect this device for push notifications'}</button>
      <button className="refresh" onClick={() => void sendPushTest()} disabled={!pushEnabled || pushTestBusy}>{pushTestBusy ? 'Sending test…' : 'Send test notification'}</button>

    
      </section>
    </section>
    <nav className="app-bottom-nav" aria-label="Main navigation">
      {([
        {id:'home',label:'Home',icon:<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z"/></svg>},
        {id:'market',label:'Markets',icon:<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 19V5M4 19h17"/><path d="m7 15 4-4 3 2 5-7"/></svg>},
        {id:'trade',label:'Trade',icon:<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 17.5 8.5 12l3.5 3.5L21 6.5"/><path d="M15 6.5h6v6"/></svg>},
        {id:'news',label:'News',icon:<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 4h16v16H4zM8 8h8M8 12h8M8 16h5"/></svg>},
        {id:'settings',label:'Profile',icon:<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="8" r="3.5"/><path d="M4.5 20c.8-3.2 3.3-5 7.5-5s6.7 1.8 7.5 5"/></svg>},
      ] as const).map(tab => <button key={tab.id} className={activeTab === tab.id ? 'active' : ''} onClick={() => markTabViewed(tab.id as NavTab)} aria-label={tab.label}><span className="nav-icon">{tab.icon}</span>{unreadTabs.includes(tab.id as NavTab) && <i className="nav-notification-dot" aria-label="Unread notification" />}<small>{tab.label}</small></button>)}
    </nav>
    <footer><span>TradeSight</span><span>Analysis only · No broker orders</span></footer>  </main>
}