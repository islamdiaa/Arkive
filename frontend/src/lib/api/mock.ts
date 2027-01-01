/**
 * Mock API client for demo/preview mode.
 * Returns realistic demo data so the UI can render without the FastAPI backend.
 */
import { fallbackEventCatalog } from '$lib/utils/notification-events';

const DEMO_LAST_DRILL = {
  id: 'drill-demo-1',
  status: 'passed',
  started_at: new Date(Date.now() - 2 * 86400000).toISOString(),
  completed_at: new Date(Date.now() - 2 * 86400000 + 184000).toISOString(),
  databases_tested: 3,
  databases_passed: 3,
  databases_failed: 0,
};

const DEMO_STATUS = {
  version: '0.7.8',
  uptime_seconds: 86400,
  setup_completed: true,
  platform: 'unraid',
  hostname: 'tower',
  status: 'ok',
  health: 'healthy',
  containers_discovered: 14,
  databases_found: 6,
  targets_configured: 2,
  total_snapshots: 47,
  storage_used_bytes: 12884901888,
  targets: { total: 2, healthy: 2 },
  databases: { total: 6, healthy: 6 },
  storage: { total_bytes: 12884901888 },
  last_backup: {
    status: 'success',
    started_at: new Date(Date.now() - 720000).toISOString(),
    completed_at: new Date(Date.now() - 378000).toISOString(),
    duration_seconds: 342,
  },
  last_backup_status: 'success',
  next_backup: new Date(Date.now() + 7200000).toISOString(),
  checks: {
    database: { ok: true, message: 'connected' },
    scheduler: { ok: true, message: 'running' },
    disk: { ok: true, free_bytes: 53687091200, total_bytes: 107374182400, used_percent: 50.0, message: '50.0% used, 51200 MB free' },
    binaries: { ok: true, message: 'restic and rclone available' },
  },
  coverage: {
    readiness: 'migration_ready',
    migration_ready: true,
    appdata_protected: true,
    flash_protected: true,
    watched_directories: 2,
    protected_directories: ['/mnt/user/appdata', '/mnt/user/domains'],
    recommended_directories: [],
    warnings: [],
  },
  trust_score: 94,
  last_verified_at: new Date(Date.now() - 3600000).toISOString(),
  verification_status: {
    last_verified_at: new Date(Date.now() - 3600000).toISOString(),
    trust_score: 94,
    verification_passing: true,
  },
  backup_freshness: {
    stale: false,
    checked_at: new Date(Date.now() - 300000).toISOString(),
    stale_jobs: [] as Array<{ job_id: string; job_type?: string; job_name: string; last_good_at: string | null; threshold_hours: number | null; overdue_hours: number | null; schedule?: string; schedule_problem?: string | null }>,
  },
  recovery_kit_confirmed: false,
  last_drill: DEMO_LAST_DRILL as typeof DEMO_LAST_DRILL | null,
  offsite: {
    has_offsite_copy: true,
    warning: false,
    uncertain: false,
    enabled_targets: 2,
    offsite_targets: 2,
    local_targets: [] as Array<{ id: string; name: string; type: string; reason: string }>,
    unused_offsite_targets: [] as Array<{ id: string; name: string; type: string }>,
    message: null as string | null,
  },
};

const DEMO_JOBS = {
  jobs: [
    {
      id: 'job-full',
      name: 'Full Backup',
      type: 'full',
      schedule: '0 7 * * *',
      enabled: true,
      targets: ['target-b2-main'],
      directories: ['/mnt/user/appdata', '/mnt/user/domains'],
      exclude_patterns: [],
      include_databases: true,
      include_flash: true,
      last_run: { started_at: new Date(Date.now() - 720000).toISOString(), status: 'success' },
      next_run: new Date(Date.now() + 7200000).toISOString(),
      created_at: '2026-01-15T10:00:00Z',
      updated_at: '2026-02-20T08:00:00Z',
    },
    {
      id: 'job-db-dumps',
      name: 'DB Dumps',
      type: 'db_dump',
      schedule: '0 6,18 * * *',
      enabled: true,
      targets: [],
      directories: ['/mnt/user/appdata', '/mnt/user/domains'],
      exclude_patterns: [],
      include_databases: true,
      include_flash: true,
      last_run: { started_at: new Date(Date.now() - 3600000).toISOString(), status: 'partial' },
      next_run: new Date(Date.now() + 600000).toISOString(),
      created_at: '2026-01-15T10:00:00Z',
      updated_at: '2026-02-20T08:00:00Z',
    },
    {
      id: 'job-flash',
      name: 'Flash Backup',
      type: 'flash',
      schedule: '0 5 * * *',
      enabled: true,
      targets: [],
      directories: ['/mnt/user/appdata', '/mnt/user/domains'],
      exclude_patterns: [],
      include_databases: true,
      include_flash: true,
      last_run: { started_at: new Date(Date.now() - 7200000).toISOString(), status: 'success' },
      next_run: new Date(Date.now() + 3600000).toISOString(),
      created_at: '2026-01-15T10:00:00Z',
      updated_at: '2026-02-20T08:00:00Z',
    },
  ],
};

const DEMO_RUN_DETAIL = {
  progress: null,
  id: 'run-demo-1',
  job_id: 'job-db-dumps',
  job_name: 'DB Dumps',
  job_type: 'db_dump',
  status: 'partial',
  trigger: 'scheduled',
  started_at: new Date(Date.now() - 3600000).toISOString(),
  completed_at: new Date(Date.now() - 3500000).toISOString(),
  duration_seconds: 100,
  databases_discovered: 3,
  databases_dumped: 2,
  databases_failed: 0,
  flash_backed_up: 0,
  flash_size_bytes: 0,
  total_size_bytes: 3221225472,
  error_message: 'Backup completed with problems (1 database skipped: paperless-db is not running)',
  databases: [
    { id: 1, container_name: 'immich-postgres', db_type: 'postgres', db_name: 'immich', dump_size_bytes: 2147483648, integrity_check: 'ok', status: 'success', host_path: null, error: null },
    { id: 2, container_name: 'vaultwarden-db', db_type: 'postgres', db_name: 'vaultwarden', dump_size_bytes: 52428800, integrity_check: 'ok', status: 'success', host_path: null, error: null },
    { id: 3, container_name: 'paperless-db', db_type: 'postgres', db_name: 'paperless', dump_size_bytes: 0, integrity_check: 'skipped', status: 'skipped', host_path: null, error: 'Container paperless-db is not running' },
  ],
  targets: [
    { id: 1, target_id: 'target-b2-main', status: 'success', snapshot_id: 'abc12345', upload_bytes: 3221225472, duration_seconds: 80, error: null, target_name: 'Backblaze B2 — Primary', target_provider: 'b2', stats: { data_added: 268435456, data_added_packed: 134217728, files_new: 12, files_changed: 8, files_unmodified: 420, total_files_processed: 440, total_bytes_processed: 3221225472 } },
  ],
};

const DEMO_RUNS = {
  items: [DEMO_RUN_DETAIL],
  runs: [DEMO_RUN_DETAIL],
  total: 1,
};

const DEMO_TARGETS = {
  targets: [
    {
      id: 'target-b2-main',
      name: 'Backblaze B2 — Primary',
      type: 'b2',
      enabled: 1,
      config: { key_id: '***', app_key: '***', bucket: 'arkive-tower-backups' },
      status: 'ok',
      last_tested: new Date(Date.now() - 300000).toISOString(),
      snapshot_count: 35,
      total_size_bytes: 12884901888,
      created_at: '2026-01-15T10:00:00Z',
      updated_at: '2026-01-15T10:00:00Z',
    },
    {
      id: 'target-sftp-nas',
      name: 'SFTP — NAS',
      type: 'sftp',
      enabled: 1,
      config: { host: '192.168.1.100', username: 'test-user', password: '***', remote_path: '/backups/arkive' },
      status: 'unknown',
      last_tested: null,
      snapshot_count: 12,
      total_size_bytes: 8589934592,
      created_at: '2026-01-20T14:00:00Z',
      updated_at: '2026-01-20T14:00:00Z',
    },
  ],
};

const DEMO_DATABASES = {
  databases: [
    { key: 'immich-postgres_immich-3f2a9c1d', container_name: 'immich-postgres', db_type: 'postgres', db_name: 'immich', host_path: null, excluded: false },
    { key: 'vaultwarden-db_vaultwarden-8b41e0a7', container_name: 'vaultwarden-db', db_type: 'postgres', db_name: 'vaultwarden', host_path: null, excluded: false },
    { key: 'paperless-db_paperless-c95d1b22', container_name: 'paperless-db', db_type: 'postgres', db_name: 'paperless', host_path: null, excluded: false },
    { key: 'nextcloud-mariadb_nextcloud-1e7f4a90', container_name: 'nextcloud-mariadb', db_type: 'mariadb', db_name: 'nextcloud', host_path: null, excluded: false },
    { key: 'authelia-redis_redis-64c0d3b8', container_name: 'authelia-redis', db_type: 'redis', db_name: 'redis', host_path: null, excluded: false },
    { key: 'home-assistant_home-assistant_v2.db-a07e5f31', container_name: 'home-assistant', db_type: 'sqlite', db_name: 'home-assistant_v2.db', host_path: '/mnt/user/appdata/home-assistant/home-assistant_v2.db', excluded: false },
  ],
};

const MIB = 1024 * 1024;

/** Twice-daily dump history (oldest first) ending 12 minutes ago. */
function _demoTrend(sizesMb: number[], shrunkLast = false): any[] {
  const n = sizesMb.length;
  return sizesMb.map((mb, i) => {
    const at = new Date(Date.now() - 720000 - (n - 1 - i) * 12 * 3600000).toISOString().replace(/\.\d{3}Z$/, 'Z');
    return {
      run_id: `run-demo-${n - i}`,
      at,
      status: 'success',
      size_bytes: Math.round(mb * MIB),
      shrunk: shrunkLast && i === n - 1,
    };
  });
}

function _demoHealth(index: number, sizesMb: number[], extra: Record<string, any> = {}): any {
  const db = DEMO_DATABASES.databases[index];
  const trend = extra.trend ?? _demoTrend(sizesMb, !!extra.shrunk);
  const last = trend[trend.length - 1];
  const previous = trend[trend.length - 2];
  return {
    key: db.key,
    container_name: db.container_name,
    db_type: db.db_type,
    db_name: db.db_name,
    host_path: db.host_path,
    excluded: db.excluded,
    status: 'ok',
    issues: [] as string[],
    notes: [] as string[],
    last_attempt: { status: 'success', at: last.at, run_id: last.run_id, error: null },
    last_success_at: last.at,
    last_success_run_id: last.run_id,
    size_bytes: last.size_bytes,
    integrity_check: 'ok',
    baseline_bytes: previous ? previous.size_bytes : null,
    size_change_percent: previous ? Math.round(((last.size_bytes - previous.size_bytes) * 1000) / previous.size_bytes) / 10 : null,
    shrunk: false,
    shrink_percent: null as number | null,
    trend,
    last_drill: null as any,
    restorable_as_of: last.at,
    ...extra,
  };
}

function _demoDrill(drillId: string, status: string, detail: string): any {
  const drill = DEMO_DRILLS.items.find((d) => d.id === drillId);
  return {
    status,
    at: drill?.completed_at ?? null,
    drill_id: drillId,
    detail,
    dump_file: null,
    dump_dumped_at: drill?.started_at ?? null,
    snapshot_id: drill?.snapshot_id ?? null,
  };
}

function _demoDatabaseHealth(): any {
  const items = [
    _demoHealth(0, [205, 206, 206, 207, 208, 208, 209, 210, 211, 211, 212, 213, 214, 214], {
      last_drill: _demoDrill('drill-demo-1', 'passed', 'Restored into postgres:14 — 42 tables'),
    }),
    _demoHealth(1, [5, 5, 5, 5, 5, 5, 5, 5, 5.1, 5.1, 5.1, 5.1, 5.1, 5.1], {
      last_drill: _demoDrill('drill-demo-1', 'passed', 'Restored into postgres:16-alpine — 31 tables'),
    }),
    _demoHealth(2, [96, 96, 97, 97, 97, 98, 98, 98, 99, 99, 99, 100, 100, 100], {
      status: 'warning',
      issues: ['Last restore drill failed'],
      last_drill: _demoDrill('drill-demo-0', 'failed', 'psql: ERROR: relation "documents_document" does not exist'),
    }),
    _demoHealth(3, [98, 98, 99, 99, 99, 100, 100, 100, 100, 101, 101, 101, 102, 102], {
      last_drill: _demoDrill('drill-demo-1', 'passed', 'Restored into mariadb:11 — 108 tables'),
    }),
    _demoHealth(4, [2, 2, 2.1, 2, 2.1, 2.1, 2, 2.1, 2.1, 2.1, 2.2, 2.1, 2.2, 2.2], {
      last_drill: _demoDrill('drill-demo-1', 'skipped', 'redis dumps are not drill-tested'),
      // Redis dumps aren't size-checked (see services/database_health.py).
      baseline_bytes: null,
      notes: ['Dump size is not checked for shrinking: Redis dumps are cache and queue snapshots'],
    }),
    _demoHealth(5, [1180, 1184, 1190, 1195, 1199, 1204, 1210, 1214, 1219, 1224, 1229, 1233, 1238, 392], {
      status: 'warning',
      shrunk: true,
      shrink_percent: 68,
      baseline_bytes: 1229 * MIB,
      size_change_percent: -68.3,
      issues: ['Latest dump is 68% smaller than its recent median (392.0 MB vs 1.2 GB)'],
    }),
  ];
  const summary = { ok: 0, warning: 0, failed: 0, never_dumped: 0, excluded: 0 } as Record<string, number>;
  for (const item of items) summary[item.status] = (summary[item.status] ?? 0) + 1;
  return {
    items,
    databases: items,
    total: items.length,
    summary,
    policy: {
      shrink_alert_percent: DEMO_SETTINGS.dump_shrink_alert_percent,
      shrink_min_mb: DEMO_SETTINGS.dump_shrink_min_mb,
      baseline_dumps: 5,
      min_baseline_dumps: 3,
    },
    latest_upload_at: items[0].restorable_as_of,
    generated_at: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'),
  };
}

let DEMO_DATABASE_HEALTH: any = null;

function _mockDatabaseHealth(): any {
  DEMO_DATABASE_HEALTH = DEMO_DATABASE_HEALTH ?? _demoDatabaseHealth();
  return DEMO_DATABASE_HEALTH;
}

function _mockAcceptDatabaseSize(key: string): any {
  const health = _mockDatabaseHealth();
  const item = health.items.find((i: any) => i.key === key);
  if (!item) return { key, accepted_from: null };
  item.shrunk = false;
  item.shrink_percent = null;
  item.baseline_bytes = null;
  item.issues = item.issues.filter((issue: string) => !issue.startsWith('Latest dump is'));
  item.trend = item.trend.map((p: any) => ({ ...p, shrunk: false }));
  if (item.status === 'warning' && item.issues.length === 0) item.status = 'ok';
  return { key, accepted_from: item.last_success_at };
}

const DEMO_ACTIVITY = {
  activities: [
    { id: '1', type: 'backup_complete', action: 'backup_completed', message: 'Daily Full Backup completed successfully', timestamp: new Date(Date.now() - 720000).toISOString(), severity: 'success', details: { duration_seconds: 342, databases: 6, size_bytes: 12884901888 } },
    { id: '2', type: 'snapshot_created', action: 'snapshot_created', message: 'Snapshot created on Backblaze B2', timestamp: new Date(Date.now() - 740000).toISOString(), severity: 'info', details: { target: 'Backblaze B2 — Primary', snapshot_id: 'abc123' } },
    { id: '3', type: 'db_dump', action: 'db_dumped', message: 'Dumped 6 databases (11.2 GB total)', timestamp: new Date(Date.now() - 760000).toISOString(), severity: 'info', details: { count: 6 } },
    { id: '4', type: 'discovery', action: 'discovery_completed', message: 'Discovered 14 containers, 6 databases', timestamp: new Date(Date.now() - 780000).toISOString(), severity: 'info', details: { containers: 14, databases: 6 } },
    { id: '5', type: 'retention', action: 'retention_pruned', message: 'Pruned 3 old snapshots per retention policy', timestamp: new Date(Date.now() - 86400000).toISOString(), severity: 'info', details: { pruned: 3 } },
    { id: '6', type: 'backup_complete', action: 'backup_completed', message: 'Hourly DB Snapshots completed', timestamp: new Date(Date.now() - 3600000).toISOString(), severity: 'success', details: { duration_seconds: 45 } },
    { id: '7', type: 'target_check', action: 'target_checked', message: 'All storage targets healthy', timestamp: new Date(Date.now() - 7200000).toISOString(), severity: 'info', details: {} },
    { id: '8', type: 'notification', action: 'notification_sent', message: 'Backup summary sent to Discord', timestamp: new Date(Date.now() - 720000).toISOString(), severity: 'info', details: { channel: 'Discord' } },
  ],
  total: 8,
};

const DEMO_STORAGE = {
  targets: [
    { id: 'target-b2-main', name: 'Backblaze B2 — Primary', used_bytes: 12884901888, total_bytes: 107374182400, snapshot_count: 35 },
    { id: 'target-sftp-nas', name: 'SFTP — TrueNAS', used_bytes: 8589934592, total_bytes: 53687091200, snapshot_count: 12 },
  ],
  total_used_bytes: 21474836480,
  total_snapshots: 47,
};

const DEMO_SNAPSHOTS = {
  snapshots: [
    { id: 'abc12345', full_id: 'abc12345' + '0'.repeat(56), target_id: 'target-b2-main', time: new Date(Date.now() - 720000).toISOString(), hostname: 'tower', paths: ['/config/dumps', '/mnt/user/appdata', '/mnt/user/domains'], tags: ['job:job-full'], size_bytes: 2147483648 },
    { id: 'def67890', full_id: 'def67890' + '0'.repeat(56), target_id: 'target-b2-main', time: new Date(Date.now() - 86400000).toISOString(), hostname: 'tower', paths: ['/config/dumps', '/mnt/user/appdata', '/mnt/user/domains'], tags: ['job:job-full'], size_bytes: 1073741824 },
    { id: '0a1b2c3d', full_id: '0a1b2c3d' + '0'.repeat(56), target_id: 'target-sftp-nas', time: new Date(Date.now() - 172800000).toISOString(), hostname: 'tower', paths: ['/config/dumps', '/mnt/user/appdata'], tags: ['job:job-db-dumps'], size_bytes: 2147483648 },
  ],
};

const DEMO_CONTAINERS = {
  containers: [
    { name: 'immich-server', image: 'ghcr.io/immich-app/immich-server:release', status: 'running', has_database: false },
    { name: 'immich-postgres', image: 'tensorchord/pgvecto-rs:pg14-v0.2.0', status: 'running', has_database: true, db_engine: 'postgres' },
    { name: 'vaultwarden', image: 'vaultwarden/server:latest', status: 'running', has_database: false },
    { name: 'vaultwarden-db', image: 'postgres:16-alpine', status: 'running', has_database: true, db_engine: 'postgres' },
    { name: 'paperless-ngx', image: 'ghcr.io/paperless-ngx/paperless-ngx:latest', status: 'running', has_database: false },
    { name: 'paperless-db', image: 'postgres:16-alpine', status: 'running', has_database: true, db_engine: 'postgres' },
    { name: 'nextcloud', image: 'nextcloud:latest', status: 'running', has_database: false },
    { name: 'nextcloud-mariadb', image: 'mariadb:11', status: 'running', has_database: true, db_engine: 'mariadb' },
    { name: 'authelia', image: 'authelia/authelia:latest', status: 'running', has_database: false },
    { name: 'authelia-redis', image: 'redis:7-alpine', status: 'running', has_database: true, db_engine: 'redis' },
    { name: 'home-assistant', image: 'ghcr.io/home-assistant/home-assistant:stable', status: 'running', has_database: false },
    { name: 'home-assistant-influx', image: 'influxdb:2.7', status: 'running', has_database: true, db_engine: 'influxdb' },
    { name: 'plex', image: 'plexinc/pms-docker:latest', status: 'running', has_database: false },
    { name: 'sonarr', image: 'lscr.io/linuxserver/sonarr:latest', status: 'running', has_database: false },
  ],
};

const DEMO_SETTINGS = {
  backup_timeout_minutes: 60,
  encryption_password_set: true,
  api_key_set: true,
  server_name: 'tower',
  timezone: 'UTC',
  server_timezone: 'America/New_York',
  retention_days: 30,
  keep_daily: 7,
  keep_weekly: 4,
  keep_monthly: 6,
  log_level: 'INFO',
  heartbeat_url: '',
  stale_backup_hours: 0,
  dump_compression: 'none',
  restore_drill_enabled: true,
  restore_drill_schedule: '0 7 * * 0',
  restore_drill_max_databases: 3,
  restore_drill_max_dump_mb: 2048,
  dump_shrink_alert_percent: 50,
  dump_shrink_min_mb: 1,
  recovery_kit_confirmed_at: null as string | null,
  schedule: '0 3 * * *',
  retention: { keep_daily: 7, keep_weekly: 4, keep_monthly: 6 },
  notifications_enabled: true,
  flash_backup_enabled: true,
  auto_discovery: true,
  discovery_interval_minutes: 60,
};

const DEMO_CHANNELS = {
  channels: [
    { id: 'ch-discord', type: 'discord', name: 'Homelab Alerts', enabled: true, events: ['backup.failed', 'backup.partial', 'backup.stale', 'drill.failed', 'target.error'], webhook_url: 'https://discord.com/api/webhooks/...', last_sent: new Date(Date.now() - 720000).toISOString() },
  ],
};

const DEMO_DRILLS = {
  items: [
    {
      ...DEMO_LAST_DRILL,
      trigger: 'scheduled',
      target_id: 'target-b2-main',
      target_name: 'Backblaze B2 — Primary',
      snapshot_id: 'abc12345',
      duration_seconds: 184,
      error_message: null as string | null,
    },
    {
      id: 'drill-demo-0',
      trigger: 'manual',
      status: 'failed',
      target_id: 'target-b2-main',
      target_name: 'Backblaze B2 — Primary',
      snapshot_id: 'def67890',
      started_at: new Date(Date.now() - 9 * 86400000).toISOString(),
      completed_at: new Date(Date.now() - 9 * 86400000 + 212000).toISOString(),
      duration_seconds: 212,
      databases_tested: 3,
      databases_passed: 2,
      databases_failed: 1,
      error_message: '1 of 3 databases failed to restore' as string | null,
    },
  ],
  total: 2,
};

const DEMO_DRILL_RESULTS: Record<string, any[]> = {
  'drill-demo-1': [
    { container_name: 'immich-postgres', db_type: 'postgres', db_name: 'immich', dump_file: 'immich-postgres_immich_20261020.sql', dump_size_bytes: 214748364, status: 'passed', detail: 'Restored into postgres:14 — 42 tables', duration_seconds: 96.4 },
    { container_name: 'vaultwarden-db', db_type: 'postgres', db_name: 'vaultwarden', dump_file: 'vaultwarden-db_vaultwarden_20261020.sql', dump_size_bytes: 5242880, status: 'passed', detail: 'Restored into postgres:16-alpine — 31 tables', duration_seconds: 12.1 },
    { container_name: 'nextcloud-mariadb', db_type: 'mariadb', db_name: 'nextcloud', dump_file: 'nextcloud-mariadb_nextcloud_20261020.sql', dump_size_bytes: 104857600, status: 'passed', detail: 'Restored into mariadb:11 — 108 tables', duration_seconds: 63.0 },
  ],
  'drill-demo-0': [
    { container_name: 'immich-postgres', db_type: 'postgres', db_name: 'immich', dump_file: 'immich-postgres_immich_20261013.sql', dump_size_bytes: 209715200, status: 'passed', detail: 'Restored into postgres:14 — 42 tables', duration_seconds: 94.2 },
    { container_name: 'paperless-db', db_type: 'postgres', db_name: 'paperless', dump_file: 'paperless-db_paperless_20261013.sql', dump_size_bytes: 1048576, status: 'failed', detail: 'psql: ERROR: relation "documents_document" does not exist', duration_seconds: 8.7 },
    { container_name: 'vaultwarden-db', db_type: 'postgres', db_name: 'vaultwarden', dump_file: 'vaultwarden-db_vaultwarden_20261013.sql', dump_size_bytes: 5242880, status: 'passed', detail: 'Restored into postgres:16-alpine — 31 tables', duration_seconds: 11.8 },
  ],
};

// ── Guided database restore (demo) ──
const GUIDED_LOAD_STEPS: Array<[string, string]> = [
  ['check_container', 'Check the database container'],
  ['locate_dump', 'Find the dump in the snapshot'],
  ['restore_dump', 'Restore the dump from the repository'],
  ['verify_dump', 'Check the dump is complete'],
  ['safety_dump', 'Take a safety dump of the current database'],
  ['stop_apps', 'Stop the apps that use the database'],
  ['load', 'Load the dump into the database'],
  ['verify', 'Check the restored database'],
  ['start_apps', 'Start the apps again'],
];
const GUIDED_MANUAL_STEPS: Array<[string, string]> = [
  ['locate_dump', 'Find the dump in the snapshot'],
  ['restore_dump', 'Restore the dump from the repository'],
  ['verify_dump', 'Check the dump is complete'],
  ['safety_dump', 'Take a safety dump of the current database'],
  ['instructions', 'Swap the file in by hand'],
];
const GUIDED_REDIS_STEPS: Array<[string, string]> = [['check_container', 'Check the database container'], ...GUIDED_MANUAL_STEPS];
const GUIDED_DURATION_MS = 6000;
// Demo-only extra: a MongoDB server without MONGO_INITDB_DATABASE (discovered as "admin": the whole server).
const DEMO_GUIDED_EXTRA = [{ container_name: 'unifi-db', db_type: 'mongodb', db_name: 'admin', host_path: null }];

const DEMO_GUIDED_DEPENDENTS: Record<string, string[]> = {
  'immich-postgres': ['immich-server'],
  'vaultwarden-db': ['vaultwarden'],
  'paperless-db': ['paperless-ngx'],
  'nextcloud-mariadb': ['nextcloud'],
  'unifi-db': ['unifi-network-application'],
  'authelia-redis': ['authelia'],
};

function _guidedMethod(dbType: string): 'load' | 'manual' | 'unsupported' {
  if (dbType === 'postgres' || dbType === 'mariadb' || dbType === 'mysql' || dbType === 'mongodb') return 'load';
  if (dbType === 'sqlite' || dbType === 'redis') return 'manual';
  return 'unsupported';
}

/** Same as restore_scope() in services/guided_restore.py. */
function _guidedScope(dbType: string, dbName: string): string | null {
  if (dbType === 'mongodb' && dbName === 'admin') return 'every database on the server except admin, config and local';
  if (dbType === 'redis') return 'the whole Redis data set (every logical database)';
  return null;
}

function _guidedSteps(method: string, dbType: string): Array<[string, string]> {
  if (method !== 'manual') return GUIDED_LOAD_STEPS;
  return dbType === 'redis' ? GUIDED_REDIS_STEPS : GUIDED_MANUAL_STEPS;
}

function _guidedExt(dbType: string): string {
  if (dbType === 'sqlite') return 'sqlite3';
  if (dbType === 'mongodb') return 'archive';
  if (dbType === 'redis') return 'rdb';
  return 'sql';
}

function _guidedDetail(dbType: string): string | null {
  if (dbType === 'mongodb') {
    return 'MongoDB 8.0.4, logged in as root; every database except admin, config and local is replaced (now on the server: ace, ace_stat); users and roles are kept as they are';
  }
  if (dbType === 'redis') return 'Redis 7.4.1; data file /mnt/user/appdata/authelia-redis/dump.rdb; append-only file on (appendonlydir), rebuilt from the restored data';
  if (dbType === 'sqlite') return null;
  return 'psql connects as postgres; 3 open session(s) will be disconnected';
}

function _guidedDependents(container: string) {
  return (DEMO_GUIDED_DEPENDENTS[container] || []).map((name) => ({ name, status: 'running', reason: 'uses this database' }));
}

function _guidedOptions(): any {
  return {
    databases: [...DEMO_DATABASES.databases, ...DEMO_GUIDED_EXTRA].map((d) => {
      const method = _guidedMethod(d.db_type);
      return {
        container_name: d.container_name,
        db_type: d.db_type,
        db_name: d.db_name,
        host_path: d.host_path,
        container_status: 'running',
        method,
        reason: method === 'unsupported' ? `Guided restore does not support ${d.db_type}.` : null,
        scope: _guidedScope(d.db_type, d.db_name),
        dependents: _guidedDependents(d.container_name),
      };
    }),
  };
}

function _guidedDumpFile(container: string, db: string, dbType: string): string {
  return `${container}_${db}-1a2b3c4d_20261109_030000.${_guidedExt(dbType)}`;
}

function _mockGuidedPreview(data: any): any {
  const method = _guidedMethod(data?.db_type);
  const steps = _guidedSteps(method, data?.db_type);
  const snap = DEMO_SNAPSHOTS.snapshots.find((s) => s.id === data?.snapshot_id) || DEMO_SNAPSHOTS.snapshots[0];
  const target = DEMO_TARGETS.targets.find((t) => t.id === snap.target_id);
  const dependents = _guidedDependents(data?.container_name);
  return {
    method,
    database: {
      container_name: data?.container_name,
      db_type: data?.db_type,
      db_name: data?.db_name,
      host_path: data?.host_path ?? null,
      container_detail: _guidedDetail(data?.db_type),
      scope: _guidedScope(data?.db_type, data?.db_name),
    },
    snapshot: { id: snap.id, full_id: snap.full_id, time: snap.time, target_id: snap.target_id, target_name: target?.name || snap.target_id },
    dump: { file: _guidedDumpFile(data?.container_name, data?.db_name, data?.db_type), size_bytes: 214748364, created_at: snap.time, source: 'manifest' },
    dependents,
    confirm_phrase: method === 'load' ? data?.db_name : null,
    steps: steps.map(([key, label]) => ({ key, label })),
    blockers: [] as string[],
    warnings: dependents.length
      ? ["Apps that use this database are running. Stop them during the restore (selected below) so they don't write to the database while it is replaced or run migrations against a half-loaded one."]
      : [],
    safety_dump_retention_days: 14,
  };
}

const DEMO_GUIDED_RESTORES: Record<string, any> = {};
const DEMO_GUIDED_ORDER: string[] = [];

function _guidedRecord(kind: 'restore' | 'undo', data: any, parent?: any): any {
  const id = `demo${Date.now().toString(16)}${Math.random().toString(16).slice(2, 10)}`;
  const method = _guidedMethod(data.db_type);
  const steps = _guidedSteps(method, data.db_type);
  const record = {
    id,
    kind,
    parent_id: parent?.id ?? null,
    status: 'running',
    phase: steps[0][0],
    method,
    container_name: data.container_name,
    db_type: data.db_type,
    db_name: data.db_name,
    host_path: data.host_path ?? null,
    scope: _guidedScope(data.db_type, data.db_name),
    target_id: kind === 'undo' ? null : data.target_id,
    target_name: kind === 'undo' ? null : DEMO_TARGETS.targets.find((t) => t.id === data.target_id)?.name ?? null,
    snapshot_id: kind === 'undo' ? null : data.snapshot_id,
    dump_file: _guidedDumpFile(data.container_name, data.db_name, data.db_type),
    dump_size_bytes: 214748364,
    safety_dump: null as any,
    database_changed: null as boolean | null,
    stop_containers: data.stop_containers || [],
    stopped_containers: [] as string[],
    steps: (kind === 'undo' ? steps.filter(([k]) => k !== 'locate_dump' && k !== 'restore_dump') : steps).map(([key, label]) => ({ key, label, status: 'pending', detail: null as string | null })),
    instructions: [] as Array<{ text: string; command: string | null }>,
    warnings: [] as string[],
    progress: null as { bytes_done: number; bytes_total: number } | null,
    error_message: null as string | null,
    started_at: new Date().toISOString(),
    completed_at: null as string | null,
    duration_seconds: null as number | null,
    can_undo: false,
  };
  DEMO_GUIDED_RESTORES[id] = record;
  DEMO_GUIDED_ORDER.unshift(id);
  return record;
}

function _guidedAdvance(record: any): any {
  if (record.status !== 'running') return record;
  const elapsed = Date.now() - new Date(record.started_at).getTime();
  const fraction = Math.min(1, elapsed / GUIDED_DURATION_MS);
  const doneCount = Math.floor(fraction * record.steps.length);
  record.steps.forEach((step: any, i: number) => {
    if (i < doneCount) {
      step.status = step.key === 'stop_apps' && !record.stop_containers.length ? 'skipped' : 'done';
      if (step.key === 'start_apps' && !record.stop_containers.length) step.status = 'skipped';
      step.detail = step.detail || (step.status === 'done' ? 'ok (demo)' : 'none selected');
    } else if (i === doneCount && fraction < 1) {
      step.status = 'running';
      record.phase = step.key;
    }
  });
  const loadIndex = record.steps.findIndex((s: any) => s.key === 'load');
  record.progress = record.phase === 'load' && loadIndex >= 0
    ? { bytes_done: Math.round(214748364 * Math.min(1, (fraction * record.steps.length - loadIndex))), bytes_total: 214748364 }
    : null;
  if (fraction >= 1) {
    record.phase = null;
    record.progress = null;
    record.completed_at = new Date().toISOString();
    record.duration_seconds = Math.round(GUIDED_DURATION_MS / 1000);
    record.stopped_containers = [...record.stop_containers];
    const safetyPath = `/config/restores/guided-${record.id}/safety/${record.container_name}_${record.db_name}-9f8e7d6c_20261109_120000.${_guidedExt(record.db_type)}`;
    record.safety_dump = { file: safetyPath.split('/').pop(), path: safetyPath, size_bytes: 209715200, available: true };
    if (record.method === 'manual' && record.db_type === 'redis') {
      record.status = 'action_required';
      const dir = `/mnt/user/appdata/${record.container_name}`;
      const restored = `/mnt/user/appdata/arkive/restores/guided-${record.id}/restored/${record.dump_file}`;
      const safety = `/mnt/user/appdata/arkive/restores/guided-${record.id}/safety/${safetyPath.split('/').pop()}`;
      record.instructions = [
        { text: `Stop the ${record.container_name} container. Redis writes its data file as it shuts down, so the file can only be replaced once it has stopped:`, command: `docker stop ${record.container_name}` },
        { text: 'Keep a copy of the current data file next to it:', command: `if [ -e ${dir}/dump.rdb ]; then cp -a ${dir}/dump.rdb ${dir}/dump.rdb".before-restore-$(date +%Y%m%d-%H%M%S)"; fi` },
        { text: 'Redis has the append-only file turned on and loads it instead of the data file, so move the current append-only folder aside:', command: `if [ -e ${dir}/appendonlydir ]; then mv ${dir}/appendonlydir ${dir}/appendonlydir".before-restore-$(date +%Y%m%d-%H%M%S)"; fi` },
        { text: 'Copy the restored data file over the current one:', command: `cp ${restored} ${dir}/dump.rdb` },
        { text: 'Create a new append-only folder that starts from the restored data:', command: `mkdir ${dir}/appendonlydir && cp ${restored} ${dir}/appendonlydir/appendonly.aof.1.base.rdb && printf 'file %s seq 1 type b\\n' appendonly.aof.1.base.rdb > ${dir}/appendonlydir/appendonly.aof.manifest` },
        { text: 'Give the files back to the user Redis runs as:', command: `chown -R 999:1000 ${dir}/dump.rdb ${dir}/appendonlydir` },
        { text: `Start the ${record.container_name} container again:`, command: `docker start ${record.container_name}` },
        { text: `Check that the keys are back. If Redis does not start, docker logs ${record.container_name} says why, and the copies ending in .before-restore-<date>-<time> hold what was there before:`, command: `docker exec ${record.container_name} redis-cli INFO keyspace` },
        { text: `Arkive also saved the data as it was just before this restore. To go back, run the same steps again with this file in place of ${restored}:`, command: safety },
      ];
    } else if (record.method === 'manual') {
      record.status = 'action_required';
      const live = record.host_path || '/mnt/user/appdata/app/app.db';
      const restored = `/mnt/user/appdata/arkive/restores/guided-${record.id}/restored/${record.dump_file}`;
      record.instructions = [
        { text: `Stop the ${record.container_name} container (Docker tab, or run this on the server):`, command: `docker stop ${record.container_name}` },
        { text: 'Keep a copy of the current database files next to them:', command: `for f in ${live} ${live}-wal ${live}-shm; do [ -e "$f" ] && cp -a "$f" "$f.before-restore-20261109"; done` },
        { text: 'Remove the current write-ahead log files. They belong to the current database and would corrupt the restored one if left in place:', command: `rm -f ${live}-wal ${live}-shm` },
        { text: 'Copy the restored database over the current one (the file keeps its owner and permissions):', command: `cp ${restored} ${live}` },
        { text: `Start the ${record.container_name} container again:`, command: `docker start ${record.container_name}` },
      ];
    } else {
      record.status = 'completed';
      record.database_changed = true;
      record.can_undo = true;
    }
  }
  return record;
}

function _mockGuidedHistory(): any {
  const items = DEMO_GUIDED_ORDER.map((id) => _guidedAdvance(DEMO_GUIDED_RESTORES[id]));
  return { items, total: items.length };
}

function _mockGuidedGet(id: string): any {
  const record = DEMO_GUIDED_RESTORES[id];
  if (!record) throw new Error('Restore not found');
  return _guidedAdvance(record);
}

function _mockGuidedStart(data: any): any {
  const record = _guidedRecord('restore', data || {});
  return { id: record.id, status: 'running' };
}

function _mockGuidedUndo(id: string, data: any): any {
  const parent = DEMO_GUIDED_RESTORES[id];
  if (!parent) throw new Error('Restore not found');
  const record = _guidedRecord('undo', { ...parent, stop_containers: data?.stop_containers ?? parent.stop_containers }, parent);
  return { id: record.id, status: 'running' };
}


function _mockDrillDetail(id: string): any {
  const drill = DEMO_DRILLS.items.find(d => d.id === id) || DEMO_DRILLS.items[0];
  return { ...drill, results: DEMO_DRILL_RESULTS[drill.id] ?? [] };
}

/** Demo "finish protecting this server" checklist, derived from the other demo data. */
let DEMO_CHECKLIST_DISMISSED_AT: string | null = null;

function _mockSetupChecklist(): any {
  const drill = DEMO_STATUS.last_drill;
  const offsite = DEMO_TARGETS.targets.filter(t => t.type !== 'local' && t.enabled);
  const channels = DEMO_CHANNELS.channels.filter(c => c.enabled);
  const step = (id: string, done: boolean, detail: string | null, completedAt: string | null, extra = {}) => ({
    id,
    state: done ? 'done' : 'todo',
    done,
    detail,
    completed_at: done ? completedAt : null,
    ...extra,
  });
  const steps = [
    step('first_backup', DEMO_STATUS.last_backup_status === 'success', null, DEMO_STATUS.last_backup.completed_at),
    step(
      'restore_test',
      drill?.status === 'passed',
      drill ? `${drill.databases_passed} of ${drill.databases_tested} databases restored in the last drill` : null,
      drill?.completed_at ?? null,
      { method: 'drill' },
    ),
    step('offsite_target', offsite.length > 0, offsite.map(t => t.name).join(', ') || null, null),
    step('notifications', channels.length > 0, channels.map(c => c.name).join(', ') || null, null),
    step('recovery_kit', DEMO_STATUS.recovery_kit_confirmed, null, DEMO_SETTINGS.recovery_kit_confirmed_at),
  ];
  const completed = steps.filter(s => s.done).length;
  return {
    complete: completed === steps.length,
    completed_count: completed,
    total: steps.length,
    dismissed: DEMO_CHECKLIST_DISMISSED_AT !== null,
    dismissed_at: DEMO_CHECKLIST_DISMISSED_AT,
    steps,
  };
}

function _mockDismissSetupChecklist(): any {
  const checklist = _mockSetupChecklist();
  // The real API answers 409 until every step is done; demo mode just leaves it visible.
  if (checklist.complete && !checklist.dismissed) DEMO_CHECKLIST_DISMISSED_AT = new Date().toISOString();
  return _mockSetupChecklist();
}

function _mockRecoveryKit(): any {
  const generatedAt = new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
  const targets = [
    { id: 'target-b2-main', name: 'Backblaze B2 — Primary', type: 'b2', repository: 'b2:arkive-tower-backups:arkive', host_path: null, details: { bucket: 'arkive-tower-backups' } },
    { id: 'target-local-usb', name: 'Local — USB disk', type: 'local', repository: '/backups/arkive', host_path: '/mnt/disks/usb-backup/arkive', details: { path: '/backups/arkive' } },
  ];
  const instructions = [
    'Install restic (https://restic.net) on any machine.',
    'Export RESTIC_PASSWORD with the encryption password below.',
    'For each repository, run: restic -r <repository> snapshots',
    'Restore with: restic -r <repository> restore latest --target /restore',
    'Database dumps are inside the snapshot under /config/dumps; load them with the database\'s own client.',
  ];
  const password = 'demo-password-not-real';
  const keyfile = 'demo-keyfile-not-real';
  const text = [
    'ARKIVE RECOVERY KIT',
    `Generated: ${generatedAt}`,
    'Server: tower',
    'Arkive version: 0.7.8 (demo)',
    '',
    'KEEP THIS FILE SECRET. Anyone with it can read your backups.',
    '',
    `Encryption password: ${password}`,
    `Config keyfile: ${keyfile}`,
    '',
    'Repositories:',
    ...targets.map(t => `  - ${t.name} (${t.type}): ${t.repository}${t.host_path ? ` [host path: ${t.host_path}]` : ''}`),
    '',
    'How to restore:',
    ...instructions.map((step, i) => `  ${i + 1}. ${step}`),
    '',
  ].join('\n');
  return {
    generated_at: generatedAt,
    server_name: 'tower',
    arkive_version: '0.7.8',
    encryption_password: password,
    config_keyfile: keyfile,
    targets,
    instructions,
    text,
  };
}

const DEMO_DIRECTORIES = {
  directories: [
    { id: 'dir-appdata', label: 'Appdata', exclude_patterns: ['*.log', 'cache/'], path: '/mnt/user/appdata', enabled: true, size_bytes: 53687091200, last_scan: new Date(Date.now() - 3600000).toISOString() },
    { id: 'dir-domains', label: 'VMs', exclude_patterns: [], path: '/mnt/user/domains', enabled: true, size_bytes: 10737418240, last_scan: new Date(Date.now() - 3600000).toISOString() },
  ],
};

const DEMO_DIR_SUGGESTIONS = [
  { path: '/mnt/user/system', priority: 'critical', size_bytes: 1073741824, file_count: 342, reason: 'System configuration' },
  { path: '/mnt/user/docker', priority: 'recommended', size_bytes: 5368709120, file_count: 1204, reason: 'Docker persistent data' },
  { path: '/mnt/user/domains', priority: 'recommended', size_bytes: 10737418240, file_count: 87, reason: 'Virtual machine configs' },
  { path: '/mnt/user/photos', priority: 'optional', size_bytes: 107374182400, file_count: 24000, reason: 'Personal photos (irreplaceable)' },
];

// Same shape as GET /api/logs (backend/app/api/logs.py): parsed JSON log
// lines, newest first, under `items` with `logs` as an alias.
const DEMO_LOG_ITEMS = ([
  ['2026-02-26T03:00:00Z', 'INFO', 'orchestrator', 'Starting daily backup run...'],
  ['2026-02-26T03:00:01Z', 'INFO', 'discovery', 'Discovery: scanning Docker socket...'],
  ['2026-02-26T03:00:02Z', 'INFO', 'discovery', 'Found 14 containers, 6 databases'],
  ['2026-02-26T03:00:03Z', 'INFO', 'db_dumper', 'Dumping postgres: immich (2.0 GB)'],
  ['2026-02-26T03:00:45Z', 'INFO', 'db_dumper', 'Dumping postgres: vaultwarden (50 MB)'],
  ['2026-02-26T03:00:50Z', 'INFO', 'db_dumper', 'Dumping postgres: paperless (1.0 GB)'],
  ['2026-02-26T03:01:20Z', 'INFO', 'db_dumper', 'Dumping mariadb: nextcloud (3.0 GB)'],
  ['2026-02-26T03:02:00Z', 'INFO', 'db_dumper', 'Dumping redis: authelia (10 MB)'],
  ['2026-02-26T03:02:05Z', 'INFO', 'db_dumper', 'Dumping influxdb: homeassistant (5.0 GB)'],
  ['2026-02-26T03:03:30Z', 'INFO', 'backup_engine', 'Creating restic snapshot...'],
  ['2026-02-26T03:04:00Z', 'INFO', 'backup_engine', 'Snapshot created: abc123def'],
  ['2026-02-26T03:04:01Z', 'INFO', 'backup_engine', 'Syncing to Backblaze B2...'],
  ['2026-02-26T03:04:30Z', 'WARNING', 'backup_engine', 'B2 upload slow: retrying part 14 of 96'],
  ['2026-02-26T03:05:42Z', 'INFO', 'orchestrator', 'Backup complete. Duration: 5m42s. Size: 12.0 GB'],
  ['2026-02-26T03:05:43Z', 'INFO', 'notifier', 'Notification sent to Discord'],
  ['2026-02-26T03:05:44Z', 'INFO', 'backup_engine', 'Retention: pruned 2 old snapshots'],
] as const)
  .map(([timestamp, level, component, message]) => ({
    timestamp,
    level,
    run_id: 'run-demo-1',
    component: `app.services.${component}`,
    message,
  }))
  .reverse();

const DEMO_LOGS = {
  items: DEMO_LOG_ITEMS,
  logs: DEMO_LOG_ITEMS,
  total: DEMO_LOG_ITEMS.length,
  limit: 500,
  offset: 0,
  has_more: false,
  truncated: false,
};

// Simulate a short delay
const delay = (ms: number = 200) => new Promise(r => setTimeout(r, ms));

function _stripQuery(path: string): string {
  return path.split('?')[0];
}

async function _mockGet(path: string): Promise<any> {
  const clean = _stripQuery(path);

  if (clean === '/status') return DEMO_STATUS;
  if (clean === '/jobs') return DEMO_JOBS;
  if (clean.startsWith('/jobs/')) {
    const parts = clean.split('/').filter(Boolean);
    if (parts[1] === 'runs' && parts[2] && parts[3] === 'logs') return { items: [], total: 0, run_id: parts[2] };
    if (parts[1] === 'runs' && parts[2]) return { ...DEMO_RUN_DETAIL, id: parts[2] };
    if (parts[1] === 'runs') {
      // The progress panel asks for running runs; demo mode has none.
      return path.includes('status=running') ? { items: [], runs: [], total: 0 } : DEMO_RUNS;
    }
    if (parts[2] === 'runs' || parts[2] === 'history') return DEMO_RUNS;
    if (parts[1]) return DEMO_JOBS.jobs.find(j => j.id === parts[1]) || DEMO_JOBS.jobs[0];
  }
  if (clean === '/targets') return DEMO_TARGETS;
  if (clean.startsWith('/targets/')) {
    const id = clean.split('/')[2];
    return DEMO_TARGETS.targets.find(t => t.id === id) || DEMO_TARGETS.targets[0];
  }
  if (clean === '/databases') return DEMO_DATABASES;
  if (clean === '/databases/health') return _mockDatabaseHealth();
  if (clean === '/notifications') return DEMO_CHANNELS;
  if (clean === '/notifications/events') return fallbackEventCatalog();
  if (clean === '/drills') return DEMO_DRILLS;
  if (clean === '/restore/database/options') return _guidedOptions();
  if (clean === '/restore/database') return _mockGuidedHistory();
  if (clean.startsWith('/restore/database/')) return _mockGuidedGet(decodeURIComponent(clean.split('/')[3] ?? ''));
  if (clean.startsWith('/drills/')) return _mockDrillDetail(decodeURIComponent(clean.split('/')[2] ?? ''));
  if (clean === '/settings') return DEMO_SETTINGS;
  if (clean === '/setup-checklist') return _mockSetupChecklist();
  if (clean === '/activity') return DEMO_ACTIVITY;
  if (clean === '/storage') return DEMO_STORAGE;
  if (clean.startsWith('/snapshots')) return DEMO_SNAPSHOTS;
  if (clean === '/discover/containers') return DEMO_CONTAINERS;
  if (clean === '/directories') return DEMO_DIRECTORIES;
  if (clean === '/logs') return DEMO_LOGS;
  if (clean === '/verification') return {
    runs: [{
      id: 'vr-001',
      target_id: 'target-b2-main',
      started_at: new Date(Date.now() - 3600000).toISOString(),
      completed_at: new Date(Date.now() - 3540000).toISOString(),
      status: 'passed',
      files_checked: 847,
      files_passed: 847,
      databases_checked: 6,
      databases_passed: 6,
      trust_score: 94,
      error_message: null,
    }],
    trust_score: 94,
    last_verified_at: new Date(Date.now() - 3600000).toISOString(),
  };

  return {};
}

async function _mockPost(path: string, data?: any): Promise<any> {
  const clean = _stripQuery(path);

  if (clean === '/auth/login') return { setup_required: false, authenticated: true, setup_completed_at: new Date().toISOString() };
  if (clean === '/auth/logout') return { authenticated: false, message: 'Logged out' };
  if (clean === '/auth/setup') return { api_key: 'demo-api-key-12345', target_created: true, target_errors: [] };
  if (clean === '/auth/rotate-key') return { api_key: 'demo-new-key-67890' };
  if (clean === '/jobs') return { ...data, id: `job-new-${Date.now()}` };
  if (clean === '/drills/run') return { drill_id: `drill-demo-${Date.now()}`, status: 'running' };
  if (clean === '/databases/health/accept-size') return _mockAcceptDatabaseSize(String(data?.key ?? ''));
  if (clean === '/settings/recovery-kit') return _mockRecoveryKit();
  if (clean === '/setup-checklist/dismiss') return _mockDismissSetupChecklist();
  if (clean === '/settings/recovery-kit/confirm') {
    const confirmedAt = new Date().toISOString();
    DEMO_SETTINGS.recovery_kit_confirmed_at = confirmedAt;
    DEMO_STATUS.recovery_kit_confirmed = true;
    return { confirmed_at: confirmedAt };
  }
  if (clean === '/settings/heartbeat/test') {
    return (data?.url || DEMO_SETTINGS.heartbeat_url)
      ? { ok: true, status_code: 200, error: null }
      : { ok: false, status_code: null, error: 'No heartbeat URL configured' };
  }
  if (clean.endsWith('/run')) return { run_id: `run-demo-${Date.now()}` };
  if (clean === '/targets') return { ...data, id: `target-new-${Date.now()}` };
  if (clean.startsWith('/notifications/') && clean.endsWith('/test')) return { status: 'ok' };
  if (clean.endsWith('/test')) return { success: true, message: 'Connection OK (demo)', tested_at: new Date().toISOString() };
  if (clean === '/restore') return _mockRestore(data);
  if (clean === '/restore/database/preview') return _mockGuidedPreview(data);
  if (clean === '/restore/database') return _mockGuidedStart(data);
  if (clean.startsWith('/restore/database/') && clean.endsWith('/undo')) return _mockGuidedUndo(decodeURIComponent(clean.split('/')[3] ?? ''), data);
  if (clean === '/discover/scan') return DEMO_CONTAINERS;
  if (clean === '/directories/scan') return { ...DEMO_DIRECTORIES, suggestions: DEMO_DIR_SUGGESTIONS, platform: 'unraid' };
  if (clean === '/directories') return { ...data, id: `dir-new-${Date.now()}` };
  if (clean === '/verification/run') return { run_id: `vr-demo-${Date.now()}`, status: 'started' };

  return { success: true };
}

function _mockRestore(data?: any): any {
  if (data?.dry_run) {
    return {
      restore_id: `restore-${Date.now()}`,
      status: 'dry_run',
      snapshot_id: data?.snapshot_id,
      message: 'Dry run: 3 entries would be restored',
      entries: [{ name: 'appdata', type: 'dir' }, { name: 'domains', type: 'dir' }, { name: 'dumps', type: 'dir' }],
      dry_run: true,
    };
  }
  return { restore_id: `restore-${Date.now()}`, status: 'success', snapshot_id: data?.snapshot_id, message: '' };
}

async function _mockPut(path: string, data?: any): Promise<any> {
  if (_stripQuery(path) === '/settings' && data && typeof data === 'object') {
    const values = data.settings && typeof data.settings === 'object' ? data.settings : data;
    _applyDemoSettings(values);
  }
  return data ?? { success: true };
}

/** Keep demo-mode settings edits visible after a reload of the page data. */
function _applyDemoSettings(values: Record<string, unknown>): void {
  const target = DEMO_SETTINGS as Record<string, unknown>;
  for (const [key, raw] of Object.entries(values)) {
    if (!(key in target)) continue;
    const current = target[key];
    if (typeof current === 'number') {
      const n = Number(raw);
      if (Number.isFinite(n)) target[key] = n;
    } else if (typeof current === 'boolean') {
      target[key] = raw === true || raw === 'true';
    } else {
      target[key] = raw == null ? '' : String(raw);
    }
  }
}

async function _mockDelete(_path: string): Promise<any> {
  return { success: true };
}

export const mockApi = {
  get: async (path: string) => { await delay(); return _mockGet(path); },
  post: async (path: string, data?: any) => { await delay(); return _mockPost(path, data); },
  put: async (path: string, data?: any) => { await delay(); return _mockPut(path, data); },
  delete: async (path: string) => { await delay(); return _mockDelete(path); },

  getStatus: async () => { await delay(); return DEMO_STATUS; },
  getSession: async () => { await delay(); return { setup_required: false, authenticated: true, setup_completed_at: new Date().toISOString() }; },
  login: async (_apiKey: string) => { await delay(); return { setup_required: false, authenticated: true, setup_completed_at: new Date().toISOString() }; },
  logout: async () => { await delay(); return { authenticated: false, message: 'Logged out' }; },
  completeSetup: async (_data: any) => { await delay(500); return { api_key: 'demo-api-key-12345', setup_completed_at: new Date().toISOString(), target_created: true, target_errors: [] as string[] }; },
  rotateKey: async () => { await delay(); return { api_key: 'demo-new-key-67890' }; },

  listJobs: async () => { await delay(); return DEMO_JOBS; },
  getJob: async (id: string) => { await delay(); return DEMO_JOBS.jobs.find(j => j.id === id) || DEMO_JOBS.jobs[0]; },
  createJob: async (data: any) => { await delay(500); return { ...data, id: 'job-new-' + Date.now() }; },
  updateJob: async (_id: string, data: any) => { await delay(); return data; },
  deleteJob: async (_id: string) => { await delay(); return { success: true }; },
  triggerJob: async (_id: string) => { await delay(300); return { run_id: 'run-demo-' + Date.now(), status: 'running' }; },
  listRuns: async (_jobId: string) => { await delay(); return DEMO_RUNS; },
  getRun: async (_jobId: string, runId: string) => { await delay(); return { ...DEMO_RUN_DETAIL, id: runId }; },
  cancelRun: async () => { await delay(); return { success: true }; },

  listTargets: async () => { await delay(); return DEMO_TARGETS; },
  getTarget: async (id: string) => { await delay(); return DEMO_TARGETS.targets.find(t => t.id === id) || DEMO_TARGETS.targets[0]; },
  createTarget: async (data: any) => { await delay(500); return { ...data, id: 'target-new-' + Date.now() }; },
  updateTarget: async (_id: string, data: any) => { await delay(); return data; },
  deleteTarget: async (_id: string) => { await delay(); return { success: true }; },
  testTarget: async (_id: string) => { await delay(1000); return { success: true, message: 'Connection OK (demo)', tested_at: new Date().toISOString() }; },

  listSnapshots: async () => { await delay(); return DEMO_SNAPSHOTS; },
  refreshSnapshots: async () => { await delay(1000); return DEMO_SNAPSHOTS; },
  browseSnapshot: async (_id: string, _path: string = '/') => { await delay(); return { path: _path, entries: [{ name: 'appdata', type: 'dir', size: 0 }, { name: 'boot', type: 'dir', size: 0 }, { name: 'db-dumps', type: 'dir', size: 0 }] }; },

  restore: async (data: any) => { await delay(500); return _mockRestore(data); },
  downloadRestorePlan: () => '#',

  getSettings: async () => { await delay(); return DEMO_SETTINGS; },
  updateSettings: async (data: any) => { await delay(); if (data && typeof data === 'object') _applyDemoSettings(data.settings && typeof data.settings === 'object' ? data.settings : data); return { ...DEMO_SETTINGS, ...data }; },

  listChannels: async () => { await delay(); return DEMO_CHANNELS; },
  createChannel: async (data: any) => { await delay(500); return { ...data, id: 'ch-new-' + Date.now() }; },
  updateChannel: async (_id: string, data: any) => { await delay(); return data; },
  deleteChannel: async (_id: string) => { await delay(); return { success: true }; },
  testChannel: async (_id: string) => { await delay(1000); return { status: 'ok' }; },

  listActivity: async (_limit?: number, _offset?: number) => { await delay(); return DEMO_ACTIVITY; },

  getStorageStats: async () => { await delay(); return DEMO_STORAGE; },

  runScan: async () => { await delay(1500); return DEMO_CONTAINERS; },
  listContainers: async () => { await delay(); return DEMO_CONTAINERS; },

  listDatabases: async () => { await delay(); return DEMO_DATABASES; },
  getDatabaseHealth: async () => { await delay(); return _mockDatabaseHealth(); },
  acceptDatabaseSize: async (key: string) => { await delay(); return _mockAcceptDatabaseSize(key); },
  setDatabaseExcluded: async (db: any, excluded: boolean) => {
    await delay();
    const entry = DEMO_DATABASES.databases.find(
      (d) => d.container_name === db.container_name && d.db_name === db.db_name,
    );
    if (entry) entry.excluded = excluded;
    return { excluded, database: db, exclusions: DEMO_DATABASES.databases.filter((d) => d.excluded) };
  },
  dumpDatabase: async (container: string, dbName: string) => { await delay(1000); return { container_name: container, db_name: dbName, db_type: 'postgres', dump_size_bytes: 52428800, integrity_check: 'ok', dump_path: `/config/dumps/${dbName}.sql`, duration_seconds: 2, status: 'success', error: null }; },

  listDirectories: async () => { await delay(); return DEMO_DIRECTORIES; },
  addDirectory: async (data: any) => {
    await delay(500);
    const entry = { ...data, id: 'dir-new-' + Date.now(), size_bytes: 0, last_scan: '' };
    DEMO_DIRECTORIES.directories.push(entry);
    return { id: entry.id, path: entry.path };
  },
  updateDirectory: async (id: string, data: any) => {
    await delay();
    const entry = DEMO_DIRECTORIES.directories.find(d => d.id === id);
    if (entry) Object.assign(entry, data);
    return { status: 'updated' };
  },
  deleteDirectory: async (id: string) => {
    await delay();
    DEMO_DIRECTORIES.directories = DEMO_DIRECTORIES.directories.filter(d => d.id !== id);
    return { success: true };
  },
  scanDirectories: async () => { await delay(1000); return { ...DEMO_DIRECTORIES, suggestions: DEMO_DIR_SUGGESTIONS, platform: 'unraid' }; },

  scanDockerMounts: async () => ({ container_count: 2, mapping_verified: true, mounts: [
    { type: 'bind', source: '/mnt/user/appdata/example', volume_name: null,
      arkive_path: '/mnt/user/appdata/example', status: 'accessible' as const,
      reason: 'Root readable; contents not verified', path_kind: 'directory' as const,
      consumers: [{ container: 'example', status: 'running', destination: '/config', read_only: false, is_arkive: false }] },
    { type: 'volume', source: '/var/lib/docker/volumes/example/_data', volume_name: 'example',
      arkive_path: null, status: 'unavailable' as const, reason: 'No verified mount mapping into Arkive',
      path_kind: null, consumers: [{ container: 'other', status: 'exited', destination: '/data', read_only: false, is_arkive: false }] }
  ] }),

  getLogs: async () => { await delay(); return DEMO_LOGS; },
  clearLogs: async () => { await delay(); return { success: true }; },

  getVerification: async () => { await delay(); return { runs: [{ id: 'vr-001', target_id: 'target-b2-main', started_at: new Date(Date.now() - 3600000).toISOString(), completed_at: new Date(Date.now() - 3540000).toISOString(), status: 'passed', files_checked: 847, files_passed: 847, databases_checked: 6, databases_passed: 6, trust_score: 94, error_message: null }], trust_score: 94, last_verified_at: new Date(Date.now() - 3600000).toISOString() }; },
  triggerVerification: async () => { await delay(500); return { run_id: 'vr-demo-' + Date.now(), status: 'started' }; },

  createEventSource: () => {
    // Return a fake EventSource-like object
    return { close: () => {}, addEventListener: () => {}, removeEventListener: () => {} } as any;
  },
};
