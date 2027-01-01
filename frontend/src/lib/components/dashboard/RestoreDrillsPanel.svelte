<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { ChevronRight, FlaskConical } from 'lucide-svelte';
	import DrillSnapshot from '$lib/components/shared/DrillSnapshot.svelte';
	import StatusBadge from '$lib/components/shared/StatusBadge.svelte';
	import { getDrill, listDrills, runDrill } from '$lib/api/drills';
	import { ApiError } from '$lib/api/client';
	import { addToast } from '$lib/stores/app';
	import { connected, subscribe as sseSubscribe } from '$lib/stores/sse';
	import { formatBytes, formatDuration } from '$lib/utils/format';
	import { formatDate, timeAgo } from '$lib/utils/date';
	import {
		differentExportRuns,
		drillCompletedToast,
		drillProviderName,
		drillCountsLabel,
		hasRunningDrill,
		locationName,
		runDrillErrorMessage,
	} from '$lib/utils/drills';
	import type { RestoreDrill, RestoreDrillDetail, RestoreDrillResult } from '$lib/types';

	/** How many recent drills to list. */
	export let limit: number = 5;
	/** Called when a drill starts or finishes, so the parent can refresh status. */
	export let onChange: (() => void) | undefined = undefined;

	let drills: RestoreDrill[] = [];
	let total = 0;
	let loading = true;
	let error = '';
	let starting = false;
	/** Drill id returned by POST /drills/run until it shows up as finished. */
	let awaitingId: string | null = null;

	let expandedId: string | null = null;
	let details: Record<string, RestoreDrillDetail> = {};
	let detailLoadingId: string | null = null;
	let detailError = '';

	$: running = starting || awaitingId !== null || hasRunningDrill(drills);

	// Fallback for a missed drill:completed event (SSE reconnecting): poll the
	// list while a drill is running.
	const POLL_MS = 15000;
	let pollTimer: ReturnType<typeof setInterval> | null = null;
	$: if (running && !pollTimer) {
		pollTimer = setInterval(load, POLL_MS);
	} else if (!running && pollTimer) {
		clearInterval(pollTimer);
		pollTimer = null;
	}

	let listRequest = 0;
	let detailRequest = 0;
	async function load() {
		const request = ++listRequest;
		try {
			const result = await listDrills(limit, 0);
			if (request !== listRequest) return;
			const trackedId = awaitingId ?? drills.find(d => d.status === 'running')?.id;
			drills = result.items;
			total = result.total;
			error = '';
			const tracked = drills.find(d => d.id === trackedId);
			if (tracked && tracked.status !== 'running') {
				awaitingId = null;
				// Refresh expanded managed results after a missed completion event.
				if (tracked.id === expandedId && !tracked.locations?.length) loadDetail(tracked.id);
				onChange?.();
			}
		} catch (e: any) {
			if (request !== listRequest) return;
			error = e?.message || 'Failed to load restore drills';
		} finally {
			if (request === listRequest) loading = false;
		}
	}

	async function loadDetail(id: string) {
		const request = ++detailRequest;
		detailLoadingId = id;
		detailError = '';
		try {
			const detail = await getDrill(id);
			if (request === detailRequest) details = { ...details, [id]: detail };
		} catch (e: any) {
			if (request === detailRequest) detailError = e?.message || 'Failed to load drill details';
		} finally {
			if (request === detailRequest) detailLoadingId = null;
		}
	}

	function toggle(drill: RestoreDrill) {
		if (expandedId === drill.id) {
			expandedId = null;
			return;
		}
		expandedId = drill.id;
		detailError = '';
		// External location results are already included in the history response.
		if (!drill.locations?.length && (!details[drill.id] || details[drill.id].status === 'running')) {
			loadDetail(drill.id);
		}
	}

	async function handleRun() {
		if (running) return;
		starting = true;
		try {
			const result = await runDrill();
			awaitingId = result?.drill_id ?? null;
			addToast({ type: 'info', message: 'Restore drill started' });
			onChange?.();
			await load();
		} catch (e: any) {
			const status = e instanceof ApiError ? e.status : undefined;
			const { tone, message } = runDrillErrorMessage(status, e?.message);
			addToast({ type: tone, message });
			if (status === 409) await load();
		} finally {
			starting = false;
		}
	}

	const unsubStarted = sseSubscribe('drill:started', (event) => {
		const id = event.data?.drill_id;
		if (typeof id === 'string' && !awaitingId) awaitingId = id;
		load();
		onChange?.();
	});

	const unsubCompleted = sseSubscribe('drill:completed', (event) => {
		addToast(drillCompletedToast(event.data ?? {}));
		load();
		onChange?.();
	});

	onMount(() => {
		let initial = true;
		return connected.subscribe(online => {
			if (initial || online) load();
			initial = false;
		});
	});

	onDestroy(() => {
		unsubStarted();
		unsubCompleted();
		if (pollTimer) clearInterval(pollTimer);
		pollTimer = null;
	});

	function seconds(value: number | null | undefined): string {
		if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
		if (value < 1) return '<1s';
		return formatDuration(Math.round(value));
	}
</script>

{#snippet resultTable(results: RestoreDrillResult[], label: string = 'Drill results')}
	<!-- Scrolls sideways on phones; focusable so it can be scrolled from the keyboard. -->
	<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
	<div class="overflow-x-auto" role="region" aria-label={label} tabindex="0">
		<table class="w-full text-xs">
			<thead>
				<tr class="text-left text-text-muted uppercase tracking-wide">
					<th class="py-1.5 pr-3 font-medium">Database</th>
					<th class="py-1.5 pr-3 font-medium">Type</th>
					<th class="py-1.5 pr-3 font-medium">Dump</th>
					<th class="py-1.5 pr-3 font-medium">Result</th>
					<th class="py-1.5 pr-3 font-medium">Time</th>
					<th class="py-1.5 font-medium">Detail</th>
				</tr>
			</thead>
			<tbody>
				{#each results as result, i (i)}
					<tr class="border-t border-border-muted align-top">
						<td class="py-1.5 pr-3">
							<span class="text-text font-medium">{result.db_name}</span>
							<span class="block text-text-muted">{result.container_name}</span>
						</td>
						<td class="py-1.5 pr-3 text-text-secondary">{result.db_type}</td>
						<td class="py-1.5 pr-3 text-text-secondary whitespace-nowrap">
							{typeof result.dump_size_bytes === 'number' ? formatBytes(result.dump_size_bytes) : '—'}
						</td>
						<td class="py-1.5 pr-3"><StatusBadge status={result.status} size="sm" /></td>
						<td class="py-1.5 pr-3 text-text-secondary whitespace-nowrap">{seconds(result.duration_seconds)}</td>
						<td class="py-1.5 text-text-secondary wrap-break-word {result.status === 'failed' ? 'text-danger font-mono' : ''}">{result.detail || '—'}</td>
					</tr>
				{/each}
			</tbody>
		</table>
	</div>
{/snippet}

<div class="bg-bg-surface border border-border rounded-lg p-5" data-testid="restore-drills-panel">
	<div class="flex flex-wrap items-start justify-between gap-3 mb-4">
		<div class="min-w-0">
			<div class="flex items-center gap-2">
				<FlaskConical class="w-4 h-4 text-text-secondary" />
				<h3 class="font-semibold text-text">Restore Drills</h3>
			</div>
			<p class="mt-1 text-xs text-text-secondary max-w-2xl">
				A drill tests a sample of database dumps from the latest matching snapshot in an isolated environment.
			</p>
		</div>
		<div class="flex items-center gap-2">
			<a href="/settings/general#restore-drills" class="btn-ghost btn-sm">Settings</a>
			<button
				class="btn-primary btn-sm disabled:opacity-50 disabled:cursor-not-allowed"
				on:click={handleRun}
				disabled={running}
			>
				{running ? 'Drill running...' : 'Run drill now'}
			</button>
		</div>
	</div>

	{#if loading}
		<div class="space-y-2">
			{#each Array(2) as _}
				<div class="h-10 rounded bg-bg-elevated animate-skeleton"></div>
			{/each}
		</div>
	{:else if error}
		<p class="text-sm text-danger">Could not load restore drills: {error}</p>
	{:else if drills.length === 0}
		<div class="rounded-lg border border-dashed border-border-muted bg-bg-elevated p-4">
			<p class="text-sm text-text-secondary">No restore drills yet.</p>
			<p class="text-xs text-text-muted mt-1">Run one now, or wait for the scheduled drill, to prove your database dumps restore.</p>
		</div>
	{:else}
		<div class="divide-y divide-border border border-border rounded-md">
			{#each drills as drill (drill.id)}
				{@const expanded = expandedId === drill.id}
				<div>
					<button
						type="button"
						class="w-full flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-2.5 text-left hover:bg-bg-surface-hover transition-colors"
						aria-expanded={expanded}
						aria-controls="drill-detail-{drill.id}"
						on:click={() => toggle(drill)}
					>
						<ChevronRight class="w-3.5 h-3.5 text-text-muted shrink-0 transition-transform {expanded ? 'rotate-90' : ''}" />
						<StatusBadge status={drill.status} size="sm" />
						<span class="text-sm text-text" title={drill.started_at ? formatDate(drill.started_at) : ''}>
							{drill.started_at ? timeAgo(drill.started_at) : '—'}
						</span>
						<span class="text-xs text-text-secondary">{drill.status === 'running' ? 'in progress' : seconds(drill.duration_seconds)}</span>
						<span class="text-xs text-text-secondary">{drillCountsLabel(drill)}</span>
						<span class="ml-auto text-[11px] text-text-muted">
							{drillProviderName(drill.provider)} · {drill.trigger}{drill.target_name ? ` · ${drill.target_name}` : ''}
						</span>
						{#if !expanded && drill.locations?.length}
							<span class="w-full flex flex-wrap gap-x-4 gap-y-1 text-xs text-text-secondary">
								{#each drill.locations as location}
									<span class="break-all">{locationName(location)} <StatusBadge status={location.status} size="sm" /></span>
								{/each}
							</span>
						{/if}
					</button>
					{#if expanded}
						{@const locations = drill.locations ?? details[drill.id]?.locations ?? []}
						<div id="drill-detail-{drill.id}" class="px-3 pb-3 pt-1 bg-bg-elevated">
							{#if drill.error_message}
								<p class="mb-2 rounded border px-3 py-2 text-xs break-words {drill.status === 'failed' ? 'border-danger-muted bg-danger-bg text-danger' : 'border-warning/30 bg-warning-bg text-warning'}">{drill.error_message}</p>
							{/if}
							{#if drill.provider === 'external_restic'}
								{#if drill.source_tag || drill.export_path}
									<p class="mb-2 text-xs text-text-secondary break-all">
										Tag {drill.source_tag || '—'}{drill.source_host ? ` · Host ${drill.source_host}` : ''} · {drill.export_path}
									</p>
								{/if}
								{#if differentExportRuns(locations)}
									<p class="mb-2 text-xs text-warning">
										{#if !drill.error_message || drill.status !== 'limited'}The locations contain different export runs.{/if}
										One copy may be behind. Compare the export times below.
									</p>
								{:else if locations.length > 1 && locations.every(location => location.export_run) && !drill.error_message}
									<p class="mb-2 text-xs text-text-secondary">Both locations contain the same export run.</p>
								{/if}
							{:else if drill.snapshot_id}
								<p class="mb-2 text-[11px] text-text-muted">Snapshot <span class="font-mono">{drill.snapshot_id.slice(0, 8)}</span>{drill.started_at ? ` · started ${formatDate(drill.started_at)}` : ''}</p>
							{/if}
							{#if detailError}
								<p class="text-xs text-danger">{detailError}</p>
							{/if}
							{#if locations.length}
								{#each locations as location}
									<div class="border-t border-border-muted py-2 space-y-1 text-xs text-text-secondary">
										<div class="flex flex-wrap gap-2 items-center">
											<strong class="text-text break-all">{locationName(location)}</strong>
											<StatusBadge status={location.status} size="sm" />
											<span>{drillCountsLabel(location)}</span>
										</div>
										{#if location.error_message}
											<p class={location.status === 'failed' ? 'text-danger' : 'text-warning'}>{location.error_message}</p>
										{/if}
										<div class="space-y-1 break-all">
											{#if location.repository_id}
												<p>{location.repository_verified ? 'Repository verified' : 'Repository unverified'} <code>{location.repository_id}</code></p>
											{/if}
											<DrillSnapshot snapshot={location} started={drill.started_at} />
										</div>
										{#if location.results?.length}
											{@render resultTable(location.results, `Drill results for ${locationName(location)}`)}
										{/if}
									</div>
								{/each}
							{:else if detailLoadingId === drill.id && !details[drill.id]}
								<p class="text-xs text-text-secondary">Loading results...</p>
							{:else if details[drill.id]?.results?.length}
								{@render resultTable(details[drill.id].results)}
							{:else if drill.status === 'running'}
								<p class="text-xs text-text-secondary">Drill in progress — results appear when it finishes.</p>
							{:else}
								<p class="text-xs text-text-secondary">No per-database results were recorded for this drill.</p>
							{/if}
						</div>
					{/if}
				</div>
			{/each}
		</div>
		{#if total > drills.length}
			<p class="mt-2 text-[11px] text-text-muted">Showing the {drills.length} most recent of {total} drills.</p>
		{/if}
	{/if}
</div>
