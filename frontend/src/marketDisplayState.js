export function marketDisplayState(market, session) {
  // A fresh scheduled-session response outranks cached feed status. This lets
  // the closed banner appear even when candles are unavailable, and disappear
  // at the scheduled reopen without ever showing a "MARKET OPEN" label.
  const sessionStatus = String(session?.market_status || '').toUpperCase();
  const scheduled = sessionStatus || String(market?.market_status || '').toUpperCase();
  const feed = String(market?.status || '').toUpperCase();

  if (scheduled === 'MARKET_CLOSED') return 'MARKET_CLOSED';
  if (sessionStatus === 'OPEN' && feed === 'MARKET_CLOSED') return 'OFFLINE';
  if (feed === 'MARKET_CLOSED') return 'MARKET_CLOSED';
  if (feed === 'LIVE' || feed === 'STALE' || feed === 'PARTIAL' || feed === 'OFFLINE') return feed;
  return 'OFFLINE';
}

export function marketHasActionableSetup(market) {
  if (marketDisplayState(market) !== 'LIVE' || String(market?.status || '').toUpperCase() !== 'LIVE') return false;
  const signal = market?.signal;
  const side = String(signal?.status || signal?.side || '').toUpperCase();
  return signal?.signal_fresh !== false && (side === 'BUY' || side === 'SELL');
}
