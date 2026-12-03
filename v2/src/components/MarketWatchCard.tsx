import { useInstrumentMarketState } from "../hooks/use-market-data";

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
      </div>
    </article>
  );
}
