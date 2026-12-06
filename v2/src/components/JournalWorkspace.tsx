import { useEffect, useMemo, useState } from "react";
import {
  summarizeTradeJournalRecords,
  tradeJournalRepository,
  type TradeJournalRecord,
} from "../domain/trades/trade-journal";
import { useVisibleInstrumentSymbols } from "../hooks/use-visible-instruments";
timeframesfunction displayDate(value: number): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(value);
}

function formatPrice(value: number): string {
  return new Intl.NumberFormat(undefined, { maximumFractionDigits: 6 }).format(value);
}

export default function JournalWorkspace() {
  const instruments = useVisibleInstrumentSymbols();
  const visibleInstrumentSet = useMemo(() => new Set<string>(instruments), [instruments]);
  const [records, setRecords] = useState<readonly TradeJournalRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [filter, setFilter] = useState("ALL");

  useEffect(() => {
    if (filter !== "ALL" && !visibleInstrumentSet.has(filter)) {
      setFilter("ALL");
    }
  }, [filter, visibleInstrumentSet]);

  useEffect(() => {
    let active = true;
    void tradeJournalRepository.list()
      .then((items) => {
        if (active) setRecords(items);
      })
      .catch((error: unknown) => {
        if (active) setLoadError(error instanceof Error ? error.message : "Could not open the local journal.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, []);

  const visibleRecords = useMemo(
    () => records.filter((record) =>
      visibleInstrumentSet.has(record.instrumentId) &&
      (filter === "ALL" || record.instrumentId === filter),
    ),
    [filter, records, visibleInstrumentSet],
  );

  const removeRecord = async (id: string) => {
    setMessage(null);
    try {
      await tradeJournalRepository.delete(id);
      setRecords((current) => current.filter((record) => record.id !== id));
      setMessage("Trade removed from this device.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Trade could not be deleted.");
    }
  };

  const summary = useMemo(
    () => summarizeTradeJournalRecords(visibleRecords),
    [visibleRecords],
  );

  return (
    <div className="journal-workspace">
      <section className="journal-summary-strip">
        <div><small>RECORDED TRADES</small><strong>{summary.count}</strong></div>
        <div><small>WIN RATE</small><strong>{summary.count ? summary.winRate.toFixed(1) + "%" : "—"}</strong></div>
        <div><small>NET RESULT</small><strong className={summary.netR > 0 ? "is-positive" : summary.netR < 0 ? "is-negative" : ""}>{summary.count ? (summary.netR > 0 ? "+" : "") + summary.netR.toFixed(2) + "R" : "—"}</strong></div>
      </section>

      <section className="journal-history-panel surface">
        <div className="journal-history-heading">
          <div><span className="card-kicker">YOUR RECORDS</span><h2>Trade history</h2></div>
          <label className="journal-history-filter">
            <span>INSTRUMENT</span>
            <select id="journal-instrument-filter" aria-label="Filter trades by instrument" value={filter} onChange={(event) => setFilter(event.target.value)}>
              <option value="ALL">All instruments</option>
              {instruments.map((symbol) => <option key={symbol} value={symbol}>{symbol}</option>)}
            </select>
          </label>
        </div>
        {loading ? <p className="journal-empty">Loading your local trades…</p> : null}
        {loadError ? <p className="journal-error">{loadError}</p> : null}
        {!loading && !loadError && visibleRecords.length === 0 ? (
          <div className="journal-empty-state"><span>▤</span><strong>No trades recorded yet</strong><p>Previously saved records stay in this browser or app installation.</p></div>
        ) : null}
        <div className="journal-record-list">
          {visibleRecords.map((record) => (
            <article className="journal-record" key={record.id}>
              <div className="journal-record-main">
                <div className="journal-record-title"><strong>{record.instrumentId}</strong><span className={record.side === "BUY" ? "journal-side-buy" : "journal-side-sell"}>{record.side}</span><small>{record.timeframe.toUpperCase()}</small></div>
                <p>{displayDate(record.closedAtMs)} · Entry {formatPrice(record.entryPrice)} · Exit {formatPrice(record.exitPrice)}</p>
                {record.notes ? <p className="journal-record-notes">{record.notes}</p> : null}
              </div>
              <div className="journal-record-result">
                <strong className={record.resultR > 0 ? "is-positive" : record.resultR < 0 ? "is-negative" : ""}>{record.resultR > 0 ? "+" : ""}{record.resultR.toFixed(2)}R</strong>
                <span className={"journal-outcome outcome-" + record.outcome.toLowerCase()}>{record.outcome}</span>
                <button type="button" onClick={() => void removeRecord(record.id)} aria-label={"Delete " + record.instrumentId + " trade"}>Delete</button>
              </div>
            </article>
          ))}
        </div>
        <p className="journal-storage-note">These entries are stored locally. They do not sync to another device and are not connected to a broker account.</p>
      </section>
    </div>
  );
}
