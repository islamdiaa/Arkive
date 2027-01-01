import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

const listDrills = vi.fn();
const getDrill = vi.fn();
const runDrill = vi.fn();
const addToast = vi.fn();

vi.mock('$lib/api/drills', () => ({
	listDrills: (...args: unknown[]) => listDrills(...args),
	getDrill: (...args: unknown[]) => getDrill(...args),
	runDrill: (...args: unknown[]) => runDrill(...args),
}));

vi.mock('$lib/stores/app', async (importOriginal) => {
	const actual = await importOriginal<typeof import('$lib/stores/app')>();
	return { ...actual, addToast: (...args: unknown[]) => addToast(...args) };
});

import RestoreDrillsPanel from './RestoreDrillsPanel.svelte';
import { connected } from '$lib/stores/sse';
import { ApiError } from '$lib/api/client';

const failedDrill = {
	id: 'd2',
	trigger: 'scheduled',
	status: 'failed',
	target_id: 't1',
	target_name: 'B2 Primary',
	snapshot_id: 'def67890aa',
	started_at: new Date(Date.now() - 3600000).toISOString(),
	completed_at: new Date(Date.now() - 3500000).toISOString(),
	duration_seconds: 212,
	databases_tested: 2,
	databases_passed: 1,
	databases_failed: 1,
	error_message: '1 of 2 databases failed to restore',
};

describe('RestoreDrillsPanel', () => {
	beforeEach(() => {
		listDrills.mockReset();
		getDrill.mockReset();
		runDrill.mockReset();
		addToast.mockReset();
	});

	it('shows an empty state when no drills have run', async () => {
		listDrills.mockResolvedValue({ items: [], total: 0 });
		render(RestoreDrillsPanel);
		expect(await screen.findByText('No restore drills yet.')).toBeInTheDocument();
	});

	it('lists drills and expands per-database results', async () => {
		listDrills.mockResolvedValue({ items: [failedDrill], total: 1 });
		getDrill.mockResolvedValue({
			...failedDrill,
			results: [
				{ container_name: 'immich-postgres', db_type: 'postgres', db_name: 'immich', dump_file: 'a.sql', dump_size_bytes: 1048576, status: 'passed', detail: 'Restored 42 tables', duration_seconds: 12.4 },
				{ container_name: 'paperless-db', db_type: 'postgres', db_name: 'paperless', dump_file: 'b.sql', dump_size_bytes: 2048, status: 'failed', detail: 'psql: ERROR: syntax error', duration_seconds: 0.4 },
			],
		});
		render(RestoreDrillsPanel);

		expect(await screen.findByText('2 tested · 1 passed · 1 failed')).toBeInTheDocument();
		const row = screen.getByText('2 tested · 1 passed · 1 failed').closest('button')!;
		expect(row).toHaveAttribute('aria-expanded', 'false');

		await fireEvent.click(row);
		expect(row).toHaveAttribute('aria-expanded', 'true');
		expect(getDrill).toHaveBeenCalledWith('d2');
		expect(await screen.findByText('psql: ERROR: syntax error')).toBeInTheDocument();
		expect(screen.getByText('1 of 2 databases failed to restore')).toBeInTheDocument();
		expect(screen.getByText('immich')).toBeInTheDocument();
	});

	it('reports "already running" (409) as info and keeps the list', async () => {
		listDrills.mockResolvedValue({ items: [failedDrill], total: 1 });
		runDrill.mockRejectedValue(new ApiError(409, 'A restore drill is already running'));
		render(RestoreDrillsPanel);

		const button = await screen.findByRole('button', { name: 'Run drill now' });
		await fireEvent.click(button);
		await waitFor(() =>
			expect(addToast).toHaveBeenCalledWith({ type: 'info', message: 'A restore drill is already running.' }),
		);
	});

	it('explains 503 when drills cannot run', async () => {
		listDrills.mockResolvedValue({ items: [], total: 0 });
		runDrill.mockRejectedValue(new ApiError(503, 'Docker is not available'));
		render(RestoreDrillsPanel);

		await fireEvent.click(await screen.findByRole('button', { name: 'Run drill now' }));
		await waitFor(() =>
			expect(addToast).toHaveBeenCalledWith({
				type: 'error',
				message: 'Restore drills are unavailable right now: Docker is not available',
			}),
		);
	});

	it('disables the run button while a drill is running', async () => {
		listDrills.mockResolvedValue({ items: [{ ...failedDrill, id: 'd3', status: 'running', completed_at: null }], total: 1 });
		render(RestoreDrillsPanel);
		const button = await screen.findByRole('button', { name: 'Drill running...' });
		expect(button).toBeDisabled();
	});
});

const batch = {
	...failedDrill, provider: 'external_restic', source_tag: 'general', source_host: 'server1', export_path: '/data/ready',
	started_at: '2026-08-21T14:00:00Z', target_name: null, error_message: null,
};
const primary = {
	location_key: 'first', repository_verified: true, repository_id: '123456', target_name: 'Primary', status: 'failed', error_message: 'Import failed',
	snapshot_id: 'snap1', export_run: 'run1', snapshot_at: '2026-08-21T12:00:00Z', export_at: '2026-08-21T11:00:00Z',
	databases_tested: 1, databases_passed: 0, databases_failed: 1,
	results: [{ db_name: 'example', status: 'failed', detail: 'Table missing' }],
};
const secondary = {
	location_key: 'second', target_name: 'Mirror', status: 'passed', snapshot_id: 'snap2', export_run: 'run2',
	databases_tested: 1, databases_passed: 1, databases_failed: 0,
	results: [{ db_name: 'example', status: 'passed', detail: 'Restored 42 tables' }],
};

it('keeps both locations visible through a missed completion event and refreshes expanded results', async () => {
	vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
	try {
		const running = { ...batch, status: 'running', locations: [primary, { ...secondary, status: 'running', results: [] }] };
		const done = { ...batch, locations: [primary, secondary] };
		listDrills.mockResolvedValueOnce({ items: [running], total: 1 }).mockResolvedValue({ items: [done], total: 1 });
		getDrill.mockReset();
		addToast.mockReset();
		const onChange = vi.fn();
		render(RestoreDrillsPanel, { onChange });
		await fireEvent.click((await screen.findByText(/External Restic/)).closest('button')!);
		expect(await screen.findByText('Table missing')).toBeInTheDocument();
		expect(screen.getByText(/general.*server1/)).toBeInTheDocument();
		expect(screen.getByText(/Repository verified/)).toBeInTheDocument();
		expect(getDrill).not.toHaveBeenCalled();
		expect(screen.getByRole('button', { name: 'Drill running...' })).toBeDisabled();
		expect(addToast).not.toHaveBeenCalled();
		await vi.advanceTimersByTimeAsync(15000);
		expect(await screen.findByText('Restored 42 tables')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Run drill now' })).toBeEnabled();
		expect(onChange).toHaveBeenCalled();
		expect(screen.getByText('Import failed')).toBeInTheDocument();
		expect(screen.getByText('1 tested · 0 passed · 1 failed')).toBeInTheDocument();
		expect(screen.getByText('1 tested · 1 passed · 0 failed')).toBeInTheDocument();
		expect(screen.getByText('run1')).toBeInTheDocument();
		expect(screen.getByText('run2')).toBeInTheDocument();
		expect(screen.getByText(/2h old/)).toBeInTheDocument();
		expect(screen.getByText(/3h old/)).toBeInTheDocument();
		expect(screen.getByText(/different export runs/i)).toBeInTheDocument();
		expect(screen.getAllByText('example')).toHaveLength(2);
	} finally {
		vi.useRealTimers();
	}
});

it('shows limited verification and unattempted locations without inferring lag', async () => {
	const drill = { ...batch, status: 'limited', locations: [
		{ ...primary, status: 'limited', databases_failed: 0, results: [], error_message: 'Limited verification' },
		{ location_key: 'second', target_name: 'Mirror', status: 'unattempted', error_message: 'Stopped after cleanup failed' },
	] };
	listDrills.mockResolvedValue({ items: [drill], total: 1 });
	getDrill.mockResolvedValue({ ...drill, results: [] });
	render(RestoreDrillsPanel);
	await fireEvent.click((await screen.findByText(/External Restic/)).closest('button')!);
	expect(await screen.findByText(/1 limited/)).toBeInTheDocument();
	expect(screen.getByText('Stopped after cleanup failed')).toBeInTheDocument();
	expect(screen.getByText('unattempted')).toBeInTheDocument();
	expect(screen.queryByText(/different export runs/i)).not.toBeInTheDocument();
});

it('resumes a scheduled batch on reconnect without waiting for another event', async () => {
	listDrills.mockResolvedValueOnce({ items: [], total: 0 }).mockResolvedValue({
		items: [{ ...batch, status: 'running', locations: [primary, { ...secondary, status: 'running', results: [] }] }],
		total: 1,
	});
	render(RestoreDrillsPanel);
	await screen.findByText('No restore drills yet.');
	connected.set(true);
	try {
		expect(await screen.findByRole('button', { name: 'Drill running...' })).toBeDisabled();
		await fireEvent.click(screen.getByText(/External Restic/).closest('button')!);
		expect(screen.getByText('Import failed')).toBeInTheDocument();
	} finally {
		connected.set(false);
	}
});

it('shows each location in the history row and warns on a manifest mismatch for the same run', async () => {
	const drill = { ...batch, status: 'limited', error_message: 'The same export run has different manifests.',
		locations: [{ ...secondary, location_key: 'first', target_name: 'Primary' }, secondary] };
	listDrills.mockResolvedValue({ items: [drill], total: 1 });
	render(RestoreDrillsPanel);
	const row = (await screen.findByText(/External Restic/)).closest('button')!;
	expect(row).toHaveTextContent('Primary');
	expect(row).toHaveTextContent('Mirror');
	await fireEvent.click(row);
	expect(screen.getByText(/different manifests/)).toBeInTheDocument();
	expect(screen.queryByText(/different export runs/i)).not.toBeInTheDocument();
});
