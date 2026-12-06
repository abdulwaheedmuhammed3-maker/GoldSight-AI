const PROVIDER_FAMILIES = ["exness", "binance", "oanda", "biquote", "siftingio"];

function providerFamily(value) {
  const raw = String(value || "").trim().toLowerCase();
  if (!raw) return null;
  for (const family of PROVIDER_FAMILIES) {
    if (raw.includes(family)) return family;
  }
  if (raw.includes("metatrader") || raw === "mt5" || raw.startsWith("mt5 ")) return "mt5";
  return raw;
}

export function sameDemoPriceSource(expected, observed) {
  const expectedFamily = providerFamily(expected);
  const observedFamily = providerFamily(observed);
  return Boolean(expectedFamily && observedFamily && expectedFamily === observedFamily);
}

function finitePositive(value) {
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : null;
}

function remainingPositionFraction(trade) {
  const defaults = [50, 25, 12.5];
  const percentages = [1, 2, 3].map((index, offset) => {
    const value = Number(trade[`tp${index}_close_pct`]);
    return Number.isFinite(value) && value >= 0 && value <= 100 ? value : defaults[offset];
  });
  const completed = [
    Boolean(trade.tp1_done),
    Boolean(trade.tp2_done),
    Boolean(trade.tp3_done),
  ];
  const realizedPercent = percentages.reduce(
    (total, value, index) => total + (completed[index] ? value : 0),
    0,
  );
  return Math.max(0, (100 - realizedPercent) / 100);
}

/**
 * Calculate an indicative mark for a simulated position. The quote must be
 * fresh and from the same provider family that produced the original setup.
 * Non-Exness prices are allowed for paper P/L estimates, but remain marked as
 * reference prices rather than broker-verified CFD prices.
 */
export function calculateDemoPositionMark(trade, quote, nowMs = Date.now()) {
  if (!trade || !quote || quote.status !== "LIVE") {
    return { price: null, pnl: null, reason: "NO CURRENT QUOTE", reference: false };
  }

  if (!sameDemoPriceSource(trade.setup_provider, quote.provider)) {
    return { price: null, pnl: null, reason: "WAITING FOR ORIGINAL PRICE SOURCE", reference: false };
  }

  const updatedAt = Date.parse(quote.updated_at || "");
  if (!Number.isFinite(updatedAt) || !Number.isFinite(nowMs)) {
    return { price: null, pnl: null, reason: "QUOTE TIME UNAVAILABLE", reference: false };
  }
  const ageMs = nowMs - updatedAt;
  const maximumAgeMs = String(trade.symbol || '').toUpperCase() === "BTCUSD" ? 5_000 : 30_000;
  const fresh = ageMs >= -30_000 && ageMs <= maximumAgeMs;
  if (ageMs < -30_000 || (!fresh && quote.allow_stale !== true)) {
    return { price: null, pnl: null, reason: "QUOTE NOT CURRENT", reference: false, fresh: false };
  }

  const storedMark = quote.use_mid_price === true;
  const reference = storedMark || providerFamily(quote.provider) !== "exness";
  const side = String(trade.side || "").toUpperCase();
  if (side !== "BUY" && side !== "SELL") {
    return { price: null, pnl: null, reason: "INVALID TRADE SIDE", reference };
  }

  const quoteBid = finitePositive(quote.bid);
  const quoteAsk = finitePositive(quote.ask);
  const quotePrice = finitePositive(quote.price);
  // For broker quotes use the executable close side. For reference feeds use
  // bid/ask where supplied, otherwise the current reference price.
  const closePrice = storedMark
    ? quotePrice
    : side === "BUY"
      ? (quoteBid || (reference ? quotePrice : null))
      : (quoteAsk || (reference ? quotePrice : null));
  if (!closePrice) {
    return { price: null, pnl: null, reason: "CLOSING PRICE UNAVAILABLE", reference };
  }

  const entry = finitePositive(trade.entry);
  const riskDistance = entry && finitePositive(trade.stop_loss)
    ? Math.abs(entry - Number(trade.stop_loss))
    : 0;
  const lot = finitePositive(trade.lot_size);
  const contractSize = finitePositive(trade.contract_size);
  const quoteToAccountRate = finitePositive(trade.quote_to_account_rate);
  const hasContractSizing = Boolean(lot && contractSize && quoteToAccountRate);
  if (!entry || (!hasContractSizing && !riskDistance)) {
    return { price: closePrice, pnl: null, reason: "INVALID RISK DISTANCE", reference };
  }

  const direction = side === "BUY" ? 1 : -1;
  const signedMove = (closePrice - entry) * direction;
  let pnl = null;

  if (hasContractSizing) {
    pnl = signedMove * lot * contractSize * quoteToAccountRate;
  } else {
    const riskAmount = finitePositive(trade.risk_amount);
    if (riskAmount && riskDistance > 0) {
      pnl = riskAmount * remainingPositionFraction(trade) * (signedMove / riskDistance);
    }
  }

  if (!Number.isFinite(pnl)) {
    return { price: closePrice, pnl: null, reason: "POSITION SIZING UNAVAILABLE", reference, fresh };
  }
  // Avoid rendering a mathematical -0 as a loss at exact breakeven.
  if (Math.abs(pnl) < 1e-10) pnl = 0;

  return {
    price: closePrice,
    pnl,
    reason: !fresh
      ? "LAST KNOWN SOURCE-MATCHED MARK"
      : reference ? "SOURCE-MATCHED REFERENCE ESTIMATE" : "LIVE BROKER ESTIMATE",
    reference,
    fresh,
  };
}

/**
 * Summarise only open positions that have a fresh, source-matched mark. If a
 * quote is missing, retain the priced positions' estimate and disclose the
 * coverage instead of blanking every account metric.
 */
export function summarizeDemoPnl(balance, startingBalance, marks, openCount) {
  const safeMarks = Array.isArray(marks) ? marks : [];
  const validMarks = safeMarks.filter(
    (mark) => typeof mark?.pnl === "number" && Number.isFinite(mark.pnl),
  );
  const totalOpen = Math.max(0, Number(openCount) || 0);
  const pricedCount = Math.min(totalOpen, validMarks.length);
  const roundMoney = (value) => Number(value.toFixed(2));
  const floatingPnlRaw = validMarks.reduce((total, mark) => total + mark.pnl, 0);
  const floatingPnl = roundMoney(floatingPnlRaw);
  const available = totalOpen === 0 || pricedCount > 0;
  const partial = pricedCount < totalOpen;
  const accountBalance = Number(balance);
  const initialBalance = Number(startingBalance);
  const equity = Number.isFinite(accountBalance) && available
    ? roundMoney(accountBalance + floatingPnl)
    : null;
  const totalPnl = equity != null && Number.isFinite(initialBalance)
    ? roundMoney(equity - initialBalance)
    : null;

  return {
    available,
    partial,
    complete: pricedCount === totalOpen,
    pricedCount,
    totalOpen,
    floatingPnl: available ? floatingPnl : null,
    equity,
    totalPnl,
  };
}


export function resolveDemoCloseLabel(closeReason, pnl) {
  const reason = String(closeReason || "CLOSED").toUpperCase();
  const hasRealisedPnl = pnl !== null && pnl !== undefined && Number.isFinite(Number(pnl));
  const profitable = hasRealisedPnl && Number(pnl) >= 0;
  if (reason === "SL" && profitable) return "PROFIT";
  if (reason.startsWith("TP")) return reason + " HIT";
  if (reason === "SL") return "SL HIT";
  if (reason === "MANUAL") return "MANUAL EXIT";
  return reason.replace(/_/g, " ");
}

export function demoPnlTone(pnl) {
  if (pnl === null || pnl === undefined || !Number.isFinite(Number(pnl))) return "neutral";
  return Number(pnl) >= 0 ? "profit" : "loss";
}


/**
 * Use the demo engine's last source-validated mark when no current tick is
 * available. A stale mark is still useful as a clearly-labelled estimate;
 * it is never reported as a live quote.
 */
export function calculateDemoStoredPositionMark(trade, nowMs = Date.now()) {
  const price = finitePositive(trade?.last_mark_price);
  const savedAt = trade?.last_mark_at || trade?.opened_at || null;
  if (!price || !savedAt) {
    return { price: null, pnl: null, reason: "NO SAVED DEMO MARK", reference: true, fresh: false };
  }

  const timestampKnown = Boolean(trade?.last_mark_at);
  const mark = calculateDemoPositionMark(trade, {
    status: "LIVE",
    provider: trade.setup_provider,
    price,
    updated_at: savedAt,
    use_mid_price: true,
    allow_stale: true,
  }, nowMs);

  if (mark.pnl == null) return { ...mark, fresh: false };
  const isEntryBaseline = Math.abs(price - Number(trade.entry)) <= Math.max(1e-8, Math.abs(Number(trade.entry)) * 1e-10);
  return {
    ...mark,
    fresh: Boolean(timestampKnown && mark.fresh),
    reason: !timestampKnown
      ? isEntryBaseline ? "ENTRY MARK · WAITING FOR FIRST MARKET QUOTE" : "LAST MARK · TIMESTAMP UNKNOWN"
      : mark.fresh ? "RECENT DEMO MARK" : "LAST VALID MARK · LIVE QUOTE UNAVAILABLE",
    timestampKnown,
  };
}
