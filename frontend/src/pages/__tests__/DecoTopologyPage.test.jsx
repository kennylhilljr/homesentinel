import React from 'react';
import { render, screen, waitFor, within, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import DecoTopologyPage from '../DecoTopologyPage';

vi.mock('../../utils/apiConfig', () => ({
  buildUrl: vi.fn((endpoint) => `/api${endpoint}`),
}));

vi.mock('../../components/DecoTopologyView', () => ({
  default: function MockDecoTopologyView() {
    return <div data-testid="topology-view" />;
  },
}));

const UNSUPPORTED_MESSAGE = "WiFi changes aren't supported yet; change them in the Deco app";

describe('DecoTopologyPage WiFi configuration', () => {
  let wifiConfig;

  beforeEach(() => {
    wifiConfig = { ssid: 'TestNetwork', band_steering_enabled: true };
    global.fetch = vi.fn(async () => ({ ok: true, json: async () => wifiConfig }));
  });

  afterEach(() => {
    vi.resetAllMocks();
  });

  const renderEditor = async () => {
    const { container } = render(<DecoTopologyPage />);
    expect(screen.getByTestId('topology-view')).toBeInTheDocument();
    await waitFor(() => expect(container.querySelector('.wifi-config-editor .editor-container')).not.toBeNull());
    return container.querySelector('.wifi-config-editor');
  };

  const expectNoWrites = () => {
    for (const [, opts] of fetch.mock.calls) {
      expect((opts && opts.method) || 'GET').toBe('GET');
    }
  };

  it('shows the current settings read-only on the topology page', async () => {
    const editor = await renderEditor();
    expect(editor.querySelector('.ssid-value')).toHaveTextContent('TestNetwork');
    expect(editor.querySelector('.band-steering-value')).toHaveTextContent('Enabled');
    expect(editor.querySelectorAll('input, form, select, textarea')).toHaveLength(0);
  });

  it('explains that WiFi changes are not supported and has no save action', async () => {
    const editor = await renderEditor();
    expect(editor.querySelector('.editor-notice')).toHaveTextContent(UNSUPPORTED_MESSAGE);
    expect(within(editor).queryByRole('button', { name: /update|save|apply/i })).toBeNull();
    expect(document.querySelector('.dialog-overlay')).toBeNull();
  });

  it('refresh reloads settings without writing', async () => {
    const editor = await renderEditor();
    wifiConfig = { ...wifiConfig, ssid: 'RenamedInDecoApp' };
    fireEvent.click(within(editor).getByRole('button', { name: /refresh/i }));
    await waitFor(() =>
      expect(document.querySelector('.wifi-config-editor .ssid-value')).toHaveTextContent('RenamedInDecoApp'),
    );
    expectNoWrites();
  });
});
