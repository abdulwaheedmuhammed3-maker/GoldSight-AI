export type MarketDisplayStatus = 'LIVE' | 'STALE' | 'PARTIAL' | 'OFFLINE' | 'MARKET_CLOSED';

export interface MarketDisplaySnapshot {
  status?: string | null;
  market_status?: string | null;
  signal?: {
    status?: string | null;
    side?: string | null;
    signal_fresh?: boolean;
  } | null;
}

export function marketDisplayState(market: MarketDisplaySnapshot | null | undefined): MarketDisplayStatus {
  const scheduled = String(market?.market_status || '').toUpperCase();
  const feed = String(market?.status || '').toUpperCase();
  if (scheduled === 'MARKET_CLOSED' || feed === 'MARKET_CLOSED') return 'MARKET_CLOSED';
  if (feed === 'LIVE' || feed === 'STALE' || feed === 'PARTIAL' || feed === 'OFFLINE') return feed;
  return 'OFFLINE';
}

export function marketHasActionableSetup(market: MarketDisplaySnapshot | null | undefined): boolean {
  if (marketDisplayState(market) !== 'LIVE' || String(market?.status || '').toUpperCase() !== 'LIVE') return false;
  const signal = market?.signal;
  const side = String(signal?.status || signal?.side || '').toUpperCase();
  return signal?.signal_fresh !== false && (side === 'BUY' || side === 'SELL');
}
