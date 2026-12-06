const TWO_DECIMAL_INSTRUMENTS = new Set(["XAUUSD", "BTCUSD", "USDNGN"]);
const THREE_DECIMAL_INSTRUMENTS = new Set(["USDJPY"]);

/** Display precision matches the legacy V1 priceDigitsFor() convention. */
export function getInstrumentPriceDigits(instrumentId: string): number {
  const symbol = instrumentId.trim().toUpperCase();
  if (TWO_DECIMAL_INSTRUMENTS.has(symbol)) return 2;
  if (THREE_DECIMAL_INSTRUMENTS.has(symbol)) return 3;
  return 5;
}

export function formatInstrumentPrice(value: number, instrumentId: string): string {
  if (!Number.isFinite(value)) return "—";
  const digits = getInstrumentPriceDigits(instrumentId);
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}
