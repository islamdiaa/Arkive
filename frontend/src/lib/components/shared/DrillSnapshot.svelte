<script lang="ts">
  import type { DrillSnapshot } from '$lib/types';
  import { formatDate } from '$lib/utils/date';

  export let snapshot: DrillSnapshot;
  export let started: string | null = null;

  function ageAtStart(at: string, start: string | null) {
    if (!start) return '';
    const hours = (Date.parse(start) - Date.parse(at)) / 3600000;
    return hours >= 0 ? ` · ${Number(hours.toFixed(2))}h old at start` : '';
  }
</script>

{#if snapshot.snapshot_id}
  <p>Snapshot <code>{snapshot.snapshot_id}</code>{#if snapshot.snapshot_at} · {formatDate(snapshot.snapshot_at)}{ageAtStart(snapshot.snapshot_at, started)}{/if}</p>
{/if}
{#if snapshot.export_run}
  <p>Export <code>{snapshot.export_run}</code>{#if snapshot.export_at} · {formatDate(snapshot.export_at)}{ageAtStart(snapshot.export_at, started)}{/if}</p>
{/if}
