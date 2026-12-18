import React, { useState, useEffect } from 'react';
import { buildUrl } from '../utils/apiConfig';
import './DecoWiFiConfigEditor.css';

/**
 * Message shown by read-only WiFi views (DecoWiFiQoSView) that don't offer a
 * save action. The editor below can change the SSID and password itself.
 */
export const WIFI_CHANGES_UNSUPPORTED_MESSAGE =
  "WiFi changes aren't supported yet; change them in the Deco app";

const SSID_MAX_BYTES = 32;
const PASSWORD_MIN_LENGTH = 8;
const PASSWORD_MAX_LENGTH = 63;
const PRINTABLE_ASCII = /^[\x20-\x7E]+$/;

const BAND_LABELS = {
  band2_4: '2.4 GHz',
  band5: '5 GHz',
  band5_1: '5 GHz',
  band5_2: '5 GHz (2)',
  band6: '6 GHz',
};

const utf8Length = (value) => new TextEncoder().encode(value).length;

const formatBands = (bands) =>
  Array.from(new Set(bands.map((band) => BAND_LABELS[band] || band))).join(', ');

const errorDetail = (data) => {
  const detail = data && data.detail;
  if (typeof detail === 'string' && detail) return detail;
  if (Array.isArray(detail)) {
    const messages = detail.map((item) => (item && item.msg) || '').filter(Boolean);
    if (messages.length) return messages.join('; ');
  }
  return null;
};

/**
 * DecoWiFiConfigEditor Component
 * Shows the current WiFi configuration and lets the user change the network
 * name (SSID) and password. Both apply to every main WiFi band. Band steering
 * is shown read-only; it can't be changed here.
 */
function DecoWiFiConfigEditor() {
  const [config, setConfig] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [successMessage, setSuccessMessage] = useState(null);

  const [ssid, setSsid] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');

  const [pendingChanges, setPendingChanges] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    fetchCurrentConfig();
  }, []);

  const applyConfig = (data) => {
    setConfig(data);
    setSsid((data && data.ssid) || '');
  };

  const fetchCurrentConfig = async () => {
    try {
      setLoading(true);
      setError(null);

      const response = await fetch(buildUrl('/deco/wifi-config'), {
        method: 'GET',
        headers: {
          'Content-Type': 'application/json',
        },
      });

      if (!response.ok) {
        throw new Error(`Failed to fetch WiFi config: ${response.statusText}`);
      }

      applyConfig(await response.json());
    } catch (err) {
      console.error('Error fetching WiFi config:', err);
      setError(`Failed to load current WiFi configuration: ${err.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleRefresh = () => {
    setSuccessMessage(null);
    setPassword('');
    setConfirmPassword('');
    fetchCurrentConfig();
  };

  const clearMessages = () => {
    setError(null);
    setSuccessMessage(null);
  };

  /** Returns {changes} with only the changed fields, or {error}. */
  const collectChanges = () => {
    const currentSsid = (config && config.ssid) || '';
    const changes = {};

    if (ssid !== currentSsid) {
      const bytes = utf8Length(ssid);
      if (bytes < 1 || bytes > SSID_MAX_BYTES) {
        return { error: `Network name (SSID) must be 1-${SSID_MAX_BYTES} bytes` };
      }
      changes.ssid = ssid;
    }

    if (password.length > 0 || confirmPassword.length > 0) {
      if (
        password.length < PASSWORD_MIN_LENGTH ||
        password.length > PASSWORD_MAX_LENGTH
      ) {
        return {
          error: `Password must be ${PASSWORD_MIN_LENGTH}-${PASSWORD_MAX_LENGTH} characters`,
        };
      }
      if (!PRINTABLE_ASCII.test(password)) {
        return {
          error: 'Password may only contain printable ASCII characters (letters, digits, symbols, spaces)',
        };
      }
      if (password !== confirmPassword) {
        return { error: 'Passwords do not match' };
      }
      changes.password = password;
    }

    if (Object.keys(changes).length === 0) {
      return { error: 'No changes to apply' };
    }
    return { changes };
  };

  const handleSubmit = (e) => {
    e.preventDefault();
    if (submitting) return;
    clearMessages();

    const result = collectChanges();
    if (result.error) {
      setError(result.error);
      return;
    }
    setPendingChanges(result.changes);
  };

  const cancelConfirm = () => {
    setPendingChanges(null);
  };

  const confirmAndSubmit = async () => {
    const changes = pendingChanges;
    setPendingChanges(null);
    if (!changes || submitting) return;

    // Only ever send the SSID and password; the backend rejects band steering.
    const body = {};
    if (typeof changes.ssid === 'string') body.ssid = changes.ssid;
    if (typeof changes.password === 'string') body.password = changes.password;

    try {
      setSubmitting(true);
      clearMessages();

      const response = await fetch(buildUrl('/deco/wifi-config'), {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(body),
      });

      const data = await response.json().catch(() => null);

      if (!response.ok || (data && data.success === false)) {
        const detail =
          errorDetail(data) || response.statusText || `HTTP ${response.status}`;
        setError(`Failed to update WiFi configuration: ${detail}`);
        return;
      }

      setPassword('');
      setConfirmPassword('');

      const bands = Array.isArray(data && data.changed_bands) ? data.changed_bands : [];
      setSuccessMessage(
        bands.length
          ? `WiFi settings updated on ${formatBands(bands)}. Devices will reconnect with the new settings.`
          : 'WiFi settings updated. Devices will reconnect with the new settings.'
      );

      if (data && data.updated_config) {
        applyConfig(data.updated_config);
      } else {
        // The backend couldn't re-read the config (the router is usually still
        // reconnecting). Keep the success state and show the saved SSID; the
        // user can press Refresh later.
        applyConfig({ ...config, ...(typeof body.ssid === 'string' ? { ssid: body.ssid } : {}) });
      }
    } catch (err) {
      // Never log the request body: it can contain the new password.
      setError(`Failed to update WiFi configuration: ${err.message}`);
    } finally {
      setSubmitting(false);
    }
  };

  if (loading) {
    return (
      <div className="wifi-config-editor">
        <div className="editor-loading">
          <div className="spinner"></div>
          <p>Loading WiFi configuration...</p>
        </div>
      </div>
    );
  }

  const bandSteering = Boolean(config?.band_steering_enabled);
  const passwordMismatch =
    confirmPassword.length > 0 && password !== confirmPassword;

  return (
    <div className="wifi-config-editor">
      <div className="editor-container">
        <h2>WiFi Configuration</h2>
        <p className="editor-description">
          Change the network name (SSID) and password of your main WiFi
        </p>

        {error && (
          <div className="editor-error" role="alert">
            <div className="error-icon">!</div>
            <div className="error-text">{error}</div>
          </div>
        )}

        {successMessage && (
          <div className="editor-success" role="status">
            <div className="success-icon">✓</div>
            <div className="success-text">{successMessage}</div>
          </div>
        )}

        {config && (
          <form className="editor-form" onSubmit={handleSubmit} noValidate>
            <div className="form-group">
              <span className="form-label">Current Network Name (SSID)</span>
              <p className="readonly-value ssid-value">{config.ssid || 'Unknown'}</p>
            </div>

            <div className="form-group">
              <label htmlFor="wifi-ssid" className="form-label">
                Network Name (SSID)
              </label>
              <input
                id="wifi-ssid"
                type="text"
                className="form-input"
                value={ssid}
                onChange={(e) => {
                  setSsid(e.target.value);
                  clearMessages();
                }}
                disabled={submitting}
                autoComplete="off"
                spellCheck="false"
              />
              <div className="field-hint">1-32 bytes. Applies to every main WiFi band.</div>
            </div>

            <div className="form-group">
              <label htmlFor="wifi-password" className="form-label">
                New Password
                <span className="field-optional">(optional)</span>
              </label>
              <input
                id="wifi-password"
                type="password"
                className="form-input"
                value={password}
                onChange={(e) => {
                  setPassword(e.target.value);
                  clearMessages();
                }}
                disabled={submitting}
                autoComplete="new-password"
                placeholder="Leave blank to keep the current password"
              />
              <div className="field-hint">
                8-63 characters; printable ASCII only (letters, digits, symbols, spaces).
              </div>
            </div>

            <div className="form-group">
              <label htmlFor="wifi-confirm-password" className="form-label">
                Confirm New Password
              </label>
              <input
                id="wifi-confirm-password"
                type="password"
                className="form-input"
                value={confirmPassword}
                onChange={(e) => {
                  setConfirmPassword(e.target.value);
                  clearMessages();
                }}
                disabled={submitting}
                autoComplete="new-password"
                aria-invalid={passwordMismatch}
              />
              {passwordMismatch && (
                <div className="field-error">Passwords do not match</div>
              )}
            </div>

            <div className="form-group band-steering-group">
              <span className="form-label">Band Steering</span>
              <p className="readonly-value band-steering-value">
                {bandSteering ? 'Enabled' : 'Disabled'}
              </p>
              <div className="field-hint">
                Band steering automatically moves devices between 2.4 GHz and 5 GHz
                bands. It can't be changed here; use the Deco app.
              </div>
            </div>

            <div className="form-actions">
              <button type="submit" className="btn btn-primary" disabled={submitting}>
                {submitting ? 'Saving...' : 'Save'}
              </button>
              <button
                type="button"
                onClick={handleRefresh}
                className="btn btn-secondary"
                disabled={submitting}
              >
                Refresh
              </button>
            </div>
          </form>
        )}

        {!config && (
          <div className="form-actions">
            <button type="button" onClick={handleRefresh} className="btn btn-secondary">
              Refresh
            </button>
          </div>
        )}
      </div>

      {pendingChanges && (
        <div className="dialog-overlay">
          <div
            className="dialog-container"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="wifi-confirm-title"
            aria-describedby="wifi-confirm-warning"
            onKeyDown={(e) => {
              if (e.key === 'Escape') cancelConfirm();
            }}
          >
            <div className="dialog-header">
              <h3 id="wifi-confirm-title">Apply WiFi changes?</h3>
            </div>

            <div className="dialog-body">
              <div className="changes-list">
                {typeof pendingChanges.ssid === 'string' && (
                  <div className="change-item">
                    <span className="change-label">Network name:</span>
                    <span className="change-value">{pendingChanges.ssid}</span>
                  </div>
                )}
                {typeof pendingChanges.password === 'string' && (
                  <div className="change-item">
                    <span className="change-label">Password:</span>
                    <span className="change-value">will be changed</span>
                  </div>
                )}
              </div>

              <p className="dialog-warning" id="wifi-confirm-warning">
                Changing the WiFi name or password applies to every main WiFi band
                (2.4 GHz, 5 GHz and 6 GHz). Every device will disconnect until it
                reconnects with the new settings.
              </p>
            </div>

            <div className="dialog-actions">
              <button type="button" onClick={confirmAndSubmit} className="btn btn-primary">
                Apply Changes
              </button>
              <button
                type="button"
                onClick={cancelConfirm}
                className="btn btn-secondary"
                autoFocus
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default DecoWiFiConfigEditor;
