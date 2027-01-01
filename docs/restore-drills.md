# Restore drills

A restore drill retrieves selected database dumps from a Restic or Kopia snapshot, loads them into a temporary database and checks the result. Drills never touch your live database containers.

## Schedule and settings

Drills run once a week by default. Configure them under **Settings → General → Restore Drills**:

| Setting | Default | Range |
|---------|---------|-------|
| Scheduled drills | enabled | on or off |
| Drill schedule | `0 7 * * 0` (Sundays 07:00) | any cron expression the schedule picker accepts |
| Databases per drill | 3 | 1 to 100 |
| Max dump size (MB) | 2048 | 1 to 1048576. Larger dumps are skipped to keep drills quick. |

To run a drill now, click **Run drill now** in the Restore Drills panel on the dashboard. Only one drill runs at a time. Drills need Docker: without it, the button reports that drills are unavailable.

## Read-only Kopia drills

Restic remains the default. Choose **Kopia (read-only)** to test an existing repository without a Restic target or a running Kopia service. Your external backup tool still owns uploads, retention and maintenance.

1. Snapshot the export job’s published `ready` directory or a parent of it. Each run directory must contain the version 1 `arkive-dumps-manifest.json` and exactly the dump files it lists. Keep staging files outside `ready`.
2. Mount a compatible Linux Kopia executable (tested with 0.23.1), a dedicated repository connection config and a password file read-only. Use a trusted repository and trusted images because drills execute database dumps in disposable containers. Prefer storage credentials with read access only. Keep all three files outside Arkive’s config. For example, add these mounts to the Arkive service.

    ```yaml
    volumes:
      - ./kopia:/usr/local/bin/kopia:ro
      - ./secrets/repository.config:/run/secrets/kopia.config:ro
      - ./secrets/password:/run/secrets/kopia-password:ro
      - /mnt/ram/arkive:/scratch
    environment:
      ARKIVE_KOPIA_SCRATCH: /scratch
    ```

    The binary, config and password paths can be overridden with `ARKIVE_KOPIA_BINARY`, `ARKIVE_KOPIA_CONFIG_FILE` and `ARKIVE_KOPIA_PASSWORD_FILE`. A filesystem repository also needs a read-only mount at its configured absolute path. For WebDAV, the endpoint must be reachable from Arkive.
3. Under **Settings → General → Restore Drills**, enter the repository’s `uniqueIDHex` from `kopia repository status --json`, the exact `user@host:/path` shown by `kopia snapshot list --all`, and the relative path to `ready` (use `.` if it is the snapshot root). Set maximum snapshot and export ages separately. Each defaults to 24 hours and accepts 1–8760 hours.
4. Click **Test connection** to check the proposed settings and inspect the latest export without fetching any dumps. Save the settings, then start a drill from the dashboard.

Every check connects from the mounted config with a fresh cache, credentials persistence and actions disabled. Arkive verifies the repository ID and read-only flag. It checks the newest matching snapshot, including incomplete attempts, and rejects errors or a stale completion time. It compares manifest timestamps across published runs, then checks the newest export’s age, names, integrity flags and sizes. An unreadable manifest, missing file or unavailable source fails the drill. Arkive never retries against older snapshots, Restic or local exports.

Only selected dumps and their PostgreSQL roles are streamed from immutable objects in that snapshot. The history panel shows the repository, source, snapshot, export run and both ages at drill start. Rotation and current recovery evidence are separate for each repository, source and export path. Switching providers keeps earlier results in history.

### Keeping writes small

Start with one database and a 16 MB dump limit. Increase these after checking actual usage. Kopia works under `arkive-kopia` in the system temporary directory unless you set `ARKIVE_KOPIA_SCRATCH`. Use a writable host bind mount on RAM-backed storage for both Arkive and its temporary database containers. A container-only tmpfs can leave database writes in Docker storage. Allow for Kopia indexes, the compressed file, its expanded SQL, roughly twice the expanded size for import, and 1 GB of free headroom. The sample limit applies to stored bytes. Content and metadata caches are capped at 2 and 16 MiB respectively. Each database is cleaned up before the next download.

## What a drill does

1. **Waits for a quiet moment.** If a backup or restore is running, the drill waits up to 3 hours, then gives up with "a backup or restore was still running; drill postponed".
2. **Picks a snapshot.** For Restic it looks at the enabled targets, local targets first and then in the order you added them, and takes the newest snapshot on the first one that contains the dump folder.
3. **Picks the databases.** It reads `arkive-dumps-manifest.json` from the snapshot to learn which dump belongs to which container and database (for older Restic snapshots without a manifest, it works this out from the file names and the discovery records). It then chooses up to *Databases per drill* dumps: first the databases whose last drill failed, then ones never drilled, then the least recently drilled. When the snapshot has a testable PostgreSQL or MariaDB/MySQL dump, at least one is included, and with two or more slots, at least one SQLite database as well.
4. **Restores each dump** from the snapshot into a scratch folder (`/config/restores/drill-<id>` for Restic).
5. **Tests it:**
    - **SQLite**: Arkive opens the restored file read-only, checks that it contains tables and runs `PRAGMA integrity_check`. An app-specific collation, tokenizer or extension, an out-of-sync full-text index or a newer SQLite schema can limit verification. If the integrity check is inconclusive, Arkive checks individual tables for damage. A damaged table fails the drill. When verification remains incomplete, Restic reports a pass with a note and Kopia reports `limited`.
    - **PostgreSQL, MariaDB, MySQL**: the dump must end with its tool's completion trailer. Arkive then starts a throwaway container from the source container's own image (or the image recorded when the database was discovered, if the container is gone), with no network, 2 CPUs and 2 GB of memory. It loads the dump with `psql` or the `mysql`/`mariadb` client, counts the restored tables, and compares the count with the `CREATE TABLE` statements in the dump.
6. **Cleans up.** The throwaway containers and the scratch folder are removed.

## Results

The Restore Drills panel shows the reason for each database result.

![The Restore Drills panel with a failed drill opened: immich and vaultwarden passed with their table counts, paperless failed with a psql error](images/restore-drill-failed.png)

- **passed**: the dump restored and the check succeeded, for example "12 tables restored".
- **limited** means Kopia restored SQLite data but a missing collation, extension or unsupported schema prevented full verification. The dashboard shows a warning and the setup checklist stays open.
- **failed**: the dump did not restore. Examples: the dump is truncated, the load returned an error, fewer tables came back than the dump declares, or a dump listed in the manifest is missing from the snapshot.
- **skipped**: the dump wasn't tested. This happens for types drills don't cover (MongoDB, Redis, and the PostgreSQL roles dump), for dumps over the size limit, and when the test database couldn't be started (for example an image that needs extra settings to start). A skip is not a failure.

The drill as a whole is `failed` if any database failed, `limited` if verification was limited and none failed, `passed` if at least one passed and none failed, and `skipped` if nothing could be tested.

- A failed drill sends a **Restore drill failed** (`drill.failed`) notification listing the databases, and marks the dashboard as degraded.
- Three drills in a row that test nothing also send `drill.failed`, titled "Restore Drills Not Testing Anything", because restores are then unproven.
- The next drill re-tests a database that failed before anything else.
- Each database's last drill result also appears on the **Databases** page (see [Database health](monitoring.md#database-health-and-shrinking-dumps)).
- A passed drill completes the *Prove a restore works* step of the [setup checklist](setup-checklist.md#2-prove-a-restore-works).

## Disk space and resources

- Loading a dump needs free space in `/config/restores` of about twice the dump size plus 1 GB. When there isn't enough, that database is skipped.
- The drill database lives under `/config/restores` on the host. If Arkive can't work out the host path of that folder, it only drills dumps under 512 MB, because they would otherwise load into Docker's own storage (`docker.img` on Unraid).
- A load may take up to 30 minutes (at least 5 minutes, plus a second per MB of dump). A test database gets 3 minutes to start.
- Throwaway containers are named `arkive-drill-...` and carry the label `arkive.drill`. If Arkive is restarted in the middle of a drill, it removes leftover containers and scratch folders at the next start.

## If a drill fails

Open the drill in the Restore Drills panel and read the per-database detail:

- **"dump is truncated (no completion trailer)"**: the dump in the snapshot was cut short. Check the database's dump history on the Backups page, and run a backup to produce a fresh dump.
- **A load error**: the dump doesn't load into a clean server of the same image. Read the error text. It usually names the missing extension, role or setting.
- **"only N of M tables were restored"**: part of the dump didn't load. Treat this database's backups as unproven until a drill passes.
- **A repository error** (the drill fails before testing anything): the snapshot couldn't be listed or restored. Run **Test** on the target, and see [Troubleshooting](troubleshooting.md).
