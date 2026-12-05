import { useEffect, useState } from "react";
import {
  COMMODITY_SYMBOLS,
  SIFTING_IO_FOREX_SYMBOLS,
} from "../domain/market-data/instrument-catalog";
import type { VisibleInstrumentSymbol } from "../domain/market-data/feed-preferences";
import { getMarketSessionStatus } from "../domain/market-data/market-session";
import { getQuoteDisplayFreshness } from "../domain/market-data/quote-store";
import { marketEngine } from "../domain/market-data/runtime";
import type { SupportedTimeframe } from "../domain/market-data/market-data-engine";
import { useCanonicalQuote, useCandles } from "../hooks/use-market-data";
import type { HistoricalCandle } from "../domain/market-data/feed-adapter";
import { useVisibleInstrumentSymbols } from "../hooks/use-visible-instruments";
import PriceChart from "./PriceChart";

interface MarketChartPanelProps {
  timeframe: SupportedTimeframe;
  onTimeframeChange: (timeframe: SupportedTimeframe) => void;
}

type ChartInstrument = VisibleInstrumentSymbol;

function formatTimeframeLabel(timeframe: string): string {
  return timeframe.endsWith("m") ? timeframe : timeframe.toUpperCase();
}


function currentTrend(candles: readonly HistoricalCandle[]): "BULLISH" | "BEARISH" | "RANGE" | "—" {
  const closes = candles.filter((bar) => bar.closed !== false).slice(-120).map((bar) => bar.close);
  if (closes.length < 21) return "—";
  const ema = (values: number[], period: number) => {
    const alpha = 2 / (period + 1);
    return values.slice(1).reduce((value, item) => alpha * item + (1 - alpha) * value, values[0]);
  };
  const fast = ema(closes, 9);
  const slow = ema(closes, 21);
  const separation = Math.abs(fast - slow);
  const recent = closes.slice(-21);
  const range = Math.max(...recent) - Math.min(...recent);
  if (range > 0 && separation / range < 0.015) return "RANGE";
  return fast > slow ? "BULLISH" : fast < slow ? "BEARISH" : "RANGE";
}

function formatPrice(price: number, digits: number): string {
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(price);
}

export default function MarketChartPanel({
  timeframe,
  onTimeframeChange,
}: MarketChartPanelProps) {
  const visibleInstrumentSymbols = useVisibleInstrumentSymbols();
  const visibleForexSymbols = visibleInstrumentSymbols.filter((symbol) =>
    (SIFTING_IO_FOREX_SYMBOLS as readonly string[]).includes(symbol),
  );
  const visibleCommoditySymbols = visibleInstrumentSymbols.filter((symbol) =>
    (COMMODITY_SYMBOLS as readonly string[]).includes(symbol),
  );
  const [instrumentId, setInstrumentId] = useState<ChartInstrument>(() => {
    try {
      const saved = window.localStorage.getItem("tradesight-v2-chart-instrument-v1");
      return saved && visibleInstrumentSymbols.includes(saved as ChartInstrument)
        ? saved as ChartInstrument
        : "BTCUSD";
    } catch {
      return "BTCUSD";
    }
  });
  const [clock, setClock] = useState(() => Date.now());
  const providerId = instrumentId === "BTCUSD" ? "Binance Spot" : "SiftingIO Market Data";
  const quote = useCanonicalQuote(instrumentId);
  const chartCandles = useCandles(instrumentId, timeframe, providerId);
  const selectedTrend = currentTrend(chartCandles);
  const [historyError, setHistoryError] = useState<string | null>(null);

  useEffect(() => {
    if (!visibleInstrumentSymbols.includes(instrumentId)) {
      setInstrumentId("XAUUSD");
      return;
    }
    try {
      window.localStorage.setItem("tradesight-v2-chart-instrument-v1", instrumentId);
    } catch {
      // Keep chart interaction available when local storage is unavailable.
    }
  }, [instrumentId, visibleInstrumentSymbols]);

  useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    let active = true;
    marketEngine.loadHistory(instrumentId, providerId, timeframe, 240)
      .then(() => {
        if (active) setHistoryError(null);
      })
      .catch((error: unknown) => {
        if (active) {
          setHistoryError(error instanceof Error ? error.message : "Candle history is temporarily unavailable.");
        }
      });
    return () => { active = false; };
  }, [instrumentId, providerId, timeframe]);

  const price = quote.quote;
  const session = getMarketSessionStatus(instrumentId, clock);
  const marketClosed = !session.isOpen;
  const priceIsCurrent = Boolean(
    price && !marketClosed && getQuoteDisplayFreshness(quote) === "LIVE",
  );
  const priceLabel = !price
    ? "WAITING FOR PRICE"
    : priceIsCurrent
      ? "CURRENT PRICE"
      : "LAST ACCEPTED PRICE";

  return (
    <article className="surface chart-panel">
      <div className="surface-heading">
        <div>
          <span className="card-kicker">PRICE ACTION · CANONICAL FEED</span>
          <h2>{instrumentId}</h2>

        </div>
      </div>

      <div className="chart-price-strip">
        <div>
          <span className="chart-price-label">{priceLabel}{price ? " · " + price.priceBasis.toUpperCase() : ""}</span>
          <strong>{price ? formatPrice(price.price, price.digits) : "—"}</strong>
        </div>
        <div className="chart-current-trend" aria-live="polite">
          <small>MARKET TREND · {formatTimeframeLabel(timeframe)}</small>
          <b className={selectedTrend === "BULLISH" ? "trend-bullish" : selectedTrend === "BEARISH" ? "trend-bearish" : "trend-neutral"}>{selectedTrend}</b>
        </div>
        <div className="chart-price-meta">
          <span>{price ? "Last provider date " + new Date(price.sourceTimeMs).toLocaleDateString() : "—"}</span>
          <span>{price ? price.provider : "—"}</span>
        </div>
      </div>

      <div className="chart-tools">
        <label className="symbol-select">
          <span className={"symbol-dot " + (instrumentId === "BTCUSD" ? "blue" : "gold")} />
          <select value={instrumentId} onChange={(event) => setInstrumentId(event.target.value as ChartInstrument)}>
            {visibleForexSymbols.length > 0 ? (
              <optgroup label="Forex">
                {visibleForexSymbols.map((symbol) => (
                  <option key={symbol} value={symbol}>{symbol}</option>
                ))}
              </optgroup>
            ) : null}
            {visibleCommoditySymbols.length > 0 ? (
              <optgroup label="Commodities">
                {visibleCommoditySymbols.map((symbol) => (
                  <option key={symbol} value={symbol}>{symbol}</option>
                ))}
              </optgroup>
            ) : null}
            <optgroup label="Crypto">
              <option value="BTCUSD">BTCUSD</option>
            </optgroup>
          </select>
        </label>
        <div className="timeframe-list">
          {(["1m", "5m", "15m", "30m", "45m", "1h", "2h", "4h", "1d", "1w", "1M"] as const).map((item) => (
            <button
              className={timeframe === item ? "selected" : ""}
              onClick={() => onTimeframeChange(item)}
              key={item}
              type="button"
            >
              {formatTimeframeLabel(item)}
            </button>
          ))}
        </div>
      </div>

      <PriceChart instrumentId={instrumentId} timeframe={timeframe} providerId={providerId} />

      {historyError ? <details><summary>Chart history details</summary><p>{historyError}</p></details> : null}

      <div className="chart-footer">
        <span>TIMEFRAME <b>{formatTimeframeLabel(timeframe)}</b></span>
        <span>PRICE BASIS <b>{price?.priceBasis.toUpperCase() ?? "PROVIDER-DEFINED"}</b></span>
        <span>SOURCE <b>{price?.provider ?? "—"}</b></span>
      </div>
    </article>
  );
}
