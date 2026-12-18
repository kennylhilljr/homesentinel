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

describe('DecoTopologyPage WiFi configuration', () => {
  let wifiConfig;
  let putResponse;

  const jsonResponse = (status, body) => ({
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? 'OK' : 'Error',
    json: async () => body,
  });

  beforeEach(() => {
    wifiConfig = { ssid: 'TestNetwork', band_steering_enabled: true };
    putResponse = null;
    global.fetch = vi.fn(async (url, opts) => {
      if (opts && opts.method === 'PUT') {
        const body = JSON.parse(opts.body);
        if (putResponse) return putResponse(body);
        return jsonResponse(200, {
          success: true,
          changed_bands: ['band2_4', 'band5_1'],
          updated_config: { ...wifiConfig, ...(body.ssid ? { ssid: body.ssid } : {}) },
        });
      }
      return jsonResponse(200, wifiConfig);
    });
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

  const putBodies = () =>
    fetch.mock.calls
      .filter(([, opts]) => opts && opts.method === 'PUT')
      .map(([, opts]) => JSON.parse(opts.body));

  it('shows the current settings and an editable form on the topology page', async () => {
    const editor = await renderEditor();
    expect(editor.querySelector('.ssid-value')).toHaveTextContent('TestNetwork');
    expect(editor.querySelector('.band-steering-value')).toHaveTextContent('Enabled');
    expect(within(editor).getByLabelText('Network Name (SSID)')).toHaveValue('TestNetwork');
    expect(within(editor).getByRole('button', { name: 'Save' })).toBeInTheDocument();
    expect(editor.querySelector('.editor-notice')).toBeNull();
    expect(editor.querySelector('input[type="checkbox"]')).toBeNull();
  });

  it('save without changes shows an error and sends nothing', async () => {
    const editor = await renderEditor();
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }));
    expect(await within(editor).findByText('No changes to apply')).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(putBodies()).toHaveLength(0);
  });

  it('renames the network after confirmation', async () => {
    const editor = await renderEditor();
    fireEvent.change(within(editor).getByLabelText('Network Name (SSID)'), {
      target: { value: 'New' },
    });
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }));

    const dialog = screen.getByRole('alertdialog');
    expect(dialog).toHaveTextContent(/every main WiFi band/i);
    expect(dialog).toHaveTextContent(/disconnect/i);
    fireEvent.click(within(dialog).getByRole('button', { name: /apply changes/i }));

    await waitFor(() =>
      expect(document.querySelector('.wifi-config-editor .ssid-value')).toHaveTextContent('New'),
    );
    expect(putBodies()).toEqual([{ ssid: 'New' }]);
  });

  it('cancel in the confirmation dialog sends nothing', async () => {
    const editor = await renderEditor();
    fireEvent.change(within(editor).getByLabelText(/^New Password/), {
      target: { value: 'abcdefgh' },
    });
    fireEvent.change(within(editor).getByLabelText('Confirm New Password'), {
      target: { value: 'abcdefgh' },
    });
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }));
    fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Cancel' }));

    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(putBodies()).toHaveLength(0);
  });

  it('changes only the password and never sends band steering', async () => {
    const editor = await renderEditor();
    fireEvent.change(within(editor).getByLabelText(/^New Password/), {
      target: { value: 'abcdefgh' },
    });
    fireEvent.change(within(editor).getByLabelText('Confirm New Password'), {
      target: { value: 'abcdefgh' },
    });
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }));
    fireEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: /apply changes/i }),
    );

    expect(await within(editor).findByText(/WiFi settings updated/)).toBeInTheDocument();
    expect(putBodies()).toEqual([{ password: 'abcdefgh' }]);
    expect(putBodies()[0]).not.toHaveProperty('band_steering');
    expect(within(editor).getByLabelText(/^New Password/)).toHaveValue('');
  });

  it('shows the server detail when the update fails', async () => {
    putResponse = () => jsonResponse(501, { detail: 'Not supported by this router' });
    const editor = await renderEditor();
    fireEvent.change(within(editor).getByLabelText('Network Name (SSID)'), {
      target: { value: 'New' },
    });
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }));
    fireEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: /apply changes/i }),
    );

    expect(await within(editor).findByText(/Not supported by this router/)).toBeInTheDocument();
    expect(editor.querySelector('.ssid-value')).toHaveTextContent('TestNetwork');
  });

  it('refresh reloads settings without writing', async () => {
    const editor = await renderEditor();
    wifiConfig = { ...wifiConfig, ssid: 'RenamedInDecoApp' };
    fireEvent.click(within(editor).getByRole('button', { name: /refresh/i }));
    await waitFor(() =>
      expect(document.querySelector('.wifi-config-editor .ssid-value')).toHaveTextContent('RenamedInDecoApp'),
    );
    expect(putBodies()).toHaveLength(0);
  });
});
