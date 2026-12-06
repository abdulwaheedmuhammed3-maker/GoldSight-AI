import { useEffect, useRef } from "react";
import {
  CandlestickSeries,
  ColorType,
  createChart,
  type Time,
} from "lightweight-charts";
import { useCanonicalQuote, useCandles } from "../hooks/use-market-data";
import type { SupportedTimeframe } from "../domain/market-data/market-data-engine";
import { getQuoteDisplayFreshness } from "../domain/market-data/quote-store";
import { getInstrumentPriceDigits } from "../domain/market-data/instrument-price-format";

export interface PriceChartLevel {
  readonly label: string;
  readonly price: number;
  readonly color: string;
}

interface PriceChartProps {
  instrumentId: string;
  timeframe: SupportedTimeframe;
  providerId: string;
  levels?: readonly PriceChartLevel[];
  historyLoading?: boolean;
  onRetryHistory?: () => void;
}

interface CandlePoint {
  time: Time;
  open: number;
  high: number;
  low: number;
  close: number;
}

interface PriceLineHandle {}

interface CandleSeriesHandle {
  setData(data: CandlePoint[]): void;
  applyOptions(options: {
    priceFormat: { type: "price"; precision: number; minMove: number };
  }): void;
  createPriceLine(options: {
    price: number;
    color: string;
    lineWidth: 1;
    lineStyle: 2;
    axisLabelVisible: boolean;
    title: string;
  }): PriceLineHandle;
  removePriceLine(line: PriceLineHandle): void;
}

export default function PriceChart({
  instrumentId,
  timeframe,
  providerId,
  levels = [],
  historyLoading = false,
  onRetryHistory,
}: PriceChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const quote = useCanonicalQuote(instrumentId);
  const candles = useCandles(instrumentId, timeframe, providerId);
  const chartRef = useRef<ReturnType<typeof createChart> | null>(null);
  const seriesRef = useRef<CandleSeriesHandle | null>(null);
  const quotePriceLineRef = useRef<PriceLineHandle | null>(null);
  const tradePriceLinesRef = useRef<PriceLineHandle[]>([]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const chart = createChart(container, {
      width: Math.max(320, container.clientWidth),
      height: 280,
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: "#737c95",
        fontFamily: '"DM Sans", sans-serif',
      },
      grid: {
        vertLines: { color: "rgba(135,145,170,.12)" },
        horzLines: { color: "rgba(135,145,170,.12)" },
      },
      rightPriceScale: { borderColor: "rgba(135,145,170,.2)" },
      timeScale: { borderColor: "rgba(135,145,170,.2)", timeVisible: true, secondsVisible: false },
      crosshair: { mode: 1 },
      autoSize: true,
    });

    const priceDigits = getInstrumentPriceDigits(instrumentId);
    const series = chart.addSeries(CandlestickSeries, {
      priceFormat: { type: "price", precision: priceDigits, minMove: 1 / (10 ** priceDigits) },
      upColor: "#35a987",
      downColor: "#e98783",
      borderVisible: false,
      wickUpColor: "#35a987",
      wickDownColor: "#e98783",
      priceLineVisible: false,
      lastValueVisible: false,
    });

    chartRef.current = chart;
    seriesRef.current = series as unknown as CandleSeriesHandle;

    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width;
      if (width && width > 0) chart.applyOptions({ width });
    });
    observer.observe(container);

    return () => {
      observer.disconnect();
      for (const line of tradePriceLinesRef.current) {
        series.removePriceLine(line as unknown as Parameters<typeof series.removePriceLine>[0]);
      }
      if (quotePriceLineRef.current) {
        series.removePriceLine(
          quotePriceLineRef.current as unknown as Parameters<typeof series.removePriceLine>[0],
        );
      }
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
      tradePriceLinesRef.current = [];
      quotePriceLineRef.current = null;
    };
  }, []);

  useEffect(() => {
    const precision = getInstrumentPriceDigits(instrumentId);
    seriesRef.current?.applyOptions({
      priceFormat: {
        type: "price",
        precision,
        minMove: 1 / (10 ** precision),
      },
    });
  }, [instrumentId]);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;
    series.setData(candles.map((bar) => ({
      time: bar.time as Time,
      open: bar.open,
      high: bar.high,
      low: bar.low,
      close: bar.close,
    })));
    chartRef.current?.timeScale().fitContent();
  }, [candles]);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;

    for (const line of tradePriceLinesRef.current) {
      series.removePriceLine(line);
    }
    tradePriceLinesRef.current = [];

    for (const level of levels) {
      if (!Number.isFinite(level.price) || level.price <= 0) continue;
      tradePriceLinesRef.current.push(series.createPriceLine({
        price: level.price,
        color: level.color,
        lineWidth: 1,
        lineStyle: 2,
        // Keep every execution level drawn, but avoid stacking tags on the right axis.
        axisLabelVisible: false,
        title: level.label,
      }));
    }
  }, [levels, candles]);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;
    if (quotePriceLineRef.current) {
      series.removePriceLine(quotePriceLineRef.current);
      quotePriceLineRef.current = null;
    }
    // Never plot a cached price from another provider on this feed's candles.
    if (!quote.quote || quote.quote.provider !== providerId) return;
    const displayFreshness = getQuoteDisplayFreshness(quote);
    quotePriceLineRef.current = series.createPriceLine({
      price: quote.quote.price,
      color: displayFreshness === "LIVE" ? "#655ee0" : "#a3a9bc",
      lineWidth: 1,
      lineStyle: 2,
      axisLabelVisible: true,
      title: displayFreshness === "LIVE" ? "PRICE" : "LAST PRICE",
    });
  }, [quote.quote?.price, quote.quote?.provider, quote.quote?.transport, quote.freshness, providerId, candles]);

  return (
    <div className="price-chart-wrap">
      {candles.length === 0 ? (
        <div
          className="chart-loading"
          role={historyLoading ? "status" : undefined}
          aria-live={historyLoading ? "polite" : undefined}
          aria-label={historyLoading ? "Loading chart" : undefined}
        >
          {historyLoading ? (
            <span className="chart-loader" aria-hidden="true" />
          ) : onRetryHistory ? (
            <button type="button" className="chart-history-retry" onClick={onRetryHistory}>
              Reload chart
            </button>
          ) : null}
        </div>
      ) : null}
      <div ref={containerRef} className={"price-chart " + (candles.length === 0 ? "chart-muted" : "")} />
      <div className="chart-source-note">
        <span>ONE CANONICAL QUOTE</span>
        <span>{quote.quote ? "SOURCE TIME " + new Date(quote.quote.sourceTimeMs).toLocaleTimeString() : "WAITING FOR FIRST QUOTE"}</span>
      </div>
    </div>
  );
}
