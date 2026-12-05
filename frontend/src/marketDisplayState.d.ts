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

export function marketDisplayState(market: MarketDisplaySnapshot | null | undefined, session?: { market_status?: string | null } | null): MarketDisplayStatus;
export function marketHasActionableSetup(market: MarketDisplaySnapshot | null | undefined): boolean;
