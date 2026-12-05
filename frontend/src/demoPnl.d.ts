export interface DemoPositionPnlTrade {
  symbol?: string;
  side?: string;
  entry?: number | string | null;
  stop_loss?: number | string | null;
  risk_amount?: number | string | null;
  lot_size?: number | string | null;
  contract_size?: number | string | null;
  quote_to_account_rate?: number | string | null;
  setup_provider?: string | null;
  last_mark_price?: number | string | null;
  last_mark_at?: string | null;
  tp1_done?: boolean;
  tp2_done?: boolean;
  tp3_done?: boolean;
  tp1_close_pct?: number | string | null;
  tp2_close_pct?: number | string | null;
  tp3_close_pct?: number | string | null;
}

export interface DemoPositionQuote {
  status?: string | null;
  provider?: string | null;
  price?: number | string | null;
  bid?: number | string | null;
  ask?: number | string | null;
  updated_at?: string | null;
  use_mid_price?: boolean;
  allow_stale?: boolean;
}

export interface DemoPositionMark {
  price: number | null;
  pnl: number | null;
  reason?: string;
  reference: boolean;
  fresh?: boolean;
  timestampKnown?: boolean;
}

export interface DemoPnlSummary {
  available: boolean;
  partial: boolean;
  complete: boolean;
  pricedCount: number;
  totalOpen: number;
  floatingPnl: number | null;
  equity: number | null;
  totalPnl: number | null;
}

export function sameDemoPriceSource(expected: string | null | undefined, observed: string | null | undefined): boolean;
export function calculateDemoPositionMark(
  trade: DemoPositionPnlTrade,
  quote: DemoPositionQuote | null | undefined,
  nowMs?: number,
): DemoPositionMark;

export function summarizeDemoPnl(
  balance: number,
  startingBalance: number,
  marks: DemoPositionMark[],
  openCount: number,
): DemoPnlSummary;

export function resolveDemoCloseLabel(closeReason: string | null | undefined, pnl: number | string | null | undefined): string;
export function demoPnlTone(pnl: number | string | null | undefined): "profit" | "loss" | "neutral";

export function calculateDemoStoredPositionMark(trade: DemoPositionPnlTrade, nowMs?: number): DemoPositionMark;
