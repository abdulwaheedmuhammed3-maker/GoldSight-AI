import { useInstrumentMarketState } from "../hooks/use-market-data";
import { getQuoteDisplayFreshness } from "../domain/market-data/quote-store";

interface MarketWatchCardProps {
  symbol: string;
  accent: string;
  category: string;
}

function formatPrice(price: number, digits: number): string {
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    useGrouping: true,
  }).format(price);
}

export default function MarketWatchCard({
  symbol,
  accent,
  category,
}: MarketWatchCardProps) {
  const state = useInstrumentMarketState(symbol);
  const quote = state.quote.quote;
  const displayFreshness = getQuoteDisplayFreshness(state.quote);
  const statusLabel = quote
    ? displayFreshness
    : state.feedStatus === "CONNECTING"
      ? "CONNECTING"
      : state.feedStatus === "ERROR"
        ? "FEED ERROR"
        : state.feedStatus === "CONNECTED"
          ? "WAITING FOR TICK"
          : "DISCONNECTED";
  const statusTone = quote
    ? displayFreshness === "LIVE" ? "live"
      : displayFreshness === "SNAPSHOT" ? "snapshot"
        : displayFreshness.toLowerCase()
    : state.feedStatus === "ERROR" || state.feedStatus === "DISCONNECTED"
      ? "offline"
      : "waiting";
  const statusDetail = state.detail || state.quote.lastError || quote?.provider || state.quote.activeProvider || "No market feed is connected.";

  return (
    <article className={"market-card accent-" + accent}>
      <div className="market-card-head">
        <div className="instrument-ident">
          <span className="instrument-token">{symbol.slice(0, 1)}</span>
          <div><strong>{symbol}</strong></div>
        </div>
        <span className="instrument-category">{category}</span>
      </div>

      <div className="market-card-price">
        {quote ? formatPrice(quote.price, quote.digits) : "Waiting for first valid quote"}
      </div>

      <div className="market-card-foot">
        <span className={"state-pill " + statusTone}><i />{statusLabel}</span>
        <span className="quote-note" title={statusDetail}>{statusDetail}</span>
      </div>
    </article>
  );
}
