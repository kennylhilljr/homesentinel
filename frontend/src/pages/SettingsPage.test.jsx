// The Deco form shows what the backend uses.
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import SettingsPage from './SettingsPage';

const reply = (body, ok = true) => ({ ok, status: ok ? 200 : 400, json: async () => body });

const mockApi = (decoSave = reply({ success: true }), mode = 'local') => {
  global.fetch = vi.fn(async (url) => {
    if (String(url).endsWith('/settings/deco/status')) {
      return reply({ mode, local_endpoint: 'http://192.168.50.1', username: 'admin' });
    }
    if (String(url).endsWith('/settings/deco/credentials')) return decoSave;
    return reply({});
  });
};

const saveButton = () => screen.getAllByRole('button', { name: /save/i })[0];

describe('SettingsPage Deco section', () => {
  beforeEach(() => {
    vi.stubGlobal('IntersectionObserver', class { observe() {} disconnect() {} });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test.each(['local', 'cloud'])('%s mode loads the saved local address, so saving again keeps it', async (mode) => {
    mockApi(undefined, mode);
    const { container } = render(<SettingsPage />);
    await screen.findByDisplayValue('http://192.168.50.1');

    fireEvent.change(container.querySelector('input[type="password"]'), { target: { value: 'x' } });
    fireEvent.click(saveButton());
    await waitFor(() => {
      const save = fetch.mock.calls.find(([url]) => String(url).endsWith('/settings/deco/credentials'));
      expect(save).toBeDefined();
      expect(JSON.parse(save[1].body).local_endpoint).toBe('http://192.168.50.1');
    });
  });

  test('says why the backend refused an address', async () => {
    mockApi(reply({ detail: 'The local endpoint must be on your network.' }, false));
    const { container } = render(<SettingsPage />);
    await screen.findByDisplayValue('http://192.168.50.1');
    fireEvent.change(container.querySelector('input[type="password"]'), { target: { value: 'x' } });
    fireEvent.click(saveButton());
    expect(await screen.findByText(/must be on your network/)).toBeInTheDocument();
  });
});
