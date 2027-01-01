import { z } from 'zod';

const cronExpression = z
  .string()
  .trim()
  .refine((v) => v.split(/\s+/).length === 5, 'Use a 5-field cron expression (minute hour day month weekday)');

const ageHours = z.coerce.number().int().min(1).max(8760);

export const externalResticSchema = z.object({
  external_restic_primary: z.string().min(1, 'Select a primary location'),
  external_restic_secondary: z.string(),
  external_restic_tag: z.string().trim().min(1, 'Enter the exact job tag').max(256).regex(/^[^\x00-\x1f\x7f]+$/),
  external_restic_host: z.string().trim().max(256).regex(/^[^\x00-\x20\x7f]*$/, 'Enter a hostname without spaces'),
  external_restic_export_path: z.string().trim().max(1024).refine(
    path => path === '/' || (path.startsWith('/') && !/[\\\x00-\x1f\x7f]/.test(path)
      && path.slice(1).split('/').every(part => part && part !== '..' && part !== '.')),
    'Enter the absolute path to the ready directory',
  ),
  external_restic_snapshot_max_hours: ageHours,
  external_restic_export_max_hours: ageHours,
}).refine(data => !data.external_restic_secondary || data.external_restic_primary !== data.external_restic_secondary, {
  path: ['external_restic_secondary'], message: 'Select a different location or None',
});

export type ExternalResticSettings = z.infer<typeof externalResticSchema>;

export const settingsSchema = z.object({
  server_name: z.string().max(100).optional(),
  timezone: z.string().optional(),
  retention_days: z.number().int().min(1).max(365).optional(),
  keep_daily: z.number().int().min(1).max(365).optional(),
  keep_weekly: z.number().int().min(0).max(52).optional(),
  keep_monthly: z.number().int().min(0).max(24).optional(),
  log_level: z.enum(['DEBUG', 'INFO', 'WARN', 'ERROR']).optional(),
  dump_compression: z.enum(['none', 'gzip']).optional(),
  backup_timeout_minutes: z.number().int('Must be a whole number').min(0).max(10080).optional(),
  restore_drill_enabled: z.boolean().optional(),
  restore_drill_schedule: cronExpression.optional(),
  restore_drill_max_databases: z.number().int('Must be a whole number').min(1).max(100).optional(),
  restore_drill_max_dump_mb: z.number().int('Must be a whole number').min(1).max(1048576).optional(),
  dump_shrink_alert_percent: z.number().int('Must be a whole number').min(0).max(95).optional(),
  dump_shrink_min_mb: z.number().int('Must be a whole number').min(0).max(1048576).optional(),
}).and(z.discriminatedUnion('restore_drill_provider', [
  z.object({ restore_drill_provider: z.literal('restic').optional() }),
  externalResticSchema.safeExtend({ restore_drill_provider: z.literal('external_restic') }),
]));
