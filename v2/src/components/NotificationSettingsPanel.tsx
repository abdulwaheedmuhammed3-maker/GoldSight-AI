import { useEffect, useState } from "react";
import {
  getNotificationPreferences,
  getOutcomeNotificationPermission,
  requestOutcomeNotificationPermission,
  saveNotificationPreferences,
  sendTestNotification,
  type NotificationPreferences,
} from "../domain/signals/notification-service";

type PermissionState = "granted" | "denied" | "unsupported" | "unknown";

export default function NotificationSettingsPanel() {
  const [preferences, setPreferences] = useState<NotificationPreferences>(getNotificationPreferences);
  const [permission, setPermission] = useState<PermissionState>("unknown");
  const [permissionBusy, setPermissionBusy] = useState(false);
  const [testBusy, setTestBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const refreshPermission = () => {
      void getOutcomeNotificationPermission().then((value) => {
        if (active) setPermission(value);
      }).catch(() => {
        if (active) setPermission("unknown");
      });
    };
    refreshPermission();
    window.addEventListener("focus", refreshPermission);
    document.addEventListener("visibilitychange", refreshPermission);
    return () => {
      active = false;
      window.removeEventListener("focus", refreshPermission);
      document.removeEventListener("visibilitychange", refreshPermission);
    };
  }, []);

  const toggleSetupApproval = () => {
    const next = { setups: !preferences.setups };
    setError(null);
    setMessage(null);
    try {
      setPreferences(saveNotificationPreferences(next));
      setMessage(next.setups
        ? "Trading setup and outcome alerts approved for this device."
        : "Trading setup and outcome alerts turned off.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not save notification preferences.");
    }
  };

  const enableDeviceNotifications = async () => {
    setPermissionBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await requestOutcomeNotificationPermission();
      setPermission(result);
      if (result === "granted") {
        setMessage("This device is permitted to display TradeSight notifications. Category approvals remain separate.");
      } else if (result === "unsupported") {
        setError("This device or browser does not support TradeSight notifications.");
      } else {
        setError("Notification permission was not granted. Enable notifications for TradeSight in Android Settings.");
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not enable device notifications.");
      setPermission("denied");
    } finally {
      setPermissionBusy(false);
    }
  };

  const sendTest = async () => {
    setTestBusy(true);
    setMessage(null);
    setError(null);
    try {
      await sendTestNotification();
      setMessage("Test notification scheduled for this device.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not send a test notification.");
    } finally {
      setTestBusy(false);
    }
  };

  const [expanded, setExpanded] = useState(false);

  const permissionLabel = permission === "granted"
    ? "DEVICE ON"
    : permission === "denied"
      ? "DEVICE OFF"
      : permission === "unsupported"
        ? "NOT SUPPORTED"
        : "PERMISSION UNKNOWN";
  const collapsedSummary = (preferences.setups ? "Trading alerts ON" : "Trading alerts OFF") +
    " · " + permissionLabel;

  return (
    <section
      className={"surface notification-settings-panel" + (expanded ? " is-expanded" : " is-collapsed")}
      aria-label="Notification preferences"
    >
      <button
        type="button"
        className="notification-settings-summary"
        aria-expanded={expanded}
        aria-controls="notification-settings-content"
        onClick={() => setExpanded((current) => !current)}
      >
        <span className="notification-settings-summary-copy">
          <strong>Notifications</strong>
          <small>{collapsedSummary}</small>
        </span>
        <span className="notification-settings-chevron" aria-hidden="true">
          {expanded ? "−" : "+"}
        </span>
      </button>

      <div
        id="notification-settings-content"
        className="notification-settings-content"
        hidden={!expanded}
      >
        <div className="notification-settings-heading">
          <div>
            <span className="card-kicker">ALERT DELIVERY</span>
            <h2>Notification preferences</h2>
            <p>Choose which trading events TradeSight can notify you about on this device.</p>
          </div>
          <span className={"notification-device-state" + (permission === "granted" ? " is-enabled" : "")}>
            {permissionLabel}
          </span>
        </div>

        <div className="notification-settings-group">
          <span className="notification-group-label">TRADING ALERTS</span>
          <div className="notification-preference-row">
            <div>
              <strong>Setup sent + entry triggered</strong>
              <small>Saved to Setup History, entry trigger, TP1, TP2, TP3, TP4 and Stop Loss.</small>
            </div>
            <button
              type="button"
              className={"notification-preference-toggle" + (preferences.setups ? " selected" : "")}
              aria-pressed={preferences.setups}
              onClick={toggleSetupApproval}
            >
              {preferences.setups ? "Approved" : "Off"}
            </button>
          </div>
        </div>

        <p className="notification-settings-note">
          Every category starts OFF. Device permission is separate from these approvals. Alerts are recorded in Signal History even when notifications are turned off.
        </p>

        <div className="notification-settings-actions">
          <button
            type="button"
            className="primary-btn"
            onClick={() => void enableDeviceNotifications()}
            disabled={permissionBusy || permission === "granted"}
          >
            {permissionBusy ? "Enabling…" : permission === "granted" ? "Device notifications enabled" : "Enable device notifications"}
          </button>
          <button
            type="button"
            className="secondary-btn"
            onClick={() => void sendTest()}
            disabled={permission !== "granted" || testBusy}
          >
            {testBusy ? "Sending test…" : "Send test notification"}
          </button>
        </div>

        {message ? <p className="notification-settings-message" role="status">{message}</p> : null}
        {error ? <p className="notification-settings-error" role="alert">{error}</p> : null}
      </div>
    </section>
  );
}
