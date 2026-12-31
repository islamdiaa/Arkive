import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { api } from '$lib/api/client';
import Directories from './+page.svelte';

const existing = { id: 'a', path: '/data/app-a', label: 'App A', enabled: false, exclude_patterns: ['cache/'] };

describe('Watched directory exclusions', () => {
	beforeEach(() => {
		vi.spyOn(api, 'listDirectories').mockResolvedValue({ directories: [existing] });
	});
	afterEach(() => { vi.restoreAllMocks(); });

	it('adds a directory with one normalized pattern per line', async () => {
		const add = vi.spyOn(api, 'addDirectory').mockResolvedValue({ id: 'b' });
		render(Directories);
		await screen.findByText('App A');
		await fireEvent.input(screen.getByLabelText('Path'), { target: { value: '/data/app-b' } });
		await fireEvent.input(screen.getByLabelText('Exclude patterns (optional, one per line)'), {
			target: { value: ' *.log \n\n./data/\n*.log' }
		});
		await fireEvent.click(screen.getByRole('button', { name: /^Add$/ }));
		await waitFor(() => expect(add).toHaveBeenCalledWith({
			path: '/data/app-b', label: 'app-b', enabled: true, exclude_patterns: ['*.log', './data/']
		}));
	});

	it('edits filters without changing the existing path, label or enabled state', async () => {
		const update = vi.spyOn(api, 'updateDirectory').mockResolvedValue({ status: 'updated' });
		render(Directories);
		await screen.findByText('Excludes: cache/');
		await fireEvent.click(screen.getByRole('button', { name: 'Edit exclusions for App A' }));
		const input = screen.getByLabelText('Exclude patterns for App A (one per line)');
		expect(input).toHaveValue('cache/');
		await fireEvent.input(input, { target: { value: './data/\n*.log' } });
		await fireEvent.click(screen.getByRole('button', { name: 'Save exclusions' }));
		await waitFor(() => expect(update).toHaveBeenCalledWith('a', {
			path: existing.path, label: existing.label, enabled: false, exclude_patterns: ['./data/', '*.log']
		}));
		await screen.findByText('Excludes: ./data/, *.log');
	});

	it('keeps unsaved patterns visible after the API rejects them', async () => {
		vi.spyOn(api, 'updateDirectory').mockRejectedValue(new Error('Invalid exclusion'));
		render(Directories);
		await screen.findByText('App A');
		await fireEvent.click(screen.getByRole('button', { name: 'Edit exclusions for App A' }));
		const input = screen.getByLabelText('Exclude patterns for App A (one per line)');
		await fireEvent.input(input, { target: { value: '../outside' } });
		await fireEvent.click(screen.getByRole('button', { name: 'Save exclusions' }));
		await waitFor(() => expect(screen.getByRole('button', { name: 'Save exclusions' })).not.toBeDisabled());
		expect(input).toHaveValue('../outside');
		expect(screen.getByText('Excludes: cache/')).toBeInTheDocument();
	});
});
