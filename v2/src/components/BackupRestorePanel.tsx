import { useRef, useState, type ChangeEvent } from "react";
import {
  createEncryptedBackup,
  restoreEncryptedBackup,
  type BackupRestoreResult,
  inspectBackupContents,
  type BackupContentsSummary,
} from "../domain/backup/backup-service";
import { canSaveBackupToDevice, saveBackupToDevice } from "../native/backup-file";

function backupFilename(): string {
  // Include time as well as date so repeated exports never silently reuse the
  // same Android document and cannot accidentally target an older empty file.
  const timestamp = new Date().toISOString().replace(/[:.]/g, "-");
  return "tradesight-backup-" + timestamp + ".json";
}

export default function BackupRestorePanel() {
  const fileInput = useRef<HTMLInputElement>(null);
  const [passphrase, setPassphrase] = useState("");
  const [busy, setBusy] = useState<"inspect" | "export" | "restore" | null>(null);
  const [summary, setSummary] = useState<BackupContentsSummary | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [restored, setRestored] = useState<BackupRestoreResult | null>(null);

  const inspectContents = async () => {
    setBusy("inspect");
    setMessage(null);
    setError(null);
    try {
      const current = await inspectBackupContents();
      setSummary(current);
      setMessage("Saved data check complete. Review the demo positions count before creating the backup.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "TradeSight could not inspect its saved data.");
    } finally {
      setBusy(null);
    }
  };

  const exportBackup = async () => {
    setBusy("export");
    setMessage(null);
    setError(null);
    setRestored(null);
    try {
      const current = await inspectBackupContents();
      setSummary(current);
      const encrypted = await createEncryptedBackup(passphrase);
      const expectedBytes = new TextEncoder().encode(encrypted).byteLength;
      if (expectedBytes === 0) throw new Error("TradeSight generated an empty backup. No file was saved.");
      const fileName = backupFilename();

      if (canSaveBackupToDevice()) {
        const result = await saveBackupToDevice(fileName, encrypted);
        if (!result.saved) {
          setMessage("Backup save cancelled. No file was saved.");
          return;
        }
        const providerSizeDetail = result.providerSizeAvailable
          ? " Android storage also reports " + (result.providerSizeBytes ?? 0).toLocaleString() + " bytes."
          : " Android did not expose file-size metadata, but the saved content was read back and verified.";
        const positionDetail = current.demoPositions === 0
          ? " IMPORTANT: the current saved demo database contains zero positions, so this backup cannot contain your previous demo trades."
          : " It includes " + current.demoPositions + " demo positions (" +
            current.openDemoPositions + " open, " + current.closedDemoPositions + " closed).";
        setMessage(
          "Backup saved and verified: " + (result.fileName ?? fileName) +
          " · " + (result.bytesWritten ?? expectedBytes).toLocaleString() + " bytes read back." +
          providerSizeDetail + positionDetail + " Keep the password safe.",
        );
        return;
      }

      // Browser/PWA fallback: the browser handles the download destination.
      const blob = new Blob([encrypted], { type: "application/json;charset=utf-8" });
      if (blob.size !== expectedBytes || blob.size === 0) {
        throw new Error("The generated browser backup file is empty or incomplete.");
      }
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = fileName;
      anchor.rel = "noopener";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
      setMessage(
        "Encrypted backup generated (" + blob.size.toLocaleString() + " bytes). Check the browser download list and confirm the file is not 0 bytes. Keep the password safe." +
        (current.demoPositions === 0 ? " WARNING: the current saved demo database contains zero positions; this file cannot contain your previous demo trades." : " Includes " + current.demoPositions + " demo positions."),
      );
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "TradeSight could not create the backup.");
    } finally {
      setBusy(null);
    }
  };

  const chooseRestoreFile = () => {
    setError(null);
    setMessage(null);
    fileInput.current?.click();
  };

  const restoreFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setBusy("restore");
    setMessage(null);
    setError(null);
    setRestored(null);
    try {
      if (file.size === 0) {
        throw new Error("This backup file is empty (0 bytes). It cannot be restored. Do not delete your current TradeSight app data.");
      }
      const contents = await file.text();
      if (!contents.trim()) {
        throw new Error("This backup file contains no data. It cannot be restored.");
      }
      const result = await restoreEncryptedBackup(contents, passphrase);
      setRestored(result);
      setMessage("Backup restored successfully. Existing local records were merged; nothing was deleted.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "TradeSight could not restore this backup.");
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="surface backup-restore-panel">
      <div className="surface-heading">
        <div>
          <span className="card-kicker">YOUR DATA</span>
          <h2>Backup and restore</h2>
          <p>Keep your demo account, completed demo trades, setups, outcomes and feed preferences safe when changing or reinstalling TradeSight.</p>
        </div>
        <span className="chart-state">ENCRYPTED</span>
      </div>

      <label className="feed-key-label" htmlFor="backup-passphrase">Backup password</label>
      <input
        id="backup-passphrase"
        className="backup-passphrase"
        type="password"
        autoComplete="new-password"
        value={passphrase}
        onChange={(event) => setPassphrase(event.target.value)}
        minLength={8}
        placeholder="At least 8 characters"
      />
      <p className="feed-plan-note">
        AES-256-GCM encryption. Restore with the same password. The SiftingIO API key is not included. On Android, choose Downloads or another folder in the system save window.
      </p>

      {summary ? (
        <div className="backup-restore-counts backup-content-preview" aria-live="polite">
          <strong>Data currently available to back up</strong>
          <span>{summary.demoAccountPresent ? "Demo account found" : "No demo account found"} · {summary.demoPositions} demo positions ({summary.openDemoPositions} open, {summary.closedDemoPositions} closed)</span>
          <span>{summary.setups} setups · {summary.outcomeEvents} outcome events · {summary.journalRecords} legacy journal records</span>
          <span>{summary.quotes} cached quotes · {summary.candleSets} candle sets · {summary.selectedFeedSymbols} selected feeds</span>
          {summary.demoPositions === 0 ? (
            <span className="backup-content-warning">No demo positions are currently present in the saved demo database. A backup made now cannot restore the previous positions.</span>
          ) : null}
        </div>
      ) : null}
      <div className="backup-actions">
        <button
          className="text-btn"
          type="button"
          onClick={() => void inspectContents()}
          disabled={busy !== null}
        >
          {busy === "inspect" ? "Checking saved data…" : "Check saved data"}
        </button>
        <button
          className="primary-btn"
          type="button"
          onClick={() => void exportBackup()}
          disabled={busy !== null || passphrase.trim().length < 8}
        >
          {busy === "export" ? "Creating backup…" : "Create encrypted backup"}
        </button>
        <button
          className="text-btn"
          type="button"
          onClick={chooseRestoreFile}
          disabled={busy !== null || passphrase.trim().length < 8}
        >
          {busy === "restore" ? "Restoring…" : "Restore backup file"}
        </button>
        <input
          ref={fileInput}
          className="backup-file-input"
          type="file"
          accept=".json,application/json"
          onChange={(event) => void restoreFile(event)}
        />
      </div>

      {message ? <div className="feed-message backup-success" role="status">{message}</div> : null}
      {error ? <div className="feed-message backup-error" role="alert">{error}</div> : null}
      {restored ? (
        <div className="backup-restore-counts">
          <strong>Restored from {new Date(restored.createdAt).toLocaleString()}</strong>
          <span>{restored.demoPositions} demo positions · {restored.activeAndClosedSetups} setups · {restored.outcomeEvents} TP/SL events</span>
          <span>{restored.candleSets} candle-history sets · {restored.quotes} cached quotes · {restored.selectedFeedSymbols} selected feeds</span>
          <span>{restored.demoAccountPresent ? "Demo account restored" : "No demo account in this backup"}</span>
        </div>
      ) : null}
    </section>
  );
}
