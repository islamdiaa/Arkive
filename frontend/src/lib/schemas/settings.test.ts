import { describe, expect, it } from 'vitest';
import { settingsSchema } from './settings';

describe('backup timeout setting', () => {
  it.each([0, 60, 1440, 10080])('accepts %s minutes', (minutes) => {
    expect(settingsSchema.safeParse({ backup_timeout_minutes: minutes }).success).toBe(true);
  });

  it.each([-1, 0.5, 10081, NaN])('rejects %s minutes', (minutes) => {
    expect(settingsSchema.safeParse({ backup_timeout_minutes: minutes }).success).toBe(false);
  });
});

describe('external restore drill settings', () => {
  const settings = {
    restore_drill_provider: 'external_restic',
    external_restic_primary: 'first',
    external_restic_secondary: '',
    external_restic_tag: 'general',
    external_restic_host: '',
    external_restic_export_path: '/data/ready',
    external_restic_snapshot_max_hours: 1,
    external_restic_export_max_hours: 8760,
  };

  it('allows managed targets or one or two external locations', () => {
    expect(settingsSchema.safeParse({ restore_drill_provider: 'restic' }).success).toBe(true);
    expect(settingsSchema.safeParse(settings).success).toBe(true);
    expect(settingsSchema.safeParse({ ...settings, external_restic_secondary: 'second' }).success).toBe(true);
  });

  it.each([
    { external_restic_primary: '' },
    { external_restic_secondary: 'first' },
    { external_restic_tag: ' ' },
    { external_restic_host: 'two hosts' },
    { external_restic_export_path: 'ready' },
    { external_restic_export_path: '/data//ready' },
    { external_restic_export_path: '/data/ready/' },
    { external_restic_export_path: '/data/../ready' },
    { external_restic_snapshot_max_hours: 0 },
    { external_restic_export_max_hours: 8761 },
    { external_restic_snapshot_max_hours: 1.5 },
  ])('rejects an invalid external selection %o', (changes) => {
    expect(settingsSchema.safeParse({ ...settings, ...changes }).success).toBe(false);
  });
});
