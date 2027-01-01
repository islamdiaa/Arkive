# Restore drills

A restore drill retrieves selected database dumps from an Arkive-managed or external Restic snapshot, loads them into a temporary database and checks the result. Drills never touch your live database containers.

## Schedule and settings

Drills run once a week by default. Configure them under **Settings → General → Restore Drills**:

| Setting | Default | Range |
|---------|---------|-------|
| Scheduled drills | enabled | on or off |
| Drill schedule | `0 7 * * 0` (Sundays 07:00) | any cron expression the schedule picker accepts |
| Databases per drill | 3 | 1 to 100 |
| Max dump size (MB) | 2048 | 1 to 1048576. Larger dumps are skipped to keep drills quick. |

To run a drill now, click **Run drill now** in the Restore Drills panel on the dashboard. Only one drill runs at a time. Drills need Docker: without it, the button reports that drills are unavailable.

## External Restic drills

The default, **Restic storage targets**, uses Arkive's own backups. Choose **External Restic (Zerobyte)** to check published Arkive database exports backed up by another application. It works without an Arkive storage target. The external application owns backup schedules, replication and retention.

### Mount a profile for each copy

Use trusted repositories and images. Drills execute SQL from these snapshots. Mount a dedicated profile directory read-only and restrict file access to the Arkive process. Prefer storage credentials with read-only permissions. Arkive uses the bundled Restic and rclone binaries with locks and caching disabled. Schedule drills away from repository maintenance, especially pruning.

```yaml
volumes:
  - ./drill-profiles:/run/secrets/arkive-restic:ro
  - /mnt/ram/arkive:/scratch
environment:
  ARKIVE_DRILL_SCRATCH: /scratch
```

Create one folder per location under `drill-profiles`, for example `primary` and `mirror`. The folder name is the stable location key. Use letters, digits, underscores and hyphens, up to 64 characters, without a leading hyphen. Use a new key when changing storage locations. Each folder contains regular files, without symlinks.

- `password` holds the Restic repository password.
- `rclone.conf` supplies the named remote for an rclone repository. Use a dedicated configuration that works without interactive prompts.
- `profile.json` describes the location. For example, replace the values below with your own.

```json
{
  "label": "Primary",
  "repository": "rclone:cloud:backups/general",
  "repository_id": "replace-with-the-full-64-character-repository-id"
}
```

Use the exact repository path. Arkive adds no subdirectory. For a local repository use the absolute path inside Arkive, mount that directory read-only and omit `rclone.conf`. Obtain the expected ID from the `id` field of `restic --no-lock --no-cache -r REPOSITORY cat config` using a trusted connection. A copied repository may have the same ID as the original. Use distinct locations and check the underlying storage yourself, since different aliases can point at the same data. Override the profile directory with `ARKIVE_RESTIC_PROFILES` if needed.

### Choose the backup job

1. Have the external application snapshot the published `ready` directory or a parent. Keep staging files out of it. Each `ready/<run-id>/` must contain an Arkive v1 `arkive-dumps-manifest.json` and its dumps.
2. In **Settings → General → Restore Drills**, select one location or two copies of the same job. Inspect `restic snapshots --json` for the exact job tag, optional hostname and snapshot paths. For Zerobyte, use the schedule's actual tag. Enter the absolute path to `ready` as seen **inside the snapshot**.
3. Set separate maximum ages for the snapshot and the export. Both default to 24 hours and allow 1–8760 hours. Allow enough time for replication.
4. **Test connection** checks identity, snapshot selection and manifests in order, without fetching database dumps. Save the settings, then use **Run drill now** on the dashboard.

Arkive pins the newest matching snapshot by ID. A newer snapshot from another job cannot qualify. Snapshot time alone cannot prove the originating backup finished without errors. Every retained run must have a readable, dated manifest so Arkive can choose the newest export. A missing file, wrong size, stale export or ambiguous newest run fails the check. Arkive never falls back to an older snapshot or a local export.

The two locations run sequentially under one schedule and one manual-run lock. Each gets its own result. A repository failure still allows the other copy to be tested after cleanup. An interruption or unsafe cleanup stops the run. Identical exports use the same sample. Different runs or different manifests for one run produce a warning even when both samples restore. Only a pass at every selected location with matching exports counts as a successful drill.

### Keeping writes small

Start with one database per location and a 16 MB stored dump limit. With one slot, external drills rotate between eligible databases, including SQLite. Scratch defaults to `arkive-drills` inside the system temporary directory. Use a writable host bind mount for SQL drills so the throwaway server can see the same files. A container-only tmpfs cannot provide that mapping. Allow for the compressed dump, expanded SQL, roughly twice the expanded size for import, and 1 GB of free headroom. The engine removes each sample before fetching the next.

## What a drill does

1. **Waits for a quiet moment.** If a backup or restore is running, the drill waits up to 3 hours, then gives up with "a backup or restore was still running; drill postponed".
2. **Picks a snapshot.** For managed Restic it looks at the enabled targets, local targets first and then in the order you added them, and takes the newest snapshot on the first one that contains the dump folder.
3. **Picks the databases.** It reads `arkive-dumps-manifest.json` from the snapshot to learn which dump belongs to which container and database (for older managed snapshots without a manifest, it works this out from the file names and the discovery records). It then chooses up to *Databases per drill* dumps: first the databases whose last drill failed, then ones never drilled, then the least recently drilled. For managed backups, when the snapshot has a testable PostgreSQL or MariaDB/MySQL dump, at least one is included, and with two or more slots, at least one SQLite database as well.
4. **Restores each dump** from the snapshot into a scratch folder (`/config/restores/drill-<id>` for managed backups).
5. **Tests it:**
    - **SQLite**: Arkive opens the restored file read-only, checks that it contains tables and runs `PRAGMA integrity_check`. An app-specific collation, tokenizer or extension, an out-of-sync full-text index or a newer SQLite schema can limit verification. If the integrity check is inconclusive, Arkive checks individual tables for damage. A damaged table fails the drill. When verification remains incomplete, managed Restic reports a pass with a note and external Restic reports `limited`.
    - **PostgreSQL, MariaDB, MySQL**: the dump must end with its tool's completion trailer. Arkive then starts a throwaway container from the source container's own image (or the image recorded when the database was discovered, if the container is gone), with no network, 2 CPUs and 2 GB of memory. It loads the dump with `psql` or the `mysql`/`mariadb` client, counts the restored tables, and compares the count with the `CREATE TABLE` statements in the dump.
6. **Cleans up.** The throwaway containers and the scratch folder are removed.

## Results

The Restore Drills panel shows the reason for each database result.

![The Restore Drills panel with a failed drill opened: immich and vaultwarden passed with their table counts, paperless failed with a psql error](images/restore-drill-failed.png)

- **passed**: the dump restored and the check succeeded, for example "12 tables restored".
- **limited** means verification was incomplete, selected databases were only partly tested, or the copies disagree. The dashboard shows a warning and the setup checklist stays open.
- **failed**: the dump did not restore. Examples: the dump is truncated, the load returned an error, fewer tables came back than the dump declares, or a dump listed in the manifest is missing from the snapshot.
- **skipped**: the dump wasn't tested. This happens for types drills don't cover (MongoDB, Redis, and the PostgreSQL roles dump), for dumps over the size limit, and when the test database couldn't be started (for example an image that needs extra settings to start). A skip is not a failure.

For a single location the drill is `failed` if any database failed, `limited` if verification was limited and none failed, `passed` if at least one passed and none failed, and `skipped` if nothing could be tested.

- A failed drill sends a **Restore drill failed** (`drill.failed`) notification listing the databases, and marks the dashboard as degraded.
- Three drills in a row that test nothing also send `drill.failed`, titled "Restore Drills Not Testing Anything", because restores are then unproven.
- The next drill re-tests a database that failed before anything else.
- Each database's last drill result also appears on the **Databases** page (see [Database health](monitoring.md#database-health-and-shrinking-dumps)).
- A passed drill completes the *Prove a restore works* step of the [setup checklist](setup-checklist.md#2-prove-a-restore-works).

## Disk space and resources

- Loading a dump needs free space in `/config/restores` of about twice the dump size plus 1 GB. When there isn't enough, that database is skipped.
- For managed backups the drill database lives under `/config/restores` on the host. If Arkive can't work out the host path of that folder, it only drills dumps under 512 MB, because they would otherwise load into Docker's own storage (`docker.img` on Unraid).
- A load may take up to 30 minutes (at least 5 minutes, plus a second per MB of dump). A test database gets 3 minutes to start.
- Throwaway containers are named `arkive-drill-...` and carry the label `arkive.drill`. If Arkive is restarted in the middle of a drill, it removes leftover containers and scratch folders at the next start.

## If a drill fails

Open the drill in the Restore Drills panel and read the per-database detail:

- **"dump is truncated (no completion trailer)"**: the dump in the snapshot was cut short. Check the database's dump history on the Backups page, and run a backup to produce a fresh dump.
- **A load error**: the dump doesn't load into a clean server of the same image. Read the error text. It usually names the missing extension, role or setting.
- **"only N of M tables were restored"**: part of the dump didn't load. Treat this database's backups as unproven until a drill passes.
- **A repository error** (the drill fails before testing anything): the snapshot couldn't be listed or restored. Run **Test** on the target, and see [Troubleshooting](troubleshooting.md).
