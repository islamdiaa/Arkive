<script lang="ts">
	import Header from '$lib/components/layout/Header.svelte';
	import { api } from '$lib/api/client';
	import type { DockerMountInventory } from '$lib/types';
	import { addToast } from '$lib/stores/app';
	import { onMount } from 'svelte';
	import { FolderOpen, Search, Plus, Check, ShieldCheck, ShieldAlert, Shield } from 'lucide-svelte';
	import FormInput from '$lib/components/ui/FormInput.svelte';
	import StatusBadge from '$lib/components/shared/StatusBadge.svelte';

	let inventory: DockerMountInventory | null = null;
	let mountScanning = false;
	let mountError = '';

	async function scanDockerMounts() {
		if (mountScanning) return;
		mountScanning = true;
		inventory = null;
		mountError = '';
		try {
			inventory = await api.scanDockerMounts();
		} catch (e: any) {
			mountError = e.message || 'Docker mount discovery failed';
		} finally {
			mountScanning = false;
		}
	}

	let directories: any[] = [];
	let suggestions: any[] = [];
	let loading = true;
	let scanning = false;
	let scanned = false;
	let error = '';
	let newPath = '';
	let newLabel = '';
	let newExcludes = '';
	let editingId = '';
	let editExcludes = '';
	let savingExcludes = false;

	function parseExcludes(text: string): string[] {
		return [...new Set(text.split(/\r?\n/).map(line => line.trim()).filter(Boolean))];
	}
	let addingPaths = new Set<string>();
	let addingManual = false;
	let removingId = '';

	function formatBytes(bytes: number): string {
		if (!bytes || bytes <= 0) return '0 B';
		const units = ['B', 'KB', 'MB', 'GB', 'TB'];
		const i = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
		return `${(bytes / Math.pow(1024, i)).toFixed(1)} ${units[i]}`;
	}

	onMount(async () => {
		try {
			const result = await api.listDirectories();
			directories = result.directories || [];
		} catch (e: any) {
			console.error(e);
			error = e.message || 'Failed to load directories';
		}
		loading = false;
	});

	async function scanForSuggestions() {
		if (scanning) return;
		scanning = true;
		try {
			const result = await api.scanDirectories();
			suggestions = (result.suggestions || []).filter((s: any) => !s.already_watched);
			scanned = true;
		} catch (e: any) {
			addToast({ type: 'error', message: e.message || 'Scan failed' });
		}
		scanning = false;
	}

	async function addSuggestion(suggestion: any) {
		if (addingPaths.has(suggestion.path)) return;
		addingPaths.add(suggestion.path);
		addingPaths = addingPaths; // trigger reactivity
		try {
			await api.addDirectory({
				path: suggestion.path,
				label: suggestion.label,
				exclude_patterns: suggestion.recommended_excludes || [],
				enabled: true
			});
			addToast({ type: 'success', message: `Added "${suggestion.label}"` });
			// Remove from suggestions locally instead of re-scanning.
			suggestions = suggestions.filter((s: any) => s.path !== suggestion.path);
			// Refresh the directories list.
			const dirResult = await api.listDirectories();
			directories = dirResult.directories || [];
		} catch (e: any) {
			addToast({ type: 'error', message: e.message || 'Failed to add directory' });
		}
		addingPaths.delete(suggestion.path);
		addingPaths = addingPaths; // trigger reactivity
	}

	async function addDir() {
		if (addingManual) return;
		addingManual = true;
		const addedPath = newPath;
		try {
			await api.addDirectory({
				path: newPath,
				label: newLabel || newPath.split('/').pop() || newPath,
				exclude_patterns: parseExcludes(newExcludes),
				enabled: true
			});
			addToast({ type: 'success', message: 'Directory added' });
			newPath = '';
			newLabel = '';
			newExcludes = '';
			const result = await api.listDirectories();
			directories = result.directories || [];
			// Remove from suggestions if it was there.
			if (scanned) {
				suggestions = suggestions.filter((s: any) => s.path !== addedPath);
			}
		} catch (e: any) {
			addToast({ type: 'error', message: e.message || 'Failed to add directory' });
		}
		addingManual = false;
	}

	function startEdit(dir: any) {
		editingId = dir.id;
		editExcludes = (dir.exclude_patterns || []).join('\n');
	}

	async function saveExcludes(dir: any) {
		if (savingExcludes) return;
		savingExcludes = true;
		try {
			const patterns = parseExcludes(editExcludes);
			await api.updateDirectory(dir.id, {
				path: dir.path,
				label: dir.label ?? dir.path,
				enabled: dir.enabled,
				exclude_patterns: patterns
			});
			directories = directories.map(d => d.id === dir.id ? { ...d, exclude_patterns: patterns } : d);
			editingId = '';
			addToast({ type: 'success', message: 'Exclusions saved' });
		} catch (e: any) {
			addToast({ type: 'error', message: e.message || 'Failed to save exclusions' });
		} finally {
			savingExcludes = false;
		}
	}

	async function removeDir(id: string) {
		if (removingId) return;
		removingId = id;
		try {
			await api.deleteDirectory(id);
			directories = directories.filter(d => d.id !== id);
			if (editingId === id) editingId = '';
			addToast({ type: 'success', message: 'Directory removed' });
		} catch (e: any) {
			addToast({ type: 'error', message: e.message || 'Failed to remove directory' });
		}
		removingId = '';
	}
</script>

<Header title="Watched Directories" />

<main class="p-6 space-y-6">
	{#if error}
		<div class="p-4 bg-danger-bg border border-danger/30 rounded text-danger text-sm" role="alert">{error}</div>
	{/if}

	<!-- Discover Suggestions -->
	<div class="card">
		<div class="flex items-center justify-between mb-4">
			<div>
				<h3 class="font-semibold text-text">Discover Directories</h3>
				<p class="text-xs text-text-secondary mt-1">Scan your server for directories that should be backed up.</p>
			</div>
			<button on:click={scanForSuggestions} disabled={scanning} class="btn-primary flex items-center gap-2 disabled:opacity-50">
				<Search size={14} />
				{scanning ? 'Scanning...' : 'Scan'}
			</button>
		</div>

		{#if scanning}
			<div class="space-y-3">
				{#each Array(3) as _}
					<div class="rounded-lg border border-border bg-bg-elevated/50 animate-skeleton h-16"></div>
				{/each}
			</div>
		{:else if scanned && suggestions.length === 0}
			<div class="rounded-lg border border-success/30 bg-success/10 p-4 text-center">
				<Check size={24} class="text-success mx-auto mb-2" />
				<p class="text-sm text-text">All discovered directories are already watched.</p>
			</div>
		{:else if suggestions.length > 0}
			<div class="space-y-2">
				{#each suggestions as suggestion}
					<div class="rounded-lg border border-border bg-bg-elevated/50 p-3 flex items-center justify-between gap-3">
						<div class="flex items-center gap-3 min-w-0">
							<div class="w-8 h-8 rounded-lg flex items-center justify-center shrink-0
								{suggestion.priority === 'critical' ? 'bg-danger/10 border border-danger/30' :
								 suggestion.priority === 'recommended' ? 'bg-primary/10 border border-primary/30' :
								 'bg-bg-surface border border-border'}">
								{#if suggestion.priority === 'critical'}
									<ShieldAlert size={14} class="text-danger" />
								{:else if suggestion.priority === 'recommended'}
									<ShieldCheck size={14} class="text-primary" />
								{:else}
									<Shield size={14} class="text-text-secondary" />
								{/if}
							</div>
							<div class="min-w-0">
								<div class="flex items-center gap-2">
									<p class="text-sm font-medium text-text">{suggestion.label}</p>
									<!-- Theme -bg tokens: accent text on a /20 tint is under 4.5:1. -->
									<span class="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-medium uppercase tracking-wide
										{suggestion.priority === 'critical' ? 'bg-danger-bg text-danger' :
										 suggestion.priority === 'recommended' ? 'bg-primary-bg text-primary' :
										 'bg-bg-surface text-text-secondary'}">
										{suggestion.priority}
									</span>
								</div>
								<p class="text-xs text-text-secondary font-mono mt-0.5 truncate">{suggestion.path}</p>
								<p class="text-[11px] text-text-muted mt-0.5">
									{suggestion.reason}
									{#if suggestion.size_bytes > 0}
										&middot; {formatBytes(suggestion.size_bytes)}
									{/if}
									{#if suggestion.file_count > 0}
										&middot; {suggestion.file_count.toLocaleString()}{suggestion.file_count >= 5000 ? '+' : ''} files
									{/if}
								</p>
								{#if suggestion.recommended_excludes?.length}
									<p class="text-xs text-text-secondary mt-1">Excludes: {suggestion.recommended_excludes.join(', ')}</p>
								{/if}
							</div>
						</div>
						<button
							on:click={() => addSuggestion(suggestion)}
							disabled={addingPaths.has(suggestion.path)}
							class="btn-primary flex items-center gap-1.5 text-xs px-3 py-1.5 shrink-0 disabled:opacity-50"
						>
							<Plus size={12} />
							{addingPaths.has(suggestion.path) ? 'Adding...' : 'Add'}
						</button>
					</div>
				{/each}
			</div>
		{/if}
	</div>

	<!-- Docker mount inventory: deliberately read-only. -->
	<div class="card space-y-3">
		<div class="flex items-center justify-between gap-3">
			<div>
				<h3 class="font-semibold text-text">Docker Mount Discovery</h3>
				<p class="text-xs text-text-secondary mt-1">Inventory of running and stopped containers. Discovery does not enable backups.</p>
			</div>
			<button on:click={scanDockerMounts} disabled={mountScanning} class="btn-primary shrink-0 disabled:opacity-50">
				{mountScanning ? 'Scanning...' : 'Scan Docker mounts'}
			</button>
		</div>
		{#if mountError}<p class="text-danger text-sm" role="alert">{mountError}</p>{/if}
		{#if inventory}
			<p class="text-sm text-text-secondary">{inventory.container_count} containers · {inventory.mounts.length} distinct mounts</p>
			{#if !inventory.mapping_verified}<p class="text-sm text-text-secondary" role="status">Arkive's own container could not be identified. Host paths cannot be verified.</p>{/if}
			{#each inventory.mounts as mount}
				<div class="rounded-lg border border-border p-3 space-y-1">
					<div class="flex flex-wrap justify-between gap-2">
						<p class="text-sm font-medium text-text">{mount.volume_name || mount.source || mount.type}</p>
						<span class="text-xs text-text-secondary">{mount.type} · {mount.status}</span>
					</div>
					<p class="text-xs text-text-secondary break-all">Host: {mount.source || 'Not applicable'}</p>
					<p class="text-xs text-text-secondary break-all">Arkive: {mount.arkive_path || 'Not mapped'}</p>
					<p class="text-xs text-text-secondary">{mount.reason}</p>
					{#each mount.consumers as consumer}
						<p class="text-xs text-text-secondary break-all">{consumer.container} ({consumer.status}) → {consumer.destination} ({consumer.read_only ? 'ro' : 'rw'})</p>
					{/each}
				</div>
			{/each}
		{/if}
	</div>

	<!-- Manual Add -->
	<div class="card">
		<h3 class="font-semibold text-text mb-4">Add Directory Manually</h3>
		<div class="grid grid-cols-1 md:grid-cols-2 gap-3 items-end">
			<div class="md:col-span-1">
				<FormInput
					id="new-dir-path"
					label="Path"
					bind:value={newPath}
					placeholder="/mnt/user/scripts"
					mono={true}
				/>
			</div>
			<div class="md:col-span-1">
				<FormInput
					id="new-dir-label"
					label="Label (optional)"
					bind:value={newLabel}
					placeholder="Scripts"
				/>
			</div>
		</div>
		<div class="mt-3 space-y-1">
			<label for="new-dir-excludes" class="text-sm font-medium text-text">Exclude patterns (optional, one per line)</label>
			<textarea id="new-dir-excludes" bind:value={newExcludes} rows="3"
				placeholder="*.tmp&#10;./data/&#10;cache/"
				class="w-full bg-bg-input border border-border rounded-md p-2 text-sm text-text font-mono"></textarea>
			<p class="text-xs text-text-secondary">Relative to this directory: *.tmp and cache/ match at any depth; ./data/ matches only at the root. Use * and ? for name wildcards, ** for recursive paths. No absolute paths, parent traversal, negation, brackets or backslashes.</p>
		</div>
		<button on:click={addDir} disabled={!newPath || addingManual} class="btn-primary mt-3 disabled:opacity-50">
			{addingManual ? 'Adding...' : 'Add'}
		</button>
	</div>

	<!-- Watched Directories List -->
	{#if loading}
		<div class="space-y-3">
			{#each Array(3) as _}
				<div class="card animate-skeleton h-16"></div>
			{/each}
		</div>
	{:else if directories.length === 0}
		<div class="card text-center py-12">
			<FolderOpen size={48} class="text-text-secondary mx-auto mb-4" />
			<p class="text-sm text-text-secondary">No directories configured. Use Scan above to discover directories to protect.</p>
		</div>
	{:else}
		<div>
			<h3 class="font-semibold text-text mb-1">Watched Directories ({directories.length})</h3>
			<p class="text-xs text-text-secondary mb-3">Saved exclusions apply to future file backups. Review previously saved patterns before your next backup.</p>
			<div class="space-y-3">
				{#each directories as dir}
					<div class="card">
						<div class="flex items-center justify-between gap-3">
							<div class="flex items-center gap-3 min-w-0">
								<div class="w-8 h-8 rounded-lg bg-bg-surface border border-border flex items-center justify-center shrink-0">
									<FolderOpen size={14} class="text-text-secondary" />
								</div>
								<div class="min-w-0">
									<p class="text-sm font-medium text-text">{dir.label || dir.path}</p>
									<p class="text-xs text-text-secondary font-mono mt-0.5 truncate">{dir.path}</p>
									<p class="text-xs text-text-secondary mt-1 break-all">Excludes: {(dir.exclude_patterns || []).join(', ') || 'None'}</p>
								</div>
							</div>
							<div class="flex items-center gap-3">
								<StatusBadge status={dir.enabled ? 'success' : 'warning'} size="sm" />
								<button on:click={() => startEdit(dir)} disabled={savingExcludes || removingId !== ''}
									class="btn-secondary text-xs" aria-label="Edit exclusions for {dir.label || dir.path}">Edit exclusions</button>
								<button
									on:click={() => removeDir(dir.id)}
									disabled={removingId !== '' || savingExcludes}
									class="-m-1.5 p-1.5 rounded text-text-secondary hover:text-danger disabled:opacity-50"
									aria-label="Remove {dir.label || dir.path}"
								>
									<svg class="w-4 h-4" aria-hidden="true" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" /></svg>
								</button>
							</div>
						</div>
						{#if editingId === dir.id}
							<div class="mt-3 space-y-2">
								<label for="edit-excludes-{dir.id}" class="text-sm text-text">Exclude patterns for {dir.label || dir.path} (one per line)</label>
								<textarea id="edit-excludes-{dir.id}" bind:value={editExcludes} rows="4" disabled={savingExcludes}
									class="w-full bg-bg-input border border-border rounded-md p-2 text-sm text-text font-mono"></textarea>
								<p class="text-xs text-text-secondary">These filters apply to future file backups, not existing snapshots or separate database dumps.</p>
								<div class="flex gap-2">
									<button on:click={() => saveExcludes(dir)} disabled={savingExcludes} class="btn-primary text-xs">{savingExcludes ? 'Saving...' : 'Save exclusions'}</button>
									<button on:click={() => editingId = ''} disabled={savingExcludes} class="btn-secondary text-xs">Cancel</button>
								</div>
							</div>
						{/if}
					</div>
				{/each}
			</div>
		</div>
	{/if}
</main>
