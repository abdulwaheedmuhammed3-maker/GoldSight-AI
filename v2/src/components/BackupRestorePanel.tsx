import { useRef, useState, type ChangeEvent } from "react";
import {
  createEncryptedBackup,
  restoreEncryptedBackup,
  type BackupRestoreResult,
} from "../domain/backup/backup-service";
import { canSaveBackupToDevice, saveBackupToDevice } from "../native/backup-file";

function backupFilename(): string {
  return "tradesight-backup-" + new Date().toISOString().slice(0, 10) + ".json";
}

export default function BackupRestorePanel() {
  const fileInput = useRef<HTMLInputElement>(null);
  const [passphrase, setPassphrase] = useState("");
  const [busy, setBusy] = useState<"export" | "restore" | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [restored, setRestored] = useState<BackupRestoreResult | null>(null);

  const exportBackup = async () => {
    setBusy("export");
    setMessage(null);
    setError(null);
    setRestored(null);
    try {
      const encrypted = await createEncryptedBackup(passphrase);
      const fileName = backupFilename();

      if (canSaveBackupToDevice()) {
        const result = await saveBackupToDevice(fileName, encrypted);
        if (!result.saved) {
          setMessage("Backup save cancelled. No file was saved.");
          return;
        }
        setMessage(
          "Backup saved successfully as " + (result.fileName ?? fileName) +
          ". Android confirmed the file was written to the folder you selected. Keep the password safe.",
        );
        return;
      }

      // Browser/PWA fallback: the browser handles the download destination.
      const blob = new Blob([encrypted], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = fileName;
      anchor.rel = "noopener";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
      setMessage("Backup download requested from your browser. Check its download list and keep the password safe.");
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
      const contents = await file.text();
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
          <p>Keep your journal, demo account, setups, outcomes and feed preferences safe when changing or reinstalling TradeSight.</p>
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
        This password encrypts your backup with AES-256-GCM. TradeSight cannot recover it if you forget it. The SiftingIO API key is never included. On Android, a system save window opens after creation; choose Downloads or another folder to finish saving.
      </p>

      <div className="backup-actions">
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
          <span>{restored.journalRecords} journal records · {restored.activeAndClosedSetups} setups · {restored.outcomeEvents} TP/SL events</span>
          <span>{restored.candleSets} candle-history sets · {restored.quotes} cached quotes · {restored.selectedFeedSymbols} selected feeds</span>
          <span>{restored.demoAccountPresent ? "Demo account restored" : "No demo account in this backup"} · {restored.demoPositions} demo positions</span>
        </div>
      ) : null}
    </section>
  );
}
