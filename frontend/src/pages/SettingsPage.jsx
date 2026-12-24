import React, { useState, useEffect } from 'react';
import { buildUrl } from '../utils/apiConfig';
import { ToastContainer, useToasts } from '../components/Toast';
import './SettingsPage.css';

const SETTINGS_SECTIONS = [
  { id: 'theme', label: 'Theme' },
  { id: 'deco', label: 'Deco' },
  { id: 'hiboost', label: 'HiBoost' },
  { id: 'chester', label: 'Chester' },
];

function SettingsPage({ theme = 'blue-steel', onThemeChange = () => {}, hiboostEnabled = true }) {
  const { toasts, push: pushToast, dismiss: dismissToast } = useToasts();
  const [activeSection, setActiveSection] = useState('theme');
  const [decoMode, setDecoMode] = useState('cloud');
  const [decoUsername, setDecoUsername] = useState('');
  const [decoPassword, setDecoPassword] = useState('');
  const [localEndpoint, setLocalEndpoint] = useState('');
  const [decoStatus, setDecoStatus] = useState(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);

  // HiBoost settings
  const [hiboostAccount, setHiboostAccount] = useState('');
  const [hiboostPassword, setHiboostPassword] = useState('');
  const [hiboostStatus, setHiboostStatus] = useState(null);
  const [hiboostSaving, setHiboostSaving] = useState(false);
  const [hiboostTesting, setHiboostTesting] = useState(false);
  const [hiboostResult, setHiboostResult] = useState(null);

  // Chester settings
  const [chesterHost, setChesterHost] = useState('192.168.12.1');
  const [chesterPort, setChesterPort] = useState(80);
  const [chesterUsername, setChesterUsername] = useState('admin');
  const [chesterPassword, setChesterPassword] = useState('');
  const [chesterHttps, setChesterHttps] = useState(false);
  const [chesterStatus, setChesterStatus] = useState(null);
  const [chesterSaving, setChesterSaving] = useState(false);
  const [chesterTesting, setChesterTesting] = useState(false);
  const [chesterResult, setChesterResult] = useState(null);

  useEffect(() => {
    fetchDecoStatus();
    fetchChesterStatus();
    if (hiboostEnabled) fetchHiboostStatus();
  }, []);

  // 2026-05-07: Highlight the active section in the sticky nav as the user scrolls
  useEffect(() => {
    const sectionEls = SETTINGS_SECTIONS
      .map((s) => ({ id: s.id, el: document.getElementById(`settings-section-${s.id}`) }))
      .filter((x) => x.el);
    if (sectionEls.length === 0) return undefined;
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio);
        if (visible[0]) {
          const match = sectionEls.find((s) => s.el === visible[0].target);
          if (match) setActiveSection(match.id);
        }
      },
      { rootMargin: '-30% 0px -50% 0px', threshold: [0, 0.25, 0.5, 1] }
    );
    sectionEls.forEach(({ el }) => observer.observe(el));
    return () => observer.disconnect();
  }, []);

  const fetchDecoStatus = async () => {
    try {
      const response = await fetch(buildUrl('/settings/deco/status'));
      if (response.ok) {
        const data = await response.json();
        setDecoStatus(data);
        if (data.username) setDecoUsername(data.username);
        if (data.mode) setDecoMode(data.mode);
        setLocalEndpoint(data.local_endpoint || '');
      }
    } catch (err) {
      console.error('Failed to fetch Deco status:', err);
    }
  };

  const fetchChesterStatus = async () => {
    try {
      const response = await fetch(buildUrl('/settings/chester/status'));
      if (response.ok) {
        const data = await response.json();
        setChesterStatus(data);
        if (data.host) setChesterHost(data.host);
        if (data.username) setChesterUsername(data.username);
        if (data.use_https !== undefined) setChesterHttps(Boolean(data.use_https));
      }
    } catch (err) {
      console.error('Failed to fetch Chester status:', err);
    }
  };

  const saveDeco = async () => {
    setSaving(true);
    setTestResult(null);
    try {
      const response = await fetch(buildUrl('/settings/deco/credentials'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          username: decoUsername,
          password: decoPassword,
          mode: decoMode,
          local_endpoint: localEndpoint.trim() || null,
        }),
      });
      if (response.ok) {
        await fetchDecoStatus();
        setTestResult({ success: true, message: 'Credentials saved successfully.' });
        pushToast('Deco credentials saved.', 'success');
      } else {
        const { detail } = await response.json().catch(() => ({}));
        const reason = typeof detail === 'string' ? ` ${detail}` : '';
        setTestResult({ success: false, message: `Failed to save credentials.${reason}` });
        pushToast('Failed to save Deco credentials.', 'error');
      }
    } catch (err) {
      setTestResult({ success: false, message: `Error: ${err.message}` });
      pushToast(`Deco save error: ${err.message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const testDeco = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const response = await fetch(buildUrl('/settings/deco/test'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          username: decoUsername,
          password: decoPassword,
          mode: decoMode,
          local_endpoint: localEndpoint.trim() || null,
        }),
      });
      if (response.ok) {
        const data = await response.json();
        setTestResult(data);
        pushToast(
          data.success ? 'Deco connection succeeded.' : `Deco test failed: ${data.message || 'unknown error'}`,
          data.success ? 'success' : 'error'
        );
      } else {
        const { detail } = await response.json().catch(() => ({}));
        const reason = typeof detail === 'string' ? ` ${detail}` : '';
        setTestResult({ success: false, message: `Test request failed.${reason}` });
        pushToast('Deco test request failed.', 'error');
      }
    } catch (err) {
      setTestResult({ success: false, message: `Connection error: ${err.message}` });
      pushToast(`Deco connection error: ${err.message}`, 'error');
    } finally {
      setTesting(false);
    }
  };

  const saveChester = async () => {
    setChesterSaving(true);
    setChesterResult(null);
    try {
      const response = await fetch(buildUrl('/settings/chester/credentials'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          host: chesterHost,
          port: Number(chesterPort),
          username: chesterUsername,
          password: chesterPassword,
          use_https: chesterHttps,
          verify_ssl: false,
        }),
      });
      const data = await response.json();
      setChesterResult(data);
      await fetchChesterStatus();
      pushToast(
        data.success ? 'Chester credentials saved.' : `Chester save failed: ${data.message || 'unknown error'}`,
        data.success ? 'success' : 'error'
      );
    } catch (err) {
      setChesterResult({ success: false, message: `Error: ${err.message}` });
      pushToast(`Chester save error: ${err.message}`, 'error');
    } finally {
      setChesterSaving(false);
    }
  };

  const testChester = async () => {
    setChesterTesting(true);
    setChesterResult(null);
    try {
      const response = await fetch(buildUrl('/settings/chester/test'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          host: chesterHost,
          port: Number(chesterPort),
          username: chesterUsername,
          password: chesterPassword,
          use_https: chesterHttps,
          verify_ssl: false,
        }),
      });
      const data = await response.json();
      setChesterResult(data);
      pushToast(
        data.success ? 'Chester connection succeeded.' : `Chester test failed: ${data.message || 'unknown error'}`,
        data.success ? 'success' : 'error'
      );
    } catch (err) {
      setChesterResult({ success: false, message: `Error: ${err.message}` });
      pushToast(`Chester connection error: ${err.message}`, 'error');
    } finally {
      setChesterTesting(false);
    }
  };

  const fetchHiboostStatus = async () => {
    try {
      const response = await fetch(buildUrl('/settings/hiboost/status'));
      if (response.ok) {
        const data = await response.json();
        setHiboostStatus(data);
        if (data.account) setHiboostAccount(data.account);
      }
    } catch (err) {
      console.error('Failed to fetch HiBoost status:', err);
    }
  };

  const saveHiboost = async () => {
    setHiboostSaving(true);
    setHiboostResult(null);
    try {
      const response = await fetch(buildUrl('/settings/hiboost/credentials'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ account: hiboostAccount, password: hiboostPassword }),
      });
      const data = await response.json();
      setHiboostResult(data);
      await fetchHiboostStatus();
      pushToast(
        data.success ? 'HiBoost credentials saved.' : `HiBoost save failed: ${data.message || 'unknown error'}`,
        data.success ? 'success' : 'error'
      );
    } catch (err) {
      setHiboostResult({ success: false, message: `Error: ${err.message}` });
      pushToast(`HiBoost save error: ${err.message}`, 'error');
    } finally {
      setHiboostSaving(false);
    }
  };

  const testHiboost = async () => {
    setHiboostTesting(true);
    setHiboostResult(null);
    try {
      const response = await fetch(buildUrl('/settings/hiboost/test'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ account: hiboostAccount, password: hiboostPassword }),
      });
      const data = await response.json();
      setHiboostResult(data);
      pushToast(
        data.success ? 'HiBoost connection succeeded.' : `HiBoost test failed: ${data.message || 'unknown error'}`,
        data.success ? 'success' : 'error'
      );
    } catch (err) {
      setHiboostResult({ success: false, message: `Error: ${err.message}` });
      pushToast(`HiBoost connection error: ${err.message}`, 'error');
    } finally {
      setHiboostTesting(false);
    }
  };

  const scrollToSection = (id) => {
    setActiveSection(id);
    const el = document.getElementById(`settings-section-${id}`);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  };

  return (
    <div className="settings-page">
      <h1>Settings</h1>
      <p>Configure integrations and credentials</p>

      <nav className="settings-section-nav" aria-label="Settings sections">
        {SETTINGS_SECTIONS.filter((s) => hiboostEnabled || s.id !== 'hiboost').map((s) => (
          <button
            key={s.id}
            type="button"
            className={`settings-section-tab ${activeSection === s.id ? 'active' : ''}`}
            onClick={() => scrollToSection(s.id)}
            aria-current={activeSection === s.id ? 'true' : undefined}
          >
            {s.label}
          </button>
        ))}
      </nav>

      <ToastContainer toasts={toasts} onDismiss={dismissToast} />

      <div className="settings-section" id="settings-section-theme">
        <h2>Interface Theme</h2>
        <p className="section-description">Choose a professional color system for the dashboard.</p>
        <div className="theme-picker">
          <button
            type="button"
            className={`theme-option ${theme === 'blue-steel' ? 'active' : ''}`}
            onClick={() => onThemeChange('blue-steel')}
          >
            <span className="theme-name">Blue Steel</span>
            <span className="theme-note">Clean blue enterprise palette</span>
            <span className="theme-preview theme-preview-blue-steel" aria-hidden="true" />
          </button>
          <button
            type="button"
            className={`theme-option ${theme === 'deep-slate' ? 'active' : ''}`}
            onClick={() => onThemeChange('deep-slate')}
          >
            <span className="theme-name">Deep Slate</span>
            <span className="theme-note">Muted slate-blue operations palette</span>
            <span className="theme-preview theme-preview-deep-slate" aria-hidden="true" />
          </button>
        </div>
      </div>

      {/* Deco Settings */}
      <div className="settings-section" id="settings-section-deco">
        <h2>TP-Link Deco</h2>
        <p className="section-description">Connect to your Deco mesh network via cloud or local API</p>

        {decoStatus && (
          <div className={`status-banner ${decoStatus.authenticated ? 'connected' : decoStatus.configured ? 'disconnected' : 'disconnected'}`}>
            <span className={`status-dot ${decoStatus.authenticated ? 'green' : decoStatus.configured ? 'yellow' : 'red'}`} aria-hidden="true"></span>
            {decoStatus.authenticated
              ? `Connected (${decoStatus.mode} API)`
              : decoStatus.configured
              ? 'Credentials saved but not authenticated'
              : 'Not configured'}
          </div>
        )}

        <div className="mode-toggle">
          <button
            className={`mode-btn ${decoMode === 'cloud' ? 'active' : ''}`}
            onClick={() => setDecoMode('cloud')}
            type="button"
          >
            <h3>Cloud API</h3>
            <p>wap.tplinkcloud.com</p>
          </button>
          <button
            className={`mode-btn ${decoMode === 'local' ? 'active' : ''}`}
            onClick={() => setDecoMode('local')}
            type="button"
          >
            <h3>Local LAN</h3>
            <p>Direct router connection</p>
          </button>
        </div>

        <div className="form-group">
          <label htmlFor="deco-username">
            {decoMode === 'cloud' ? 'TP-Link Account Email' : 'Router Username'}
          </label>
          <input
            id="deco-username"
            type="text"
            value={decoUsername}
            onChange={(e) => setDecoUsername(e.target.value)}
            placeholder={decoMode === 'cloud' ? 'your@email.com' : 'admin'}
          />
        </div>

        <div className="form-group">
          <label htmlFor="deco-password">Password</label>
          <input
            id="deco-password"
            type="password"
            value={decoPassword}
            onChange={(e) => setDecoPassword(e.target.value)}
            placeholder="Enter password"
          />
        </div>

        {/* Cloud mode still asks the main Deco itself for nodes and device names. */}
        <div className="form-group">
          <label htmlFor="local-endpoint">
            {decoMode === 'cloud' ? 'Main Deco address (for node details)' : 'Local Endpoint URL'}
          </label>
          <input
            id="local-endpoint"
            type="text"
            value={localEndpoint}
            onChange={(e) => setLocalEndpoint(e.target.value)}
            placeholder="http://192.168.0.1"
          />
        </div>

        {testResult && (
          <div className={`test-result ${testResult.success ? 'success' : 'failure'}`}>
            {testResult.success ? '\u2713' : '\u2717'} {testResult.message}
          </div>
        )}

        <div className="btn-row">
          <button className="btn btn-primary" onClick={saveDeco} disabled={saving || !decoUsername || !decoPassword}>
            {saving ? 'Saving...' : 'Save Credentials'}
          </button>
          <button className="btn btn-secondary" onClick={testDeco} disabled={testing || !decoUsername || !decoPassword}>
            {testing ? 'Testing...' : 'Test Connection'}
          </button>
        </div>
      </div>

      {/* HiBoost Settings */}
      {hiboostEnabled && (
        <div className="settings-section" id="settings-section-hiboost">
          <h2>HiBoost Signal Booster</h2>
          <p className="section-description">
            Connect to your HiBoost signal booster via Signal Supervisor cloud API
          </p>

          {hiboostStatus && (
            <div className={`status-banner ${hiboostStatus.configured ? 'connected' : 'disconnected'}`}>
              <span className={`status-dot ${hiboostStatus.configured ? 'green' : 'red'}`} aria-hidden="true"></span>
              {hiboostStatus.authenticated
                ? 'Connected to Signal Supervisor'
                : hiboostStatus.configured
                ? 'Credentials saved'
                : 'Not configured'}
            </div>
          )}

          <div className="form-group">
            <label htmlFor="hiboost-account">Account (Phone or Email)</label>
            <input
              id="hiboost-account"
              type="text"
              value={hiboostAccount}
              onChange={(e) => setHiboostAccount(e.target.value)}
              placeholder="Phone number or email"
            />
          </div>

          <div className="form-group">
            <label htmlFor="hiboost-password">Password</label>
            <input
              id="hiboost-password"
              type="password"
              value={hiboostPassword}
              onChange={(e) => setHiboostPassword(e.target.value)}
              placeholder="Enter password"
            />
          </div>

          {hiboostResult && (
            <div className={`test-result ${hiboostResult.success ? 'success' : 'failure'}`}>
              {hiboostResult.success ? '\u2713' : '\u2717'} {hiboostResult.message}
              {hiboostResult.device_count != null && ` (${hiboostResult.device_count} device${hiboostResult.device_count !== 1 ? 's' : ''})`}
            </div>
          )}

          <div className="btn-row">
            <button
              className="btn btn-primary"
              onClick={saveHiboost}
              disabled={hiboostSaving || !hiboostAccount || !hiboostPassword}
            >
              {hiboostSaving ? 'Saving...' : 'Save Credentials'}
            </button>
            <button
              className="btn btn-secondary"
              onClick={testHiboost}
              disabled={hiboostTesting || !hiboostAccount || !hiboostPassword}
            >
              {hiboostTesting ? 'Testing...' : 'Test Connection'}
            </button>
          </div>
        </div>
      )}

      {/* Chester Settings */}
      <div className="settings-section" id="settings-section-chester">
        <h2>Chester Router (ImmortalWrt/OpenWrt)</h2>
        <p className="section-description">
          Connect to your Chester router using OpenWrt ubus/rpcd API
        </p>

        {chesterStatus && (
          <div className={`status-banner ${chesterStatus.authenticated ? 'connected' : 'disconnected'}`}>
            <span className={`status-dot ${chesterStatus.authenticated ? 'green' : 'red'}`} aria-hidden="true"></span>
            {chesterStatus.authenticated
              ? `Connected (${chesterStatus.endpoint})`
              : chesterStatus.configured
              ? 'Credentials saved but not authenticated'
              : 'Not configured'}
          </div>
        )}

        <div className="form-group">
          <label htmlFor="chester-host">Router Host/IP</label>
          <input
            id="chester-host"
            type="text"
            value={chesterHost}
            onChange={(e) => setChesterHost(e.target.value)}
            placeholder="192.168.1.1"
          />
        </div>

        <div className="form-group">
          <label htmlFor="chester-port">Port</label>
          <input
            id="chester-port"
            type="number"
            value={chesterPort}
            onChange={(e) => setChesterPort(e.target.value)}
            placeholder="80"
          />
        </div>

        <div className="form-group">
          <label htmlFor="chester-username">Username</label>
          <input
            id="chester-username"
            type="text"
            value={chesterUsername}
            onChange={(e) => setChesterUsername(e.target.value)}
            placeholder="root"
          />
        </div>

        <div className="form-group">
          <label htmlFor="chester-password">Password</label>
          <input
            id="chester-password"
            type="password"
            value={chesterPassword}
            onChange={(e) => setChesterPassword(e.target.value)}
            placeholder="Router password"
          />
        </div>

        <div className="form-group">
          <label>
            <input
              type="checkbox"
              checked={chesterHttps}
              onChange={(e) => setChesterHttps(e.target.checked)}
            />{' '}
            Use HTTPS
          </label>
        </div>

        {chesterResult && (
          <div className={`test-result ${chesterResult.success ? 'success' : 'failure'}`}>
            {chesterResult.success ? '\u2713' : '\u2717'} {chesterResult.message}
          </div>
        )}

        <div className="btn-row">
          <button
            className="btn btn-primary"
            onClick={saveChester}
            disabled={chesterSaving || !chesterHost || !chesterUsername || !chesterPassword}
          >
            {chesterSaving ? 'Saving...' : 'Save Chester Credentials'}
          </button>
          <button
            className="btn btn-secondary"
            onClick={testChester}
            disabled={chesterTesting || !chesterHost || !chesterUsername || !chesterPassword}
          >
            {chesterTesting ? 'Testing...' : 'Test Chester Connection'}
          </button>
        </div>
      </div>
    </div>
  );
}

export default SettingsPage;
