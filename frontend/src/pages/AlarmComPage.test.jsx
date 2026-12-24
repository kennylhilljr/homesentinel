// The Alarm.com page reports state. It cannot arm, disarm, lock or unlock.
import { fireEvent, render, screen } from '@testing-library/react';
import AlarmComPage from './AlarmComPage';

const jsonResponse = (body) => ({ ok: true, status: 200, json: async () => body });

test('shows partition and lock state without any command buttons', async () => {
  global.fetch = vi.fn(async (url) => (String(url).endsWith('/status')
    ? jsonResponse({ configured: true, logged_in: true })
    : jsonResponse({
      devices: {
        partitions: [{ id: 'p1', device_type: 'Partition', name: 'House', state: 'DISARMED' }],
        locks: [{ id: 'l1', device_type: 'Lock', name: 'Door', state: 'LOCKED' }],
      },
    })));

  render(<AlarmComPage />);

  expect(await screen.findByText('DISARMED')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /^(arm away|arm stay|disarm)$/i })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /^Locks/ }));
  expect(screen.getByText('LOCKED')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /^(lock|unlock)$/i })).toBeNull();
});
