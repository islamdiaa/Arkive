<script lang="ts">
  import { onMount } from 'svelte';
  import FormInput from '$lib/components/ui/FormInput.svelte';
  import FormSelect from '$lib/components/ui/FormSelect.svelte';
  import StatusBadge from '$lib/components/shared/StatusBadge.svelte';
  import DrillSnapshot from '$lib/components/shared/DrillSnapshot.svelte';
  import { externalResticSchema, type ExternalResticSettings } from '$lib/schemas/settings';
  import { listExternalResticProfiles, testExternalRestic } from '$lib/api/drills';
  import { differentExportRuns, locationName } from '$lib/utils/drills';
  import type { LocationCheck } from '$lib/types';

  export let external: ExternalResticSettings;
  export let errors: Record<string, string>;

  let options: { value: string; label: string }[] = [];
  let loading = true;
  let profileError = '';
  let testing = false;
  let checkedSettings = '';
  let checkError = '';
  let results: LocationCheck[] = [];

  onMount(async () => {
    try {
      const { profiles = [] } = await listExternalResticProfiles();
      options = profiles.map(({ key, label }) => ({ value: key, label: `${label} (${key})` }));
    } catch (e: any) {
      profileError = e.message || 'Could not load mounted profiles';
    } finally {
      loading = false;
    }
  });

  function withSavedLocation(available: typeof options, key: string) {
    return key && !available.some(option => option.value === key)
      ? [...available, { value: key, label: `${key} (unavailable)` }]
      : available;
  }

  async function testConnection() {
    checkedSettings = JSON.stringify(external);
    results = [];
    checkError = '';
    const parsed = externalResticSchema.safeParse(external);
    if (!parsed.success) {
      errors = Object.fromEntries(parsed.error.issues.map(issue => [issue.path[0], issue.message]));
      checkError = parsed.error.issues[0].message;
      return;
    }
    errors = {};
    testing = true;
    try {
      results = (await testExternalRestic(parsed.data)).locations;
    } catch (e: any) {
      checkError = e.message || 'Could not check the selected locations';
    } finally {
      testing = false;
    }
  }
</script>

<p class="text-xs text-text-secondary">
  Mount one profile per repository on the server. Arkive checks the newest matching snapshot at each
  location in order. Choose two locations only for copies of the same backup job.
</p>
{#if loading}
  <p class="text-xs text-text-secondary">Loading profiles…</p>
{:else}
  {#if profileError || !options.length}
    <p class="text-xs text-danger" role="alert">{profileError || 'No mounted profiles found. Mount a profile and reload settings.'}</p>
  {/if}
  <div class="grid gap-4 sm:grid-cols-2">
    <FormSelect id="external-restic-primary" label="Primary location" placeholder="Select a location"
      options={withSavedLocation(options, external.external_restic_primary)}
      bind:value={external.external_restic_primary} error={errors.external_restic_primary} />
    <FormSelect id="external-restic-secondary" label="Secondary location (optional)"
      options={[{ value: '', label: 'None' }, ...withSavedLocation(options, external.external_restic_secondary)]}
      bind:value={external.external_restic_secondary} error={errors.external_restic_secondary} />
    <FormInput id="external-restic-tag" label="Job tag" bind:value={external.external_restic_tag}
      hint="Exact Restic tag for this job" error={errors.external_restic_tag} />
    <FormInput id="external-restic-host" label="Hostname (optional)" bind:value={external.external_restic_host}
      hint="Match the snapshot hostname exactly" error={errors.external_restic_host} />
  </div>
  <FormInput id="external-restic-exports" label="Export directory" bind:value={external.external_restic_export_path}
    hint="Absolute path to the Arkive ready directory inside the snapshot" error={errors.external_restic_export_path} />
  <div class="grid gap-4 sm:grid-cols-2">
    <FormInput id="external-restic-snapshot-age" label="Max snapshot age (hours)" type="number"
      bind:value={external.external_restic_snapshot_max_hours} error={errors.external_restic_snapshot_max_hours} />
    <FormInput id="external-restic-export-age" label="Max export age (hours)" type="number"
      bind:value={external.external_restic_export_max_hours} error={errors.external_restic_export_max_hours} />
  </div>
  <div class="space-y-2 text-xs text-text-secondary">
    <button type="button" class="btn-secondary btn-sm" disabled={testing || !options.length} on:click={testConnection}>
      {testing ? 'Checking locations…' : 'Test connection'}
    </button>
    <p>This checks snapshot metadata and export manifests without downloading database dumps.</p>
    <div aria-live="polite" class="space-y-2">
      {#if checkedSettings === JSON.stringify(external)}
        {#if checkError}<p class="text-danger">{checkError}</p>{/if}
        {#each results as location}
          <div class="space-y-1 break-all">
            <p><strong>{locationName(location)}</strong> <StatusBadge status={location.status} size="sm" /></p>
            {#if location.error_message}<p class="text-danger">{location.error_message}</p>{/if}
            <DrillSnapshot snapshot={location} />
          </div>
        {/each}
        {#if differentExportRuns(results)}
          <p class="text-warning">The locations contain different export runs. One copy may be behind.</p>
        {/if}
      {/if}
    </div>
  </div>
{/if}
