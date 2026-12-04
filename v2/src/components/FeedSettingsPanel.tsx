import { useEffect, useState } from "react";
import {
  connectSiftingIoFeeds,
  disconnectSiftingIoFeeds,
  FEED_CONNECTION_CHANGED_EVENT,
  getAppliedSiftingIoSymbols,
} from "../domain/market-data/runtime";
import { COMMODITY_SYMBOLS } from "../domain/market-data/instrument-catalog";
import {
  MAX_FREE_LIVE_SUBSCRIPTIONS,
  hasSameSymbolPriority,
  readSelectedSiftingIoSymbols,
  SUPPORTED_FOREX_SYMBOLS,
} from "../domain/market-data/feed-preferences";
import {
  canPersistMarketCredentials,
  clearSiftingIoCredential,
  readSiftingIoCredential,
  saveSiftingIoCredential,
} from "../domain/market-data/secure-credentials";
import {
  announceFeedSelectionChanged,
  FEED_SELECTION_STORAGE_KEY,
} from "../domain/market-data/feed-preferences";

const FOREX_FEED_SYMBOLS = SUPPORTED_FOREX_SYMBOLS.map((symbol) => ({
  symbol,
  market: "forex" as const,
}));

const COMMODITY_FEED_SYMBOLS = COMMODITY_SYMBOLS.map((symbol) => ({
  symbol,
  market: "commodities" as const,
}));

const FEED_SYMBOLS = [...FOREX_FEED_SYMBOLS, ...COMMODITY_FEED_SYMBOLS] as const;

type FeedSymbol = (typeof FEED_SYMBOLS)[number]["symbol"];
const initialSelectedSymbols = (): FeedSymbol[] =>
  readSelectedSiftingIoSymbols().filter((symbol): symbol is FeedSymbol =>
    FEED_SYMBOLS.some((item) => item.symbol === symbol),
  );
const initialAppliedSymbols = (): FeedSymbol[] =>
  getAppliedSiftingIoSymbols().filter((symbol): symbol is FeedSymbol =>
    FEED_SYMBOLS.some((item) => item.symbol === symbol),
  );

export default function FeedSettingsPanel() {
  const [apiKey, setApiKey] = useState("");
  const [selectedSymbols, setSelectedSymbols] = useState<FeedSymbol[]>(initialSelectedSymbols);
  const [appliedSymbols, setAppliedSymbols] = useState<FeedSymbol[]>(initialAppliedSymbols);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [rememberKey, setRememberKey] = useState(true);
  const [hasSavedCredential, setHasSavedCredential] = useState(false);
  const secureStorageAvailable = canPersistMarketCredentials();

  useEffect(() => {
    let active = true;
    void readSiftingIoCredential()
      .then((savedKey) => {
        if (active) setHasSavedCredential(Boolean(savedKey));
      })
      .catch((error: unknown) => {
        console.error("[TradeSight] Saved market-data credential could not be read.", error);
      });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    const refreshAppliedSelection = () => setAppliedSymbols(initialAppliedSymbols());
    window.addEventListener(FEED_CONNECTION_CHANGED_EVENT, refreshAppliedSelection);
    return () => window.removeEventListener(FEED_CONNECTION_CHANGED_EVENT, refreshAppliedSelection);
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem(FEED_SELECTION_STORAGE_KEY, JSON.stringify(selectedSymbols));
      announceFeedSelectionChanged();
    } catch (error) {
      console.error("[TradeSight] Instrument preferences could not be saved.", error);
    }
  }, [selectedSymbols]);

  const toggleSymbol = (symbol: FeedSymbol) => {
    if (selectedSymbols.includes(symbol)) {
      setSelectedSymbols((current) => current.filter((item) => item !== symbol));
      return;
    }
    if (selectedSymbols.length >= MAX_FREE_LIVE_SUBSCRIPTIONS) return;
    setSelectedSymbols((current) => [...current, symbol]);
    setMessage(null);
  };

  const connectSelected = async () => {
    let key = apiKey.trim();
    if (!key && secureStorageAvailable && hasSavedCredential) {
      try {
        key = (await readSiftingIoCredential())?.trim() ?? "";
      } catch (error) {
        console.error("[TradeSight] Saved market-data credential could not be read.", error);
        return;
      }
    }
    if (!key) return;
    if (selectedSymbols.length > MAX_FREE_LIVE_SUBSCRIPTIONS) return;
    if (selectedSymbols.length === 0) return;

    setBusy(true);
    try {
      if (secureStorageAvailable) {
        try {
          if (rememberKey) {
            await saveSiftingIoCredential(key);
            setHasSavedCredential(true);
          } else {
            await clearSiftingIoCredential();
            setHasSavedCredential(false);
          }
        } catch (storageError) {
          console.error("[TradeSight] Device key could not be stored securely; the feed remains session-scoped.");
          console.warn("TradeSight could not persist the SiftingIO credential.", storageError);
        }
      } else {
      }

      connectSiftingIoFeeds(key, selectedSymbols);
      setAppliedSymbols([...selectedSymbols]);
      setApiKey("");
      const streamingFx = selectedSymbols.filter((symbol) =>
        FEED_SYMBOLS.find((item) => item.symbol === symbol)?.market === "forex",
      ).length;
      const streamingCommodities = selectedSymbols.filter((symbol) =>
        FEED_SYMBOLS.find((item) => item.symbol === symbol)?.market === "commodities",
      ).length;
      setMessage(
        "Feed connections started for " + streamingFx + " Forex and " + streamingCommodities +
        " commodity selections.",
      );
    } catch (error) {
      console.error("[TradeSight] Market-data feed connection failed.", error);
      setMessage(null);
    } finally {
      setBusy(false);
    }
  };

  const disconnectFeeds = async () => {
    disconnectSiftingIoFeeds();
    setAppliedSymbols([]);
    try {
      await clearSiftingIoCredential();
      setHasSavedCredential(false);
      setMessage("SiftingIO disconnected and the saved device key was deleted. Reopening TradeSight will not reconnect until you connect again.");
    } catch {
      setMessage("SiftingIO disconnected, but the saved key could not be deleted. Please try Disconnect again.");
    }
  };

  const selectionIsApplied = hasSameSymbolPriority(selectedSymbols, appliedSymbols);

  return (
    <section className="surface feed-settings-panel">
      <div className="surface-heading">
        <div>
          <span className="card-kicker">DIRECT MARKET FEEDS</span>
          <h2>Forex and commodities connections</h2>
          <p>Choose the Forex pairs and commodities you want TradeSight to watch. Instruments are displayed by their trading symbols.</p>
        </div>
        <span className="chart-state">{secureStorageAvailable ? "SECURE DEVICE KEY" : "SESSION KEY"}</span>
      </div>

      <div className="feed-instrument-picker">
        <div className="feed-picker-heading">
          <strong>Preferred streaming symbols</strong>
          <span>{selectedSymbols.length}/{MAX_FREE_LIVE_SUBSCRIPTIONS} shared slots</span>
        </div>

        <div className="feed-symbol-grid">
          {FEED_SYMBOLS.map(({ symbol }) => (
            <label className={"feed-symbol-option " + (selectedSymbols.includes(symbol) ? "selected" : "")} key={symbol}>
              <input
                type="checkbox"
                checked={selectedSymbols.includes(symbol)}
                disabled={
                  !selectedSymbols.includes(symbol) &&
                  selectedSymbols.length >= MAX_FREE_LIVE_SUBSCRIPTIONS
                }
                onChange={() => toggleSymbol(symbol)}
              />
              <span>
                <strong>{symbol}</strong>
                {selectedSymbols.includes(symbol) ? <small>Priority {selectedSymbols.indexOf(symbol) + 1}</small> : null}
              </span>
            </label>
          ))}
        </div>
        <details className="feed-plan-details"><summary>Feed plan details</summary><p>The SiftingIO free plan provides five shared WebSocket symbol subscriptions across Forex and commodities. Selection order determines priority. Stream acknowledgement is required for signal scans and TP/SL monitoring. The free tier is for individual internal, non-commercial use; each permitted user must use their own key.</p></details>
      </div>

      <label className="feed-key-label" htmlFor="sifting-api-key">SiftingIO API key</label>
      {secureStorageAvailable ? (
        <label className="feed-remember-key">
          <input
            type="checkbox"
            checked={rememberKey}
            onChange={(event) => setRememberKey(event.target.checked)}
          />
          <span>
            <strong>Remember this key securely on this Android device</strong>
            <small>Encrypted with Android Keystore. TradeSight will reconnect your saved feeds when you reopen the app.</small>
          </span>
        </label>
      ) : null}
      {hasSavedCredential ? (
        <div className="feed-message" role="status">
          A SiftingIO key is saved securely on this device. Feeds reconnect automatically when TradeSight starts. Enter a new key below only to replace it.
        </div>
      ) : null}
      <div className="feed-key-row">
        <input
          id="sifting-api-key"
          type="password"
          autoComplete="off"
          spellCheck={false}
          value={apiKey}
          onChange={(event) => setApiKey(event.target.value)}
          placeholder={hasSavedCredential ? "Enter a new key to replace the saved key" : "Paste a dedicated market-data key"}
        />
        <button
          className="primary-btn"
          type="button"
          onClick={connectSelected}
          disabled={busy || (!apiKey.trim() && !(secureStorageAvailable && hasSavedCredential))}
        >
          {busy
            ? "Connecting..."
            : apiKey.trim()
              ? "Connect selected feeds"
              : !selectionIsApplied && appliedSymbols.length > 0
                ? "Apply selection & reconnect"
                : appliedSymbols.length > 0
                  ? "Reconnect saved feeds"
                  : "Connect saved feeds"}
        </button>
      </div>
      <button className="text-btn feed-disconnect" type="button" onClick={disconnectFeeds}>
        Disconnect SiftingIO feeds
      </button>

      {message ? <div className="feed-message" role="status">{message}</div> : null}


      <details className="feed-security-details"><summary>Credential security details</summary>
<strong>Free-tier and credential handling</strong>
        <p>On Android, the optional remembered key is encrypted with a device-bound AES key held by Android Keystore; it is not written in plaintext to localStorage or IndexedDB. In browser/PWA mode, the key remains in memory only and must be entered again after a restart. Disconnect deletes the remembered key. SiftingIO requires the key in the WebSocket connection URL, so it may be visible in browser developer tools or connection diagnostics while connected. Use a dedicated, revocable market-data key only. Each user must use their own key for their own permitted use; do not embed a shared key in the public website. Never enter a broker password, Exness private key or account login here.</p>
      </details>
    </section>
  );
}
