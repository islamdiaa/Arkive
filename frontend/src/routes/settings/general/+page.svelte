<svelte:head>
	<title>General Settings | Arkive</title>
</svelte:head>

<script lang="ts">
  import Header from '$lib/components/layout/Header.svelte';
  import { api } from '$lib/api/client';
  import { addToast } from '$lib/stores/app';
  import { onMount, tick } from 'svelte';
  import ExternalResticFields from './ExternalResticFields.svelte';
  import { settingsSchema, type ExternalResticSettings } from '$lib/schemas/settings';
  import SectionCard from '$lib/components/ui/SectionCard.svelte';
  import FormInput from '$lib/components/ui/FormInput.svelte';
  import FormSelect from '$lib/components/ui/FormSelect.svelte';
  import FormToggle from '$lib/components/ui/FormToggle.svelte';
  import CronEditor from '$lib/components/shared/CronEditor.svelte';
  import { saveSettings } from '$lib/api/settings';
  import { describeCron } from '$lib/utils/schedule';

  let serverName = '';
  // The container's time zone (its TZ variable). Schedules run in it; it is not a setting.
  let serverTimezone = 'UTC';
  let retentionDays = 30;
  let keepDaily = 7;
  let keepWeekly = 4;
  let keepMonthly = 6;
  let logLevel = 'INFO';
  let dumpCompression = 'none';
  let backupTimeoutMinutes: number | string = 60;
  let provider = 'restic';
  let external: ExternalResticSettings = {
    external_restic_primary: '', external_restic_secondary: '',
    external_restic_tag: '', external_restic_host: '', external_restic_export_path: '',
    external_restic_snapshot_max_hours: 24, external_restic_export_max_hours: 24,
  };
  let drillEnabled = true;
  let drillSchedule = '0 7 * * 0';
  let drillMaxDatabases: number | string = 3;
  let drillMaxDumpMb: number | string = 2048;
  let saving = false;
  let saved = false;
  let loading = true;
  let error = '';
  let errors: Record<string, string> = {};

  // Track original values for dirty detection
  let originalValues = '';
  let savedProvider: Record<string, string | number> = {};
  function providerSettings() {
    return {
      restore_drill_provider: provider,
      ...(provider === 'external_restic' ? external : {}),
    };
  }

  function snapshot(): string {
    return JSON.stringify({
      serverName, retentionDays, keepDaily, keepWeekly, keepMonthly, logLevel,
      dumpCompression, backupTimeoutMinutes, drillEnabled, drillSchedule, drillMaxDatabases, drillMaxDumpMb,
      provider, external: provider === 'external_restic' ? external : null,
    });
  }
  $: currentValues = JSON.stringify({
    serverName, retentionDays, keepDaily, keepWeekly, keepMonthly, logLevel,
    dumpCompression, backupTimeoutMinutes, drillEnabled, drillSchedule, drillMaxDatabases, drillMaxDumpMb,
    provider, external: provider === 'external_restic' ? external : null,
  });
  $: isDirty = !loading && originalValues !== currentValues;

  // Human-readable drill schedule, hidden when it would just repeat the cron string.
  $: drillScheduleText = describeCron(drillSchedule) === drillSchedule.trim().replace(/\s+/g, ' ')
    ? ''
    : describeCron(drillSchedule);

  const dumpCompressionOptions = [
    { value: 'none', label: 'Uncompressed — recommended: restic compresses and deduplicates, much smaller daily repository growth' },
    { value: 'gzip', label: 'gzip — smaller local dump folder, larger repository growth' },
  ];

  const logLevelOptions = [
    { value: 'DEBUG', label: 'Debug' },
    { value: 'INFO', label: 'Info' },
    { value: 'WARN', label: 'Warning' },
    { value: 'ERROR', label: 'Error' },
  ];

  onMount(async () => {
    try {
      const data = await api.getSettings();
      serverName = data.server_name || '';
      serverTimezone = data.server_timezone || 'UTC';
      retentionDays = data.retention_days || 30;
      keepDaily = data.keep_daily || 7;
      keepWeekly = data.keep_weekly || 4;
      keepMonthly = data.keep_monthly || 6;
      logLevel = data.log_level || 'INFO';
      dumpCompression = data.dump_compression === 'gzip' ? 'gzip' : 'none';
      backupTimeoutMinutes = data.backup_timeout_minutes ?? 60;
      provider = data.restore_drill_provider || 'restic';
      external = {
        external_restic_primary: data.external_restic_primary || '',
        external_restic_secondary: data.external_restic_secondary || '',
        external_restic_tag: data.external_restic_tag || '',
        external_restic_host: data.external_restic_host || '',
        external_restic_export_path: data.external_restic_export_path || '',
        external_restic_snapshot_max_hours: Number(data.external_restic_snapshot_max_hours ?? 24),
        external_restic_export_max_hours: Number(data.external_restic_export_max_hours ?? 24),
      };
      drillEnabled = data.restore_drill_enabled !== false && data.restore_drill_enabled !== 'false';
      drillSchedule = data.restore_drill_schedule || '0 7 * * 0';
      drillMaxDatabases = Number(data.restore_drill_max_databases) || 3;
      drillMaxDumpMb = Number(data.restore_drill_max_dump_mb) || 2048;
      originalValues = snapshot();
      savedProvider = providerSettings();
    } catch (e: any) {
      error = e.message || 'Failed to load settings';
    }
    loading = false;
    // Deep link from the dashboard's drills panel (/settings/general#restore-drills):
    // the settings layout scrolls an inner container, so scroll the section into view.
    if (window.location.hash === '#restore-drills') {
      await tick();
      document.getElementById('restore-drills')?.scrollIntoView({ block: 'start' });
    }
  });

  async function save() {
    const values = {
      server_name: serverName,
      retention_days: retentionDays,
      keep_daily: keepDaily, keep_weekly: keepWeekly, keep_monthly: keepMonthly,
      log_level: logLevel,
      dump_compression: dumpCompression,
      backup_timeout_minutes: backupTimeoutMinutes === '' ? NaN : Number(backupTimeoutMinutes),
      restore_drill_enabled: drillEnabled,
      restore_drill_schedule: drillSchedule.trim(),
      // Empty number inputs become 0/NaN here so validation rejects them.
      restore_drill_max_databases: Number(drillMaxDatabases),
      restore_drill_max_dump_mb: Number(drillMaxDumpMb),
    };
    const selection = providerSettings();
    const result = settingsSchema.safeParse({ ...values, ...selection });
    if (!result.success) {
      errors = Object.fromEntries(result.error.issues.map(e => [e.path.map(String).join('.') || '_root', e.message]));
      const first = result.error.issues[0];
      addToast({ type: 'error', message: `${first.path.map(String).join('.') || 'Settings'}: ${first.message}` });
      return;
    }
    errors = {};
    saving = true;
    try {
      // Submitting a profile key pins its current repository ID. Only send changed fields.
      const changes = Object.entries(selection).filter(([key, value]) => savedProvider[key] !== value);
      const submitted = snapshot();
      await saveSettings({ ...values, ...Object.fromEntries(changes) });
      savedProvider = selection;
      saved = true;
      originalValues = submitted;
      addToast({ type: 'success', message: 'Settings saved' });
      setTimeout(() => saved = false, 3000);
    } catch (e: any) {
      addToast({ type: 'error', message: e.message || 'Failed to save' });
    }
    saving = false;
  }
</script>

<Header title="General Settings" />

<main class="p-6 space-y-6">
  <div>
    <h2 class="text-2xl font-semibold text-text">General Settings</h2>
    <p class="text-sm text-text-secondary mt-1">Configure server identity and retention policies</p>
  </div>

  {#if error}
    <div class="p-4 bg-danger-bg border border-danger/30 rounded text-danger text-sm">{error}</div>
  {/if}

  {#if loading}
    <div class="card animate-skeleton h-64"></div>
  {:else}
    <SectionCard title="Server" description="Name and time zone of this Arkive instance">
      <div class="grid grid-cols-2 gap-4">
        <FormInput
          id="server-name"
          label="Server Name"
          bind:value={serverName}
          placeholder="my-unraid-server"
        />
        <FormInput
          id="timezone"
          label="Timezone"
          value={serverTimezone}
          disabled
          hint="Schedules run in this time zone. It is the container's: set the TZ variable to change it. Unraid passes the server's time zone."
        />
      </div>
    </SectionCard>

    <SectionCard title="Retention Policy" description="How many snapshots to keep before pruning">
      <div class="grid grid-cols-2 gap-4">
        <FormInput
          id="keep-daily"
          label="Keep Daily"
          type="number"
          bind:value={keepDaily}
          error={errors.keep_daily}
          mono={true}
        />
        <FormInput
          id="keep-weekly"
          label="Keep Weekly"
          type="number"
          bind:value={keepWeekly}
          error={errors.keep_weekly}
          mono={true}
        />
        <FormInput
          id="keep-monthly"
          label="Keep Monthly"
          type="number"
          bind:value={keepMonthly}
          error={errors.keep_monthly}
          mono={true}
        />
        <FormInput
          id="retention-days"
          label="Max Retention Days"
          type="number"
          bind:value={retentionDays}
          error={errors.retention_days}
          mono={true}
        />
      </div>
    </SectionCard>

    <SectionCard title="Backup Timeout" description="Maximum runtime for each target's backup attempt, including scanning and uploading">
      <FormInput
        id="backup-timeout-minutes"
        label="Backup timeout (minutes)"
        type="number"
        bind:value={backupTimeoutMinutes}
        error={errors.backup_timeout_minutes}
        hint="0 = no time limit. For example, 1440 = 24 hours. Applies to the next backup attempt; manual cancellation remains available. Without a limit, a stalled backup can block later jobs until cancelled."
        mono={true}
      />
    </SectionCard>

    <SectionCard title="Database Dumps" description="How Arkive writes database dumps before each backup">
      <FormSelect
        id="dump-compression"
        label="Dump Compression"
        bind:value={dumpCompression}
        options={dumpCompressionOptions}
      />
      <p class="text-xs text-text-secondary">
        Uncompressed dumps let restic deduplicate unchanged data between days, so each new snapshot only stores what changed. gzip scrambles the whole file on every change, so each backup uploads nearly the full dump again. Existing dumps in either format stay restorable.
      </p>
    </SectionCard>

    <div id="restore-drills" class="scroll-mt-6">
      <SectionCard title="Restore Drills" description="Prove your database dumps actually restore, not just that they exist">
        <p class="text-sm text-text-secondary">
          A drill restores a sample of database dumps from the latest matching snapshot in an isolated environment. Review the results on the dashboard. A failed drill sends a “Restore drill failed” notification.
        </p>
        <FormSelect
          id="restore-drill-provider"
          label="Recovery provider"
          bind:value={provider}
          options={[{ value: 'restic', label: 'Restic storage targets' }, { value: 'external_restic', label: 'External Restic (Zerobyte)' }]}
        />
        {#if provider === 'external_restic'}
          <ExternalResticFields bind:external bind:errors />
        {/if}
        <FormToggle
          id="restore-drill-enabled"
          checked={drillEnabled}
          label={drillEnabled ? 'Scheduled drills enabled' : 'Scheduled drills disabled'}
          description="You can always run a drill manually from the dashboard"
          on:change={(e) => (drillEnabled = e.detail.checked)}
        />
        <div class={drillEnabled ? '' : 'opacity-60'}>
          <CronEditor bind:value={drillSchedule} label="Drill schedule" />
          {#if drillScheduleText}
            <p class="text-xs text-text-secondary mt-1">{drillScheduleText}</p>
          {/if}
        </div>
        <div class="grid grid-cols-2 gap-4">
          <FormInput
            id="restore-drill-max-databases"
            label={provider === 'external_restic' ? 'Databases per location' : 'Databases per drill'}
            type="number"
            bind:value={drillMaxDatabases}
            error={errors.restore_drill_max_databases}
            hint={provider === 'external_restic' ? 'Each location restores up to this many databases (1–100)' : 'How many databases each drill restores (1–100)'}
            mono={true}
          />
          <FormInput
            id="restore-drill-max-dump-mb"
            label="Max dump size (MB)"
            type="number"
            bind:value={drillMaxDumpMb}
            error={errors.restore_drill_max_dump_mb}
            hint="Larger dumps are skipped to keep drills quick"
            mono={true}
          />
        </div>
        {#if errors.restore_drill_schedule}
          <p class="text-xs text-danger" role="alert">{errors.restore_drill_schedule}</p>
        {/if}
      </SectionCard>
    </div>

    <SectionCard title="Logging" description="Control verbosity of application logs">
      <div class="max-w-xs">
        <FormSelect
          id="log-level"
          label="Log Level"
          bind:value={logLevel}
          options={logLevelOptions}
        />
      </div>
    </SectionCard>

    <div class="flex items-center gap-3">
      <button on:click={save} disabled={saving} class="btn-primary disabled:opacity-50">
        {#if saving}Saving...{:else}Save Settings{/if}
      </button>
      {#if saved}
        <span class="text-sm text-success">Settings saved</span>
      {/if}
      {#if isDirty}
        <span class="flex items-center gap-1.5 text-xs text-warning">
          <span class="w-1.5 h-1.5 rounded-full bg-warning"></span>
          Unsaved changes
        </span>
      {/if}
    </div>
  {/if}
</main>
