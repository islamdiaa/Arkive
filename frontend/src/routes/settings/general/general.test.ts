import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { api } from '$lib/api/client';
import General from './+page.svelte';

afterEach(() => vi.restoreAllMocks());

it('defaults to managed targets and tests unsaved external settings by profile key', async () => {
  vi.spyOn(api, 'getSettings').mockResolvedValue({});
  const get = vi.spyOn(api, 'get').mockResolvedValue({
    profiles: [{ key: 'first', label: 'Primary' }, { key: 'second', label: 'Mirror' }],
  });
  const post = vi.spyOn(api, 'post').mockResolvedValue({
    locations: [
      { location_key: 'first', target_name: 'Primary', status: 'failed', error_message: 'Snapshot too old' },
      { location_key: 'second', target_name: 'Mirror', status: 'passed', snapshot_id: 'snap2', export_run: 'run2' },
    ],
  });
  const put = vi.spyOn(api, 'put').mockResolvedValue({});
  render(General);
  const provider = await screen.findByLabelText('Recovery provider');
  expect(provider).toHaveValue('restic');
  expect(get).not.toHaveBeenCalledWith('/drills/external-restic-profiles');
  await fireEvent.change(provider, { target: { value: 'external_restic' } });
  await screen.findAllByRole('option', { name: /Primary/ });
  expect(get).toHaveBeenCalledWith('/drills/external-restic-profiles');
  await fireEvent.change(screen.getByLabelText('Primary location'), { target: { value: 'first' } });
  await fireEvent.change(screen.getByLabelText(/Secondary location/), { target: { value: 'second' } });
  await fireEvent.input(screen.getByLabelText('Job tag'), { target: { value: 'general' } });
  await fireEvent.input(screen.getByLabelText('Export directory'), { target: { value: '/data/ready' } });
  await fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
  expect(post).toHaveBeenCalledWith('/drills/test-external-restic', {
    external_restic_primary: 'first', external_restic_secondary: 'second',
    external_restic_tag: 'general', external_restic_host: '', external_restic_export_path: '/data/ready',
    external_restic_snapshot_max_hours: 24, external_restic_export_max_hours: 24,
  });
  expect(put).not.toHaveBeenCalled();
  expect(await screen.findByText('Snapshot too old')).toBeInTheDocument();
  expect(screen.getByText('run2')).toBeInTheDocument();
  await fireEvent.input(screen.getByLabelText('Job tag'), { target: { value: 'other' } });
  expect(screen.queryByText('run2')).not.toBeInTheDocument();
  await fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }));
  await waitFor(() => expect(put).toHaveBeenCalledWith('/settings', { settings: expect.objectContaining({
    restore_drill_provider: 'external_restic', external_restic_primary: 'first',
    external_restic_secondary: 'second', external_restic_tag: 'other', external_restic_export_max_hours: '24',
  }) }));
});

it('does not re-pin unchanged profiles on an unrelated save', async () => {
  vi.spyOn(api, 'getSettings').mockResolvedValue({
    restore_drill_provider: 'external_restic', external_restic_primary: 'first',
    external_restic_secondary: 'second', external_restic_tag: 'general', external_restic_export_path: '/ready',
  });
  vi.spyOn(api, 'get').mockResolvedValue({
    profiles: [{ key: 'first', label: 'Primary' }, { key: 'second', label: 'Mirror' }],
  });
  const put = vi.spyOn(api, 'put').mockResolvedValue({});
  render(General);
  expect(await screen.findByLabelText('Primary location')).toHaveValue('first');
  expect(screen.getByLabelText(/Secondary location/)).toHaveValue('second');
  await fireEvent.input(screen.getByLabelText('Server Name'), { target: { value: 'edited' } });
  await fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }));
  await waitFor(() => expect(put).toHaveBeenCalled());
  const { settings } = put.mock.calls[0][1] as { settings: Record<string, string> };
  expect(settings.server_name).toBe('edited');
  expect(settings).not.toHaveProperty('external_restic_primary');
  expect(settings).not.toHaveProperty('external_restic_secondary');
});
