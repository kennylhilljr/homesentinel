import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import '@testing-library/jest-dom';
import DecoWiFiConfigEditor from './DecoWiFiConfigEditor';

// Mock apiConfig module
vi.mock('../utils/apiConfig', () => ({
  buildUrl: vi.fn((endpoint) => `/api${endpoint}`),
  __esModule: true,
}));

// Mock fetch
global.fetch = vi.fn();

const WIFI_URL = '/api/deco/wifi-config';

describe('DecoWiFiConfigEditor Component', () => {
  const mockWiFiConfig = {
    ssid: 'TestNetwork',
    bands: ['band2_4', 'band5_1', 'band6'],
    channel_2_4ghz: 6,
    channel_5ghz: 36,
    channel_6ghz: 37,
    band_steering_enabled: true,
    timestamp: '2026-03-06T12:00:00Z',
    cache_info: {
      ttl_seconds: 60,
    },
  };

  let getConfig;
  let putResponse;

  const jsonResponse = (status, body) => ({
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? 'OK' : 'Error',
    json: async () => body,
  });

  beforeEach(() => {
    vi.clearAllMocks();
    getConfig = { ...mockWiFiConfig };
    putResponse = null;
    fetch.mockImplementation(async (url, opts) => {
      if ((opts?.method ?? 'GET') === 'PUT') {
        const body = JSON.parse(opts.body);
        if (putResponse) return putResponse(body);
        return jsonResponse(200, {
          success: true,
          changed_bands: ['band2_4', 'band5_1', 'band6'],
          updated_config: { ...getConfig, ...(body.ssid ? { ssid: body.ssid } : {}) },
        });
      }
      return jsonResponse(200, getConfig);
    });
  });

  afterEach(() => {
    vi.resetAllMocks();
  });

  const putCalls = () =>
    fetch.mock.calls.filter(([, opts]) => (opts?.method ?? 'GET') === 'PUT');

  const putBodies = () => putCalls().map(([, opts]) => JSON.parse(opts.body));

  const renderLoaded = async () => {
    const utils = render(<DecoWiFiConfigEditor />);
    await screen.findByLabelText('Network Name (SSID)');
    return utils;
  };

  const setSsid = (value) =>
    fireEvent.change(screen.getByLabelText('Network Name (SSID)'), { target: { value } });
  const setPassword = (value) =>
    fireEvent.change(screen.getByLabelText(/^New Password/), { target: { value } });
  const setConfirm = (value) =>
    fireEvent.change(screen.getByLabelText('Confirm New Password'), { target: { value } });
  const clickSave = () => fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  const getDialog = () => screen.getByRole('alertdialog');
  const confirmDialog = () =>
    fireEvent.click(within(getDialog()).getByRole('button', { name: /Apply Changes/i }));

  test('test_editor_shows_loading_state_on_mount', () => {
    fetch.mockImplementation(() => new Promise(() => {}));

    const { container } = render(<DecoWiFiConfigEditor />);

    expect(container.querySelector('.editor-loading')).toBeInTheDocument();
  });

  test('test_editor_loads_and_shows_current_ssid', async () => {
    const { container } = await renderLoaded();

    expect(container.querySelector('.ssid-value')).toHaveTextContent('TestNetwork');
    expect(screen.getByLabelText('Network Name (SSID)')).toHaveValue('TestNetwork');
    expect(screen.getByLabelText(/^New Password/)).toHaveValue('');
    expect(screen.getByLabelText('Confirm New Password')).toHaveValue('');
    expect(fetch).toHaveBeenCalledWith(WIFI_URL, expect.objectContaining({ method: 'GET' }));
  });

  test('test_editor_shows_band_steering_read_only', async () => {
    const { container } = await renderLoaded();

    expect(container.querySelector('.band-steering-value')).toHaveTextContent('Enabled');
    expect(screen.getByText(/can't be changed here/i)).toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  });

  test('test_editor_shows_disabled_band_steering', async () => {
    getConfig = { ...mockWiFiConfig, band_steering_enabled: false };

    const { container } = await renderLoaded();

    expect(container.querySelector('.band-steering-value')).toHaveTextContent('Disabled');
  });

  test('test_editor_shows_unknown_when_ssid_missing', async () => {
    getConfig = {};

    const { container } = await renderLoaded();

    expect(container.querySelector('.ssid-value')).toHaveTextContent('Unknown');
  });

  test('test_editor_has_no_unsupported_notice', async () => {
    const { container } = await renderLoaded();

    expect(container.querySelector('.editor-notice')).not.toBeInTheDocument();
    expect(screen.queryByText(/aren't supported yet/)).not.toBeInTheDocument();
  });

  test('test_save_with_no_changes_shows_error_and_sends_no_put', async () => {
    await renderLoaded();

    clickSave();

    expect(await screen.findByText('No changes to apply')).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(putCalls()).toHaveLength(0);
  });

  test('test_ssid_change_confirms_then_sends_only_ssid', async () => {
    const { container } = await renderLoaded();

    setSsid('New');
    clickSave();

    const dialog = getDialog();
    expect(dialog).toHaveTextContent(/every main WiFi band/i);
    expect(dialog).toHaveTextContent(/2\.4 GHz, 5 GHz and 6 GHz/);
    expect(dialog).toHaveTextContent(/Every device will disconnect until it reconnects/i);
    expect(dialog).toHaveTextContent('New');
    expect(putCalls()).toHaveLength(0);

    confirmDialog();

    await waitFor(() => expect(putCalls()).toHaveLength(1));
    const [url, opts] = putCalls()[0];
    expect(url).toBe(WIFI_URL);
    expect(opts.body).toBe(JSON.stringify({ ssid: 'New' }));
    expect(putBodies()[0]).toEqual({ ssid: 'New' });

    expect(await screen.findByText(/WiFi settings updated/)).toBeInTheDocument();
    expect(container.querySelector('.ssid-value')).toHaveTextContent('New');
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  });

  test('test_ssid_validation_counts_utf8_bytes', async () => {
    await renderLoaded();

    // 11 x 3-byte characters = 33 bytes (only 11 characters).
    setSsid('€'.repeat(11));
    clickSave();
    expect(await screen.findByText(/1-32 bytes/, { selector: '.error-text' })).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();

    setSsid('');
    clickSave();
    expect(await screen.findByText(/1-32 bytes/, { selector: '.error-text' })).toBeInTheDocument();

    // 10 x 3-byte characters = 30 bytes is fine.
    setSsid('€'.repeat(10));
    clickSave();
    expect(getDialog()).toBeInTheDocument();
    expect(putCalls()).toHaveLength(0);
  });

  test('test_password_change_requires_match', async () => {
    await renderLoaded();

    setPassword('correct horse');
    setConfirm('correct house');
    clickSave();

    expect(
      await screen.findByText('Passwords do not match', { selector: '.error-text' })
    ).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(putCalls()).toHaveLength(0);
  });

  test('test_password_change_requires_length', async () => {
    await renderLoaded();

    setPassword('short');
    setConfirm('short');
    clickSave();
    expect(await screen.findByText(/Password must be 8-63 characters/)).toBeInTheDocument();

    setPassword('x'.repeat(64));
    setConfirm('x'.repeat(64));
    clickSave();
    expect(await screen.findByText(/Password must be 8-63 characters/)).toBeInTheDocument();

    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(putCalls()).toHaveLength(0);
  });

  test('test_password_change_requires_printable_ascii', async () => {
    await renderLoaded();

    setPassword('pässwörd123');
    setConfirm('pässwörd123');
    clickSave();

    expect(await screen.findByText(/printable ASCII/, { selector: '.error-text' })).toBeInTheDocument();
    expect(putCalls()).toHaveLength(0);
  });

  test('test_password_only_change_sends_only_password', async () => {
    const consoleLog = vi.spyOn(console, 'log');
    await renderLoaded();

    setPassword('NewPass 123!');
    setConfirm('NewPass 123!');
    clickSave();

    const dialog = getDialog();
    expect(dialog).not.toHaveTextContent('NewPass 123!');
    confirmDialog();

    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0][1].body).toBe(JSON.stringify({ password: 'NewPass 123!' }));

    expect(await screen.findByText(/WiFi settings updated/)).toBeInTheDocument();
    expect(screen.getByLabelText(/^New Password/)).toHaveValue('');
    expect(screen.getByLabelText('Confirm New Password')).toHaveValue('');
    expect(screen.getByLabelText('Network Name (SSID)')).toHaveValue('TestNetwork');

    for (const args of consoleLog.mock.calls) {
      expect(JSON.stringify(args)).not.toContain('NewPass 123!');
    }
    consoleLog.mockRestore();
  });

  test('test_ssid_and_password_change_sends_both', async () => {
    await renderLoaded();

    setSsid('Both');
    setPassword('abcdefgh');
    setConfirm('abcdefgh');
    clickSave();
    confirmDialog();

    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putBodies()[0]).toEqual({ ssid: 'Both', password: 'abcdefgh' });
  });

  test('test_cancel_sends_no_put', async () => {
    const { container } = await renderLoaded();

    setSsid('New');
    clickSave();
    fireEvent.click(within(getDialog()).getByRole('button', { name: 'Cancel' }));

    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(putCalls()).toHaveLength(0);
    expect(container.querySelector('.ssid-value')).toHaveTextContent('TestNetwork');
    expect(screen.getByLabelText('Network Name (SSID)')).toHaveValue('New');
  });

  test('test_escape_cancels_dialog_without_put', async () => {
    await renderLoaded();

    setSsid('New');
    clickSave();
    fireEvent.keyDown(getDialog(), { key: 'Escape' });

    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(putCalls()).toHaveLength(0);
  });

  test('test_server_400_detail_is_shown', async () => {
    putResponse = () => jsonResponse(400, { detail: 'SSID contains unsupported characters' });
    const { container } = await renderLoaded();

    setSsid('New');
    clickSave();
    confirmDialog();

    expect(
      await screen.findByText(/SSID contains unsupported characters/)
    ).toBeInTheDocument();
    expect(screen.queryByText(/WiFi settings updated/)).not.toBeInTheDocument();
    expect(container.querySelector('.ssid-value')).toHaveTextContent('TestNetwork');
  });

  test('test_server_501_detail_is_shown', async () => {
    putResponse = () =>
      jsonResponse(501, { detail: 'WiFi changes are not supported on this Deco firmware' });
    await renderLoaded();

    setPassword('abcdefgh');
    setConfirm('abcdefgh');
    clickSave();
    confirmDialog();

    expect(
      await screen.findByText(/WiFi changes are not supported on this Deco firmware/)
    ).toBeInTheDocument();
  });

  test('test_server_502_detail_is_shown', async () => {
    putResponse = () => jsonResponse(502, { detail: 'Deco router did not respond' });
    await renderLoaded();

    setSsid('New');
    clickSave();
    confirmDialog();

    expect(await screen.findByText(/Deco router did not respond/)).toBeInTheDocument();
  });

  test('test_band_steering_never_in_put_body', async () => {
    await renderLoaded();

    setSsid('New');
    clickSave();
    confirmDialog();
    await screen.findByText(/WiFi settings updated/);

    setPassword('abcdefgh');
    setConfirm('abcdefgh');
    clickSave();
    confirmDialog();
    await waitFor(() => expect(putCalls()).toHaveLength(2));

    for (const body of putBodies()) {
      expect(Object.keys(body).every((key) => key === 'ssid' || key === 'password')).toBe(true);
      expect(body).not.toHaveProperty('band_steering');
      expect(body).not.toHaveProperty('band_steering_enabled');
    }
  });

  test('test_keeps_success_without_refetch_when_update_has_no_updated_config', async () => {
    putResponse = () => {
      // The router is reconnecting, so a re-read would fail.
      fetch.mockImplementation(async () => jsonResponse(500, { detail: 'reconnecting' }));
      return jsonResponse(200, { success: true, changed_bands: ['band2_4'], updated_config: null });
    };
    const { container } = await renderLoaded();
    const callsBeforeSave = fetch.mock.calls.length;

    setSsid('SavedName');
    clickSave();
    confirmDialog();

    await waitFor(() =>
      expect(container.querySelector('.ssid-value')).toHaveTextContent('SavedName')
    );
    expect(screen.getByText(/WiFi settings updated on 2\.4 GHz/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(fetch.mock.calls.length).toBe(callsBeforeSave + 1);
  });

  test('test_refresh_reloads_config', async () => {
    const { container } = await renderLoaded();

    getConfig = { ...mockWiFiConfig, ssid: 'RenamedInDecoApp' };
    fireEvent.click(screen.getByRole('button', { name: /Refresh/i }));

    await waitFor(() =>
      expect(container.querySelector('.ssid-value')).toHaveTextContent('RenamedInDecoApp')
    );
    expect(screen.getByLabelText('Network Name (SSID)')).toHaveValue('RenamedInDecoApp');
    expect(putCalls()).toHaveLength(0);
  });

  test('test_error_message_displays_on_load_failure', async () => {
    fetch.mockResolvedValue({ ok: false, statusText: 'Internal Server Error' });

    render(<DecoWiFiConfigEditor />);

    expect(
      await screen.findByText(/Failed to load current WiFi configuration: .*Internal Server Error/)
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Refresh/i })).toBeInTheDocument();
  });
});
