import { z } from 'zod';
export const backupJobSchema = z.object({
  name: z.string().min(1, 'Job name is required').max(100),
  type: z.enum(['full', 'db_dump', 'db_export', 'flash']).optional(),
  schedule: z.string().min(1, 'Schedule is required'),
  targets: z.array(z.string()),
  include_databases: z.boolean().default(true),
  include_flash: z.boolean().default(true),
  directories: z.array(z.string()).default([]),
  exclude_patterns: z.array(z.string()).default([]),
}).refine(job => job.type === 'db_export' ? job.targets.length === 0 : job.targets.length > 0, {
  path: ['targets'], message: 'Select a target for backups and leave targets empty for local exports',
}).transform(job => job.type === 'db_export' ? { ...job, include_flash: false } : job);
