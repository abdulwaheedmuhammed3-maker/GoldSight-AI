import { useInstrumentMarketState } from "../hooks/use-market-data";
import { formatInstrumentPrice } from "../domain/market-data/instrument-price-format";

interface MarketWatchCardProps {
  symbol: string;
  accent: string;
  category: string;
}

function formatPrice(price: number, instrumentId: string): string {
  return formatInstrumentPrice(price, instrumentId);
}

export default function MarketWatchCard({
  symbol,
  accent,
  category,
}: MarketWatchCardProps) {
  const state = useInstrumentMarketState(symbol);
  const quote = state.quote.quote;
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
        {quote ? formatPrice(quote.price, symbol) : "Waiting for price"}
      </div>

    </article>
  );
}
