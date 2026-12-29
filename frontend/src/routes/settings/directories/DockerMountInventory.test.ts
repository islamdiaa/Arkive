import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import { api } from '$lib/api/client';
import Directories from './+page.svelte';

const existing = { id: 'a', path: '/data/app-a', label: 'App A', enabled: false, exclude_patterns: [] };

describe('Read-only Docker mount inventory', () => {
	beforeEach(() => {
		vi.spyOn(api, 'listDirectories').mockResolvedValue({ directories: [existing] });
	});
	afterEach(() => { vi.restoreAllMocks(); });

	it('shows inaccessible mounts without changing watched directories', async () => {
		const add = vi.spyOn(api, 'addDirectory');
		const update = vi.spyOn(api, 'updateDirectory');
		const remove = vi.spyOn(api, 'deleteDirectory');
		vi.spyOn(api, 'scanDockerMounts').mockResolvedValue({
			container_count: 1, mapping_verified: false, mounts: [{
				type: 'bind', source: '/host/app', volume_name: null, arkive_path: null,
				status: 'unavailable', reason: 'No verified mount mapping into Arkive', path_kind: null,
				consumers: [{ container: 'stopped-app', status: 'exited', destination: '/data', read_only: false, is_arkive: false }]
			}]
		});
		render(Directories);
		await screen.findByText('App A');
		await fireEvent.click(screen.getByRole('button', { name: 'Scan Docker mounts' }));
		await screen.findByText('No verified mount mapping into Arkive');
		expect(screen.getByText('stopped-app (exited) → /data (rw)')).toBeInTheDocument();
		expect(screen.getByText('App A')).toBeInTheDocument();
		expect(add).not.toHaveBeenCalled();
		expect(update).not.toHaveBeenCalled();
		expect(remove).not.toHaveBeenCalled();
	});

	it('reports a scan failure and permits retry', async () => {
		vi.spyOn(api, 'scanDockerMounts').mockRejectedValueOnce(new Error('Inventory unavailable'))
			.mockResolvedValueOnce({ container_count: 0, mapping_verified: false, mounts: [] });
		render(Directories);
		await screen.findByText('App A');
		await fireEvent.click(screen.getByRole('button', { name: 'Scan Docker mounts' }));
		expect(await screen.findByRole('alert')).toHaveTextContent('Inventory unavailable');
		await fireEvent.click(screen.getByRole('button', { name: 'Scan Docker mounts' }));
		expect(await screen.findByText('0 containers · 0 distinct mounts')).toBeInTheDocument();
		expect(screen.queryByText('Inventory unavailable')).not.toBeInTheDocument();
	});
});
