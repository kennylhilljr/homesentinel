// Speed insights reach the dashboard, and alerts are shown while the tab is hidden.
import { act, renderHook, waitFor } from '@testing-library/react';
import useDevicePolling from './useDevicePolling';

vi.mock('../utils/eventStream', () => ({ openEventStream: () => () => {} }));

const ALERTS = [
  { alert_id: 'a1', alert_type: 'new_device', device_name: 'Desk Lamp' },
  { alert_id: 'a2', alert_type: 'device_offline', device_name: 'Printer' },
];
const INSIGHTS = {
  insights: [
    { insight_id: 'i1', insight_type: 'anomaly' },
    { insight_id: 'i2', insight_type: 'trend' },
  ],
  total: 2,
};

const requestsTo = (path) => fetch.mock.calls.filter(([url]) => String(url).endsWith(path));

const mockApi = (unseen) => {
  global.fetch = vi.fn(async (url) => {
    let body = {};
    if (String(url).endsWith('/speedtest/insights')) body = INSIGHTS;
    if (String(url).endsWith('/events/alerts/unseen')) body = unseen;
    return { ok: true, status: 200, json: async () => body };
  });
};

const mockNotifications = (show) => {
  const Notification = vi.fn(function (title, options) { show(options.body); });
  Notification.permission = 'granted';
  Notification.requestPermission = vi.fn();
  vi.stubGlobal('Notification', Notification);
  return Notification;
};

const hideTab = (hidden) => {
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(hidden);
  document.dispatchEvent(new Event('visibilitychange'));
};

describe('useDevicePolling', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test('reads anomalies from the insights reply', async () => {
    mockApi([]);
    const { result } = renderHook(() => useDevicePolling());
    await waitFor(() => expect(result.current.anomalyInsights).toEqual([INSIGHTS.insights[0]]));
  });

  test('keeps checking for alerts while the tab is hidden', async () => {
    vi.useFakeTimers();
    mockApi([]);
    mockNotifications(() => {});
    renderHook(() => useDevicePolling());
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    act(() => hideTab(true));
    fetch.mockClear();

    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    expect(requestsTo('/events/alerts/unseen')).toHaveLength(2);
    expect(requestsTo('/devices')).toHaveLength(0);

    act(() => hideTab(false));
    fetch.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    expect(requestsTo('/events/alerts/unseen')).toHaveLength(2);
  });

  test('marks only the alerts it could show as seen', async () => {
    mockApi(ALERTS);
    mockNotifications((body) => {
      if (body.includes('Printer')) throw new TypeError('not supported');
    });
    renderHook(() => useDevicePolling());
    await waitFor(() => expect(requestsTo('/events/alerts/mark-seen')).toHaveLength(1));
    const [, options] = requestsTo('/events/alerts/mark-seen')[0];
    expect(JSON.parse(options.body)).toEqual({ alert_ids: ['a1'] });
  });
});
