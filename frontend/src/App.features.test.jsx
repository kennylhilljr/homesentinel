// Which pages exist: Alexa and Controls are gone, HiBoost follows the server setting.
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import App from './App';

class MockEventSource {
  addEventListener() {}
  removeEventListener() {}
  close() {}
}

const jsonResponse = (body) => ({ ok: true, status: 200, json: async () => body });

const mockApi = (config = () => ({ hiboost_enabled: true })) => {
  global.fetch = vi.fn(async (url) => {
    const path = String(url).replace(/^.*?\/api(?=\/)/, '');
    if (path === '/config/polling') return jsonResponse({ interval: 60, ...(await config()) });
    if (path === '/devices') {
      return jsonResponse({
        devices: [{ device_id: 'd1', friendly_name: 'Desk Lamp', alexa_name: 'Zebra', mac_address: '00:11:22:33:44:55', status: 'online' }],
      });
    }
    return jsonResponse({});
  });
};

const requested = () => fetch.mock.calls.map(([url]) => String(url));
const nav = () => screen.getByRole('navigation', { name: 'Primary navigation' });
const navButton = (name) => within(nav()).queryByRole('button', { name });
const onDashboard = () => screen.getByText('Welcome to HomeSentinel');

describe('pages', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.stubGlobal('EventSource', MockEventSource);
    vi.stubGlobal('IntersectionObserver', class { observe() {} disconnect() {} });
    mockApi();
  });

  afterEach(() => {
    window.history.pushState({}, '', '/');
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test('has no Alexa or Controls navigation', async () => {
    render(<App />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(navButton('Alexa')).toBeNull();
    expect(navButton('Controls')).toBeNull();
    expect(within(nav()).queryByText('Smart Home')).toBeNull();
  });

  test.each(['/alexa', '/smart-home'])('an old %s bookmark shows the dashboard', async (path) => {
    window.history.pushState({}, '', path);
    render(<App />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(onDashboard()).toBeInTheDocument();
    expect(requested().filter((url) => url.includes('/alexa'))).toEqual([]);
  });

  test('a stored friendly name shows, and a former Alexa name no longer matches search', async () => {
    render(<App />);
    const table = await screen.findByRole('table');
    expect(await within(table).findByText('Desk Lamp')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('Search devices...'), { target: { value: 'zebra' } });
    await waitFor(() => expect(screen.queryByText('Desk Lamp')).toBeNull());
  });

  test('HiBoost on: the page opens and settings include it', async () => {
    render(<App />);
    fireEvent.click(navButton('HiBoost'));
    await waitFor(() => expect(requested()).toContain('/api/hiboost/status'));
    fireEvent.click(navButton('Settings'));
    expect(await screen.findByRole('heading', { name: 'HiBoost Signal Booster' })).toBeInTheDocument();
    expect(requested()).toContain('/api/settings/hiboost/status');
    expect(requested().filter((url) => url.includes('/alexa'))).toEqual([]);
  });

  test('HiBoost off: no navigation, settings section or request', async () => {
    mockApi(() => ({ hiboost_enabled: false }));
    render(<App />);
    await waitFor(() => expect(navButton('HiBoost')).toBeNull());
    fireEvent.click(navButton('Settings'));
    expect(await screen.findByRole('heading', { name: 'Settings' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'HiBoost Signal Booster' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'HiBoost' })).toBeNull();
    expect(requested().filter((url) => url.includes('hiboost'))).toEqual([]);
  });

  test('HiBoost off: a HiBoost page opened before the setting arrived falls back to the dashboard', async () => {
    let answer;
    const config = new Promise((resolve) => { answer = resolve; });
    mockApi(() => config);
    render(<App />);
    fireEvent.click(navButton('HiBoost'));
    answer({ hiboost_enabled: false });
    await waitFor(() => expect(navButton('HiBoost')).toBeNull());
    expect(await screen.findByText("Welcome to HomeSentinel")).toBeInTheDocument();
  });
});
