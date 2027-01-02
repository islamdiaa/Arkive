# Changelog

All notable changes to Arkive are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and Arkive uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
When a version is tagged, its section here becomes the GitHub release notes
(see [RELEASING.md](RELEASING.md)).

## [Unreleased]

### Fixed
- Copy SQLite databases in write-ahead-log mode in one pass. When an app had closed such a database but left its `-shm` file behind, and Arkive sees the folder read-only, the copy of any file above 400 KB started over until it timed out. That made a run ten minutes longer per database before another way of copying worked. Databases that an app writes to all the time are copied faster too.

## [0.8.0] - 2027-01-01

Arkive 0.8.0 can export database dumps for another backup tool, back up to an rclone remote you already have, and follow the exclusions of your watched directories.

**Check your exclusions before you upgrade.** Until now Arkive saved the exclusions of a watched directory and did not use them. From 0.8.0 on they apply, and files that match are no longer in new snapshots. The sets that Arkive itself used to suggest are cleared during the upgrade if you never changed them. Everything else you typed stays and takes effect: look at Settings → Directories. Older snapshots do not change.

Upgrade by recreating the container with the same `/config` volume. The database is migrated on the first start, so keep a copy of `/config/arkive.db` if you may want to go back. Upgrading was tested from 0.2.4, 0.7.7 and 0.7.8.
- A run can now end **partial** where it ended in success before: when a container can't be scanned, when an exclusion is not valid, or when an exclusion covers a folder that a job names.
- Database exports are not encrypted. They stay in `/config/exports` until your own tool picks them up, and they do not count as a backup in Arkive.

Thanks to [rotragit](https://github.com/rotragit) for exclusions, rclone remotes, `DOCKER_HOST` and the mount inventory, and to [rusahu](https://github.com/rusahu) for database exports and the export-only setup.

### Added
- Choose Database exports only during setup to schedule local exports without a storage target or watched directories.
- Database Export jobs publish validated local dumps and a manifest for external backup tools, without uploading to a repository.
- Honor `DOCKER_HOST` during startup and Docker client initialization, allowing socket proxies and alternative Unix sockets without the default socket mount.
- Read-only Docker mount inventory in Settings, including stopped containers, shared mounts and host-to-Arkive path mapping.
- Use existing administrator-configured rclone remotes as storage targets, including pCloud, without rewriting their credentials. Known hosted backends count towards both the offsite setup checklist and the dashboard warning. A remote that stores its data inside the Arkive container is refused, because backups there are lost at the next update.

### Fixed
- Apply watched-directory exclusions to file backups. Clear exact legacy suggested exclusion sets on upgrade and stop suggesting `*.log`; invalid saved patterns produce a partial run with a warning instead of preventing uploads. Version 1 configuration imports receive the same cleanup; invalid imported filters are preserved with a warning, and a value that is not a list of strings is left out with a warning. Explicit backup sources excluded by a watched directory are named in a partial run. The coverage card no longer counts a watched directory as protected when another one's exclusions cover it.
- Leave an `rclone.conf` that is encrypted with a configuration password alone. Adding a cloud target used to make the whole file unreadable.
- Check the label of every container before the restore drill clean-up removes it. A Docker API proxy that drops the filter would have handed Arkive every container on the server for removal.
- Back up the databases of a container whose image defines no environment variables. Arkive could not scan such a container and left its databases out of a run that ended in success. Any container that can't be scanned is now named and the run ends **partial**, and its last dumps and its entry on the Databases page stay.

## [0.7.8] - 2026-12-30

Arkive 0.7.8 backs up Plex's library database again. 0.7.7 left it out of every backup.

Upgrade by recreating the container with the same `/config` volume. There is no database migration. Upgrading was tested from 0.2.4, 0.7.6 and 0.7.7.
- If you have Plex and ran 0.7.7, start a backup after the upgrade. The runs on 0.7.7 ended **partial** and have no new copy of the library database. The last copy from before 0.7.7 was kept.
- A dump can now fail because of a damaged table that earlier versions could not see. The run then names the database and what SQLite reports.

### Fixed
- Plex's library database is backed up again. Since 0.7.7 the dump failed with `unknown tokenizer: collating` and the run ended **partial**, because the newer SQLite in the image also checks full-text tables and does not have Plex's tokenizer. The same happened to other databases with a full-text table that Arkive's SQLite cannot open, and to healthy ones with a contentless FTS4 table or a full-text index that is out of step with its table. Such a copy is kept again.
- When Arkive's SQLite cannot check a whole database, it now checks the tables one by one. A damaged table fails the dump. Before, a damaged copy could be kept with its integrity shown as skipped.

## [0.7.7] - 2026-12-28

Arkive 0.7.7 fixes two cases in which a run ended in success although the backup had the wrong copy of a SQLite database or left some databases out. The image is now based on Debian 13.

Upgrade by recreating the container with the same `/config` volume. There is no database migration. Upgrading was tested from 0.2.4, 0.7.5 and 0.7.6.
- If an app keeps SQLite databases with a date and time in their names, start a backup after the upgrade. Older snapshots can hold a dump of only one of them.
- A run that used to end in success can now end **partial** with the message that a SQLite database "is not being backed up". Arkive then cannot see the folder where the app keeps its database. The [troubleshooting page](https://github.com/islamdiaa/Arkive/blob/main/docs/troubleshooting.md) says how to map it.
- A database that Arkive read from the wrong folder gets a new entry on the Databases page, because its path changes.

### Fixed
- SQLite databases with a date and time in their name, such as `app_20260101_020000.db` and `app_20260102_020000.db`, are all backed up. Arkive took them for dumps of one database, so the cleanup before the upload kept a single dump for the whole group and the run still said success. The first backup after the upgrade can be larger, because it has all of them.
- For an app with a built-in profile, Arkive reads the SQLite file from the folder the app uses. When a container had two folders mapped inside each other, such as `/app/config` and `/app/config/db`, or two with similar names, such as `/app/conf` and `/app/config`, Arkive could back up a file from the wrong one and report success. If it cannot see the right folder and an old copy lies under the other one, the run is now **partial** and names both paths.

### Changed
- The image is based on Debian 13 (was Debian 12), which brings SQLite 3.46.1 (was 3.40.1). Arkive can now fully check copies of databases that use newer SQL, such as Audiobookshelf's. Before, it had to skip the parts of the schema it could not read. The container's user and group IDs stay 999.

## [0.7.6] - 2026-12-24

Arkive 0.7.6 fixes SQLite dumps that were recorded as good when the copy was empty or half-written. It also reports a saved job that can never run as overdue straight away.

Upgrade by recreating the container with the same `/config` volume. There is no database migration. Upgrading was tested from 0.2.4, 0.7.4 and 0.7.5.
- A run that used to end in success can now end **partial**, because a SQLite file that is missing or locked by a long write fails its dump. The run names the database and the reason.
- If you mapped app folders into Arkive with write access, look on the Databases page for SQLite databases with a size of 4 KB. An empty copy usually has that size.
- If a **Backups overdue** alert appears right after the upgrade and says that a schedule cannot run, that job has not been running. Give it another schedule under Settings → Schedule.

### Fixed
- A SQLite file that disappears between discovery and its dump is now a failed dump with that reason. Where Arkive could write to the app's folder, it used to leave an empty file at the old path and record an empty copy as a good backup. Folders mapped read-only, as in the Unraid template, were not affected.
- A SQLite database that an app is writing to is never copied half-way. When a large write held the lock, Arkive could copy the file as it stood, with half of the change in it, and the copy passed the integrity check. Arkive now waits a few seconds for the write to finish, and otherwise the dump fails with that reason. Databases in WAL mode, which most apps use, were not affected.
- SQLite files with `#`, `?` or `%` in their path can be copied from a folder mapped read-only. Before, such a dump could fail, and where Arkive could write, a locked database could end up as an empty copy.
- Temporary browser profiles made by Playwright and Puppeteer are no longer listed as databases. They are usually deleted before the dump, which made the run **partial**.
- A job that was already saved with a schedule the scheduler cannot run is reported as overdue at once: the dashboard alert, the **Backups overdue** notification and the Activity feed give the reason, and the heartbeat stops until the schedule is changed. Before, such a job stayed quiet for as long as the gap its expression seemed to describe plus a quarter (about 39 days for `0 3 L * *`), and with the default settings a job with a date that never comes, such as `0 0 30 2 *`, was not reported at all.

### Changed
- Updated backend dependencies: FastAPI 0.168.3, uvicorn 0.58.0, python-multipart 0.0.37, sse-starlette 4.0.1 and croniter 8.0.0.

## [0.7.5] - 2026-12-21

Arkive 0.7.5 refuses schedules that the scheduler cannot run and corrects the next run times it shows. The image has fixes for the findings Trivy reports as HIGH on 0.7.4, in restic, rclone and three Debian packages.

Upgrade by recreating the container with the same `/config` volume. There is no database migration. Upgrading was tested from 0.2.4, 0.7.3 and 0.7.4.
- Look at Settings → Schedule after the upgrade. An enabled job that shows no next run has a schedule the scheduler cannot run, and it has not been running. Give it another schedule.
- If you back up to an SFTP server that offers only a DSA host key, or with a DSA key file, switch to another key type before you upgrade. The SSH library in restic and rclone no longer supports DSA.

### Fixed
- A schedule that the scheduler cannot run is refused when it is saved. Before, a job could be saved or imported with a cron expression such as `0 3 L * *` (last day of the month), `0 7 * * 5#3` (third Friday), an hour range that wraps (`23-3`) or a date that never comes (`0 0 30 2 *`). The job was listed with a next run time and never ran, and the stale backup warning came only after the gap the schedule implied, more than five weeks for a monthly one. A job already saved with such a schedule stays as it is and still does not run: it now shows no next run under Settings → Schedule, and it needs a schedule the picker accepts. The restore drill schedule is checked the same way; a drill schedule like that used to fall back to Sundays at 07:00 without saying so.
- The next run times shown are the scheduler's. The "Next runs" list in the schedule picker and the next run under Settings → Schedule were worked out as if the cron expression were in UTC, so in a container with another time zone they were off by that zone's distance from UTC. The jobs themselves ran at the right time.
- A schedule that sets both day-of-month and day-of-week runs only on days that match both, so `0 3 1-7 * 0` is the first Sunday of the month. The preview and the stale backup check counted days that match either one, which showed runs that never happened and could call such a job stale while it was on schedule.

### Security
- restic 0.20.0 and rclone 1.76.1 are rebuilt with `golang.org/x/net` 0.64.0, which fixes CVE-2026-97044 and CVE-2026-97047. Trivy reports both as HIGH on 0.7.4. The first is high CPU use while converting a very long, invalid hostname. The second is slow handling of a very large number of HTTP trailers in the HTTP/2 server code, which runs inside Arkive only where rclone serves restic over a local pipe.
- The rebuild also moves `golang.org/x/crypto` in both tools from 0.58.0 to 0.60.0, because the new `golang.org/x/net` requires it. Its SSH code no longer supports DSA keys. An SFTP target stops connecting if its server offers only a DSA host key or if its key file is a DSA key. OpenSSH removed DSA in version 10.0.
- The image has Debian's shadow 1:4.13.1+dfsg1-0+deb12u1 (the `login` and `passwd` packages), which fixes CVE-2026-150246. Trivy reports it as HIGH on 0.7.4. It needs a privileged process that passes text chosen by an attacker to `usermod`, and nothing in the image does that. The update clears the finding.
- The image has Debian's expat 2.5.0-1+deb12u6 (`libexpat1`), which fixes CVE-2026-113351, CVE-2026-115506, CVE-2026-117610, CVE-2026-118370 and CVE-2026-137992. Trivy reports all five as HIGH on 0.7.4. They need a program that parses XML supplied by an attacker, and Arkive's own code parses no XML. The update clears the findings.
- PyYAML 6.0.5 (was 6.0.4) limits the length of base-60 integers, which fixes CVE-2026-142207. Arkive reads YAML when you import a configuration file, from `config.yaml` and from its app profiles.

### Changed
- Updated dependencies: FastAPI 0.168.1, uvicorn 0.57.0 and Apprise 2.4.0 in the backend; SvelteKit 3.5.3, Svelte 5.61.1, Vite 8.4.4 and Chart.js 4.6.3 in the web interface.

## [0.7.4] - 2026-12-13

Arkive 0.7.4 updates the tools and system packages in the image. restic and rclone are built with Go 1.26.12, rclone moves to 1.76.1, and Debian's fixes for two security findings in util-linux and glibc are included. Arkive's own code changes only through dependency updates.

Upgrade by recreating the container with the same `/config` volume. There is no database migration. Upgrading was tested from 0.2.4, 0.7.2 and 0.7.3.

### Security
- restic and rclone are built with Go 1.26.12 (was 1.26.11), which has security fixes in `net/http`, `mime` and `mime/multipart`. Both tools use `net/http` to reach cloud storage.
- rclone 1.76.1 (was 1.76.0), a security release. Arkive uses rclone to test connections, to read storage usage and as restic's transport to cloud and SFTP targets. Among the fixes that apply to that use are an update of the SFTP library (`github.com/pkg/sftp` 1.13.13) and one for secrets appearing in the debug log. Most of the rest are in rclone's remote control and serve commands, which Arkive does not expose.
- The image has Debian's util-linux 2.38.1-5+deb12u4 and glibc 2.36-9+deb12u15, which fix CVE-2026-53613 and CVE-2026-136270. Trivy reports both as HIGH on 0.7.3. Both are local privilege escalations: they need someone who can already run programs inside the container. The update clears the findings.

### Changed
- Updated dependencies: FastAPI 0.165.1, uvicorn 0.55.0, pydantic-settings 2.16.4 and cryptography 51.0.1 in the backend; SvelteKit 3.5.0, Svelte 5.60.2 and vite-plugin-svelte 7.3.3 in the web interface.

## [0.7.3] - 2026-12-07

Arkive 0.7.3 backs up SQLite databases whose schema is written for a newer SQLite than the one in the Arkive image. audiobookshelf 2.20.0 and later is the known case: its database was not backed up, and every backup ended as `partial`.

Upgrade by recreating the container with the same `/config` volume. There is no database migration. Upgrading was tested from 0.2.4, 0.7.1 and 0.7.2.
- If you run audiobookshelf 2.20.0 or later, the first backup after the upgrade dumps its `absdatabase.sqlite`, and the backup no longer ends as `partial` because of it.
- If you run Plex, or another app whose database needs a collation only the app has, the weekly verification no longer counts that dump as a failed database.

### Fixed
- SQLite databases whose schema is written for a newer SQLite than Arkive's are backed up. Arkive checks every copy
  with the SQLite in its image (3.40, from Debian 12), and that version refuses the whole database when a single
  trigger, view or table uses later syntax. audiobookshelf 2.20.0 and later is the known case: its triggers use
  `GROUP_CONCAT(... ORDER BY ...)`, which SQLite reads since 3.44. Every dump of its `absdatabase.sqlite` failed
  with `SQLite integrity check failed on the copy: ... malformed database schema (...) - near "ORDER": syntax error`,
  so the database was not backed up and each backup ended as `partial`. The copy was sound. Arkive now checks such
  a copy without the entries it cannot parse. When those are triggers or views, the check still covers every page
  of the file. When a table or an index is among them, the copy is kept and recorded as not verifiable, as a
  database with an app-specific collation already was. Restore drills and guided restores accept these dumps in
  the same way.
- The weekly verification agrees with the backup about dumps that stock SQLite cannot check, such as a database
  with an app-specific collation (Plex's library uses `icu_root`). The backup kept such a dump as not verifiable,
  and the weekly verification then counted it as a failed database, which lowered the trust score.

### Changed
- Dependency updates. Backend: httpx 0.29.0, sse-starlette 3.7.1. Frontend: SvelteKit 3.4.1, Svelte 5.60.0,
  tailwind-merge 3.7.3, Chart.js 4.6.2, Vite 8.4.1.

## [0.7.2] - 2026-12-05

Arkive 0.7.2 finds databases that earlier releases did not list or back up: the SQLite databases of apps mapped by a pool path on an Unraid server whose pool is not called `cache`, and PostgreSQL servers in images such as `pgvector/pgvector`, `tensorchord/pgvecto-rs` and `postgis/postgis`. It also stops retention from thinning the snapshots other machines keep in the same repository, and it can log in to a LinuxServer MariaDB whose root account has no password inside the container; the dumps or the restore drills of such a server failed with `Access denied`. The pool path and time zone fixes came from reports by @gmichaelr, the MariaDB fix from a report by @techanonymous.

Upgrade by recreating the container with the same `/config` volume. There is no database migration. Upgrading was tested from 0.2.4, 0.7.0 and 0.7.1.
- If your apps are mapped by a pool path such as `/mnt/nvme/appdata/<app>`, the first backup after the upgrade lists and dumps their SQLite databases, so it may be much larger. Check the Databases page afterwards and exclude the ones you don't want.
- If a PostgreSQL server runs in one of the images named under Fixed, the first backup after the upgrade lists and dumps its databases too. That run takes longer, and the dump folder grows by their size.
- If you run a LinuxServer MariaDB container, restore drills of its dumps no longer fail with `Access denied for user 'root'@'localhost'`. If its dumps failed with that error too, the first backup after the upgrade dumps its databases.
- If another machine, or restic used by hand, keeps snapshots in the same repository as Arkive: Arkive no longer thins them. Run that machine's own retention for them.
- The Timezone list under Settings → General is gone. Nothing changes for your schedules: they always ran in the container's time zone, and the page now shows which one that is.

### Fixed
- SQLite databases are found when an app's folder is mapped by the path of a pool with a name other than `cache`,
  such as `/mnt/nvme/appdata/vaultwarden`. Arkive translated only `/mnt/cache/...` and `/mnt/diskN/...` to the user
  share it reads, so on a server with another pool name it listed none of those apps' SQLite databases and logged
  `SQLite path ... not found on host` (#142). The share still has to be mapped into Arkive, as `/mnt/user/appdata`
  is by the Unraid template.
- The `not found on host` warning names the host path Arkive looked for.
- Settings → General shows the time zone the schedules run in, which is the container's (its `TZ` variable; Unraid
  passes the server's). The page used to offer a list of 12 zones, and the choice was saved and never used, so a
  zone that was not on the list, such as `America/Phoenix`, looked unsupported (#141). The settings API reports the
  zone as `server_timezone`.
- Retention only thins this server's snapshots. Arkive ran `restic forget` without a host filter, so in a repository
  that also holds snapshots of another machine, or of restic used by hand, those were cut down to Arkive's keep
  settings as well, after every backup. Snapshots Arkive made under an earlier server name are now left alone too;
  remove them with restic if you no longer want them.
- PostgreSQL servers are found in more images. Arkive knew a server by a short list of image names, so the
  databases in `pgvector/pgvector`, `postgis/postgis`, `tensorchord/pgvecto-rs` (the image Immich's Compose file
  used before `ghcr.io/immich-app/postgres`), `tensorchord/vchord-postgres`, `ankane/pgvector`, `imresamu/postgis`,
  `paradedb/paradedb` and `pgautoupgrade/pgautoupgrade` were never listed and never dumped, and no warning said so.
  The same happened to the official image when it came from another registry, such as
  `public.ecr.aws/docker/library/postgres`, or was named by its digest alone, and to other images whose name ends
  in `postgres`. [A database is not listed](docs/troubleshooting.md#a-database-is-not-listed) has the list.
- A PostgreSQL container that depends on another PostgreSQL container in the same Compose project lists its own
  databases. Arkive listed the other server's databases for it and never dumped its own.
- Databases in a LinuxServer MariaDB container are backed up, and their restore drills pass (#151). That image
  gives `MYSQL_ROOT_PASSWORD` to `root@'%'`, and in a data folder it has set up since January 2025 it leaves
  `root@localhost` without a password. Arkive runs its clients inside the container, where the server takes root
  for `root@localhost` and refused the password: `Access denied for user 'root'@'localhost' (using password: YES)`.
  For such a container with a root password in its environment, Arkive listed only the database named there,
  every dump and the users-and-grants dump failed, and a guided restore stopped at its first check. A restore
  drill of a LinuxServer MariaDB dump failed the same way even when the real server still took the password,
  because a drill starts a new server from the image. When the password is refused, Arkive now tries root without
  one and then the application user. The restore plan's command does the same.
- A restore drill that cannot log in to its throwaway MariaDB or MySQL server is recorded as skipped, with the
  reason. It was reported as a failed restore although the dump had not been tested.

### Security
- The image has Debian's libzstd 1.5.4+dfsg2-5+deb12u1, which fixes CVE-2026-124851: crafted compressed data could
  make the decompressor return the contents of an internal buffer. Trivy reports it as HIGH on 0.7.1. Arkive does
  not decompress outside data with that library (in the image it mainly serves curl, which only calls Arkive's own
  health check), and the update clears the finding.
- The image has Debian's zlib 1:1.2.13.dfsg-1+deb12u1, which fixes CVE-2026-85091, a heap overflow in zlib's
  functions for writing gzip files (`gzwrite` and its relatives). Trivy reports it as HIGH on 0.7.1. Arkive does
  not call those functions: Python's `gzip` and `zlib` modules use another part of the library.
- The image has Debian's libtiff 4.5.0-6+deb12u5, which fixes CVE-2026-12912, a heap overflow when a crafted
  PixarLog-compressed TIFF image is decoded, and CVE-2026-52490 in the `tiffcrop` command-line tool. Trivy reports
  both as HIGH on 0.7.1. libtiff is in the image because gdk-pixbuf depends on it. Arkive opens no TIFF images, and
  the image does not contain `tiffcrop`.

## [0.7.1] - 2026-11-27

Arkive 0.7.1 finds SQLite databases that earlier releases did not list, and its image is rebuilt on current Debian packages.

Upgrade by recreating the container with the same `/config` volume. There is no database migration. Upgrading was tested from 0.2.4, 0.6.0 and 0.7.0.
- The first backup after the upgrade can list and dump databases that Arkive did not see before, so it may be larger. Check the Databases page afterwards and exclude the ones you don't want.

### Fixed
- SQLite databases in files named `<name>.sqlite` are found. Discovery only looked at file names ending in `.db`
  or `.sqlite3`, so the databases of Nginx Proxy Manager, Audiobookshelf, Stash, Speedtest Tracker and other apps
  that use `.sqlite` were never listed and never dumped.
- Overseerr's database is found when the container keeps its data in `/config`, as the linuxserver image does. The
  built-in profile names `/app/config`, the upstream image's folder, and a container that matched a profile was
  not scanned any further. When none of a profile's SQLite files is where the profile says, Arkive now scans the
  container's mapped folders, as it does for an app without a profile.

### Changed
- Dependency updates. Backend: FastAPI 0.165.0, python-multipart 0.0.34, Apprise 2.3.0, PyYAML 6.0.4,
  pydantic 2.14.4; development tool ruff 0.17.6. Frontend: SvelteKit 3.4.0, Svelte 5.59.1, tailwind-merge 3.7.1,
  Vitest 5.1.1, @testing-library/jest-dom 8.0.0.

### Security
- The image has Debian's libpam 1.5.2-6+deb12u3, which fixes CVE-2025-6020 in the `pam_namespace` module. Trivy
  reports it as HIGH on 0.7.0. Nothing in the image turns that module on, and the update clears the finding.
- Apprise 2.3.0 fixes GHSA-rmjg-h4cf-m74j: a configuration file fetched from a remote URL could make Apprise read
  a local file into a notification. Arkive does not load Apprise configuration files. It gives Apprise the channel
  URLs entered under Settings → Notifications.
- restic and rclone are built with Go 1.26.11 (was 1.26.10), which has security fixes in `net/http`, the package both tools use to reach cloud storage, and in the compiler and linker.

## [0.7.0] - 2026-11-20

Arkive 0.7.0 makes long backups workable and visible: the time limit per storage target is now a setting, and a running backup shows how far it is. It also brings restic 0.20.0 (which fixes a security problem in restore) and rclone 1.76.0, and fixes two problems found on real servers. The time limit and the progress display were contributed by @Roalkege.

Upgrade by recreating the container with the same `/config` volume. This release has one database migration (9, a column for the new per-target numbers); it runs by itself on the first start. Upgrading was tested from 0.2.4, 0.5.0 and 0.6.0.
- The time limit stays at 60 minutes per target and attempt unless you change it under Settings → General. Raise it if a large first backup was being stopped after an hour. With 0 there is no limit: an upload that stalls then holds the backup lock until you cancel the run.
- Per-target numbers (data stored, new, changed and unchanged files) are recorded from this release on; runs made before the upgrade show none.
- If your server starts and removes containers often (CI jobs, scheduled containers, image builds), upgrade soon: on 0.6.0 and earlier a backup that starts at such a moment can end `partial` without dumping any database.

### Added
- Backup progress shows source data processed, file counts, average processing speed and estimated time remaining for the current target. Run details keep each target's newly stored data size and counts of new, changed and unchanged files (migration 9; unavailable for older runs).
- Settings → General includes a backup timeout in minutes per target and attempt. The default remains 60 minutes; 0 disables the runtime limit while keeping manual cancellation available. Timeout errors explain where to change the limit.

### Changed
- rclone 1.76.0 (was 1.75.2). It already includes the `golang.org/x/net` fix that 0.5.0 had to add by rebuilding 1.75.2.
- Dependency updates. Backend: FastAPI 0.163.1, sse-starlette 3.7.0, Apprise 2.2.0, pydantic-settings 2.16.3,
  croniter 7.0.0, structlog 26.1.0, python-dateutil 4.0.0 (used only through croniter); development tools
  pytest-asyncio 1.5.0, ruff 0.17.5, mypy 2.4.1. Frontend: SvelteKit 3.2.0, Vite 8.3.8, lucide-svelte 1.0.1,
  jsdom 31.0.1, Playwright 1.65.1, @types/node 26.6.6. lucide 1.0 dropped brand icons, so the footer's GitHub
  mark is now an inline icon. TypeScript stays on 6: SvelteKit 3 does not accept TypeScript 7 yet.

### Security
- restic 0.20.0 (was 0.19.1). It fixes a problem in `restic restore` where a crafted snapshot could make a restore
  write through a symbolic link to files outside the restore folder; restic now refuses such a snapshot. Someone
  would need write access to the backup repository to plant one. It also carries restic's other fixes since 0.19.1
  (truncated key or config files no longer make a repository unreadable, hard-linked files restore correctly over
  existing ones) and already includes the dependency updates Arkive used to add when building 0.19.1.

### Fixed
- The sidebar's active link updates when navigating between pages, including nested routes and browser back navigation.
- A new install no longer reports `degraded` for its first minutes. A storage target that had not had its first
  health check yet was counted as unhealthy, so the dashboard and `/api/status` said `degraded` right after setup
  (and after adding a target) even when the first backup had already succeeded.
- A container that is removed while Arkive is listing containers no longer fails the whole scan. On a server that
  starts and removes short-lived containers (CI jobs, scheduled containers, image builds), a backup run could end
  `partial` with "container discovery failed, databases were not dumped"; the vanished container is now skipped.

## [0.6.0] - 2026-11-11

Arkive 0.6.0 closes the gaps 0.5.0 listed as known limitations: MariaDB and MySQL users and grants are now part of the backup, and guided restore covers MongoDB and Redis as well as PostgreSQL, MariaDB/MySQL and SQLite.

Upgrade by recreating the container with the same `/config` volume. There are no database migrations in this release.
- Each MariaDB/MySQL container gets one more file per backup, the accounts dump. If Arkive connects as root and that dump fails, the run becomes `partial` and the message says why. A container without a root password in its environment is recorded as skipped, not as a problem.
- Guided restore of a MongoDB database replaces it in place. For a MongoDB server that Arkive dumps whole (listed as `admin`), it replaces every database except `admin`, `config` and `local`. A safety dump is taken first and Undo loads it back.
- Restore plans generated by earlier versions have Redis steps that leave Redis empty when the append-only file is on. Download the plan again after upgrading.

### Added
- **MariaDB and MySQL users and grants are backed up.** Each MariaDB/MySQL container gets an accounts dump next to its database dumps (`<container>_accounts-<hash>_<timestamp>.sql`) that recreates the application users and roles with their passwords, and gives back their grants and default roles. On a new server, load it after that server's databases; the restore plan lists the step. `root` and the server's own accounts are left out, so the new container keeps its own root password. This needs the root password in the container's environment (`MYSQL_ROOT_PASSWORD` or `MARIADB_ROOT_PASSWORD`); without it the accounts dump is recorded as skipped. This closes the 0.5.0 known limitation that the application's database user had to be recreated by hand.
- **Guided restore for MongoDB and Redis.** MongoDB is restored in place like PostgreSQL and MariaDB: Arkive checks every collection's checksum in the archive first, takes a safety dump, drops the database (or, for a server dumped whole, every database except `admin`, `config` and `local`) and loads the archive with `mongorestore`; Undo puts the safety dump back the same way. The MongoDB password never appears on a command line. Redis is prepared like SQLite: Arkive restores the `.rdb` file, checks its checksum and that the running Redis can read it, saves the current data and gives you the exact steps to swap it in, including a new append-only file when `appendonly` is on (moving the old one aside alone makes Redis start empty).

### Changed
- Backups give `mongodump` the MongoDB password on its input (`--config=/dev/stdin`) instead of on the command line, so it no longer shows in process listings. Images with the legacy tools of MongoDB 4.2 and older have no `--config`; there the password still goes on the command line, and the log says so.
- Backend dependencies updated: sse-starlette 3.6 (live event and log streams), FastAPI 0.162, uvicorn 0.54, pydantic 2.14, docker 7.2, python-multipart 0.0.33 and click 8.5.1; test and lint tooling moves to pytest 9.2, ruff 0.17.4 and bandit 1.9.4.

### Fixed
- The restore plan's Redis steps copied the dump to a guessed folder while Redis ran, and with the append-only file on Redis would have started empty. They now stop the container, find the data folder, file name and append-only settings (from Redis while it runs, otherwise the image's defaults, its command line and the files in the folder), copy the dump in, rebuild the append-only file from it when it is on and start Redis again.
- The manual MongoDB and Redis restore steps in the restore guide: a `.archive.gz` dump is decompressed with `gunzip -c` (not `mongorestore --gzip`), and Redis with the append-only file needs a new one made from the dump.

## [0.5.0] - 2026-11-10

Arkive 0.5.0 answers the questions that come after "do my backups work?": is there a copy somewhere else, is each database healthy, what is still missing after setup, and how do I get one database back without doing it by hand. It is also the first release prepared for Unraid Community Applications.

Upgrade by recreating the container with the same `/config` volume; database migrations run on start.
- If every storage target your jobs upload to is on the server itself, the dashboard now says there is no offsite copy. It is a warning only: it does not change the system status or the heartbeat. Notification channels that already get backup failures also get the new "No offsite copy" event.
- A database whose dump suddenly shrinks to half its usual size or less now makes that run `partial` until the size comes back or you accept the new size on the Databases page.
- PostgreSQL dumps now carry owners and grants. Restore the roles dump (`globals`) before a database dump, as the restore plan describes.
- The Unraid template and the example Compose file follow release tags (`islamdiaa/arkive:0` and `latest`), no longer every build of `main`.

### Added
- **Offsite warning (3-2-1).** Arkive works out where each job's backups actually go and warns when no copy leaves the server: a local folder, or an SFTP or S3 endpoint that turns out to be this machine or one of its containers. Event: `backup.no_offsite`.
- **Per-database health.** The Databases page shows, for every database, when it was last dumped successfully, how large the dump was and whether anything is wrong, instead of one overall count.
- **Dump-shrink warning.** A dump at least 50% smaller than that database's recent dumps is flagged and the run becomes `partial`. The thresholds are under Settings → Monitoring.
- **Guided database restore** (Restore a database, on the Restore page). Pick a database and a snapshot; Arkive checks the dump, takes a safety dump of the current database, can stop the apps that use it, loads the dump and starts them again. A restore can be undone from the safety dump. PostgreSQL, MariaDB and MySQL are restored in place. SQLite files are restored, integrity-checked and left for you to swap in, with the exact steps, because Arkive does not write to your app data.
- **"Finish protecting this server" checklist** on the dashboard after setup: a clean first backup, a passed restore test, an offsite target, a notification channel and a saved recovery kit. Each step is judged from what actually happened, not from a checkbox.
- **Unraid Community Applications template**, with read-only data mounts by default.
- **User guide** in `docs/`: quick start, storage providers, restore, restore drills, monitoring, notifications, recovery kit, security, upgrading and troubleshooting.
- Keyboard and screen-reader support across the interface: a skip link, labelled controls and dialogs, visible focus, readable contrast in both themes, and layouts that work on a phone.
- A footer with the running version and links to the source.
- An automated upgrade test from 0.2.4 to the current version, and a restore round trip against real PostgreSQL, MariaDB, MySQL and SQLite, for people working on Arkive.

### Changed
- **Database dumps restore completely.** PostgreSQL dumps keep owners and grants. MariaDB and MySQL dumps include stored procedures, functions and events, and every application database on the server is dumped, not only `MYSQL_DATABASE`. MariaDB 11 images, which ship `mariadb-dump` instead of `mysqldump`, are supported.
- The `islamdiaa/arkive:latest` image now moves only when a new version is released. Until now every push to `main` republished `latest`, so the Unraid template and the example Compose file could pull unreleased code. Builds of `main` are still published as `main` and as the commit SHA.
- GitHub releases are created from this changelog when a version is tagged.
- A local storage target on a read-only mount is rejected when you add it, instead of failing at the first backup.
- The frontend moved to SvelteKit 3 and Tailwind CSS 4. Nothing should look or behave differently.
- Dependency updates: apprise 2.1.0, click 8.5.0, and the Inter and JetBrains Mono fonts.
- restic 0.19.1 and rclone 1.75.2 are rebuilt with `golang.org/x/net` 0.62.0, which fixes CVE-2026-78661.

### Fixed
- Restore-plan commands now run as written: they use the container's own database user and client, no longer rely on bash-only syntax, and handle SQLite write-ahead logs.
- Restore drills no longer fail on a `CREATE TABLE` inside a function body or on a MySQL system-schema dump.
- Log redaction no longer mangles container names such as `immich-postgres`.

### Known limitations
- MariaDB and MySQL user accounts and grants are not part of the dumps yet. After restoring onto a fresh server, re-create the application's database user.
- Guided restore does not cover MongoDB or Redis; restore those dumps by hand as described in the user guide.

## [0.4.0] - 2026-10-30

Arkive 0.4.0 is about one question: do my backups actually work? It follows a production audit that found 0.2.4 reporting `success` for months while backing up no databases at all, and it adds checks that don't rely on a backup run reporting its own failure. Version 0.3.0, the production hardening from that audit, was never tagged on its own; it ships here.

Upgrade by recreating the container with the same `/config` volume; database migrations run on start.
- **Keep `/config/.keyfile`.** 0.4.0 refuses to start without the keyfile that encrypted your stored secrets. Set `ARKIVE_ALLOW_NEW_KEYFILE=1` only if you intend to start over and re-enter them.
- Data can now be mounted read-only (`/mnt/user/appdata:/mnt/user/appdata:ro`, `/boot/config:/boot-config:ro`); Arkive no longer writes there.
- After upgrading, save the recovery kit (Settings → Recovery kit) and add a notification channel.

### Added
- **Overdue-backup watchdog.** A job whose last good backup is older than its schedule window turns the dashboard red and sends `backup.stale` alerts.
- **Heartbeat.** Point Arkive at an Uptime Kuma push monitor or a healthchecks.io check. It is pinged only while every job is healthy, so you also hear about it when Arkive itself is down.
- **Weekly restore drills.** Recent database dumps are restored from the latest snapshot and loaded into a throwaway, network-isolated container of the same database image.
- **Recovery kit.** A one-time export of the encryption password, every repository location and the restore steps. The dashboard reminds you until you confirm you've saved it.
- **Keyfile guard.** Arkive refuses to start if `/config/.keyfile` is missing or can't decrypt the stored secrets, instead of silently creating a new key that would strand every stored secret.
- Every database in a PostgreSQL cluster is dumped, plus roles (`pg_dumpall --globals-only`). A manifest in the dump directory maps each dump file to its container and database.
- **Exclude a database** from backups on the Databases page (for example an app cache that holds an exclusive lock).
- Redis dumps support `AUTH`.
- One catalog of notification events (`GET /api/notifications/events`). The UI no longer offers events the backend never sends.
- A [security policy](SECURITY.md) with private vulnerability reporting.

### Changed
- **No silent successes.** A run that misses anything (a database, a watched path, a target, unreadable files, failed discovery) is `partial`, with the reason.
- Dumps are stored uncompressed by default, so restic deduplicates them: a large database adds only its changes to each snapshot. `gzip` mode uses `--rsyncable`.
- Every job type uploads the dumps and the watched directories, so any one snapshot is a complete restore point.
- Scheduled jobs that collide wait for each other instead of being skipped.
- The dump directory keeps the newest dump of each database; dumps of removed containers age out after 7 days.
- Restores always land in `/config/restores`, so the data you protect can be mounted read-only. A restore to a read-only destination gets a clear error.
- Local storage targets on the container's own, non-persistent filesystem are rejected.
- Logs, including uvicorn's, are JSON with UTC timestamps. The 5-minute target health check logs only status changes.
- restic 0.19.1 and rclone 1.75.2, built from source with a current Go toolchain.

### Fixed
- The Docker client reconnects after a startup timeout. In 0.2.4, one timeout disabled database dumps until the container was restarted.
- Dump exit codes are checked and truncated dumps are detected. A failed dump never replaces the last good one, and dump files are published atomically.
- SQLite copies from read-only mounts no longer drop data still in the write-ahead log.
- Weekday schedules (`* * 1-5`, `* * 0`) ran a day late.
- `db_dump`, `flash` and `full` jobs now each refresh what their type says.
- The restic host name is stable, so container IDs no longer split retention groups. Old snapshots are re-labelled during weekly retention.
- Arkive's own repository and restore folders are no longer backed up when they sit inside a watched directory.
- The light theme works across the whole UI.
- The sidebar shows the running version instead of `v0.1.0`.
- The restore-plan PDF referred to a container image that doesn't exist; it now uses Docker Hub.

### Security
- **Command injection in the snapshot browser.** An authenticated API caller could pass a path that restic read as an option (`--password-command`). Because Arkive holds the Docker socket, this amounted to control of the host. User-supplied values are now passed after `--` and validated.
- **API open before setup.** Until the setup wizard ran, every API route was reachable without credentials. Now only the scans the wizard needs are open, and setup can be completed only once, even under concurrent requests.
- Dependency updates for published advisories: cryptography 50.0.2, weasyprint 70.0, jinja2 3.1.6, python-multipart 0.0.32, apprise 1.13.1, pydantic-settings 2.16.2, zod 4.6.7. restic and rclone are rebuilt with a current Go toolchain, and the image picks up Debian security updates.

If you run 0.2.x on a network others can reach, upgrade.

## [0.2.4] - 2026-03-19

### Fixed
- The verification test restore asked restic for a file by name only, without its directory, so nothing was restored. It now uses the full path.

## [0.2.3] - 2026-03-19

### Fixed
- The verification test restore recognises restic's `directory` entries and looks up to three levels deep for a file to restore.

## [0.2.2] - 2026-03-19

### Fixed
- The verification test restore looked only at the snapshot root, which holds only directories, so the file check was always skipped and the trust score stayed around 80. It now looks in subdirectories.

## [0.2.1] - 2026-03-18

### Fixed
- **Verify Now** recorded a verification run but never started it, so the run stayed `running` and the trust score showed 0.

## [0.2.0] - 2026-03-18

### Added
- **Backup verification with a trust score** (0–100) on the dashboard. Every target is verified weekly: `restic check`, a test restore of a random file with a SHA-256 comparison, and validation of database dumps. A **Verify Now** button runs it on demand, and a failed verification sends a notification.
- **Directory discovery.** A scan of `/mnt/user` suggests shares worth backing up, with sizes and priorities, and adds one with a click. Media libraries and other re-downloadable data are left out.
- Warnings on the dashboard when appdata, the flash configuration or the watched directories aren't covered by a successful backup.
- `ARKIVE_CORS_ORIGINS` to set the allowed CORS origins.

### Changed
- Images are published to Docker Hub as `islamdiaa/arkive`.
- Schedules read as plain language in setup and on the dashboard, with the cron expression alongside.
- Cron expressions are validated in setup and when a job is created or changed.
- A scheduled backup that collides with a running one is recorded as `skipped` instead of `failed`.

### Fixed
- On first boot, `/api/status` and `/api/auth/session` returned errors instead of starting setup.
- App containers such as Immich and Paperless were treated as PostgreSQL servers, so Arkive ran `pg_dump` in the app container and the run ended `partial`. Discovery now finds the actual database container.
- Database health on the dashboard stayed degraded after a successful backup.
- Status showed the container ID instead of the server's host name.
- Storage target settings kept leading and trailing spaces (for example in bucket names).
- The activity feed showed `?` icons for system, backup and target events.
- The dashboard showed 0 snapshots.
- Inside the container, Unraid was reported as a generic Linux host. It is now recognised from the mounted flash configuration.
- On mobile, the sidebar covers the page with a backdrop and closes when you navigate.

### Security
- Credentials are redacted from database-dump and subprocess error logs.

## [0.1.0] - 2026-03-10

### Added
- First public release: discovery of Docker containers and their databases with app profiles; dumps of PostgreSQL, MariaDB/MySQL, MongoDB, SQLite and Redis; encrypted restic snapshots of the dumps, watched directories and Unraid flash configuration on local disk, Backblaze B2, S3-compatible, Wasabi, SFTP, Google Drive and Dropbox targets; cron schedules and retention; notifications; a snapshot browser, granular restore and a restore-plan PDF; a setup wizard, dashboard, REST API and CLI.

[Unreleased]: https://github.com/islamdiaa/Arkive/compare/v0.8.0...HEAD
[0.8.0]: https://github.com/islamdiaa/Arkive/compare/v0.7.8...v0.8.0
[0.7.8]: https://github.com/islamdiaa/Arkive/compare/v0.7.7...v0.7.8
[0.7.7]: https://github.com/islamdiaa/Arkive/compare/v0.7.6...v0.7.7
[0.7.6]: https://github.com/islamdiaa/Arkive/compare/v0.7.5...v0.7.6
[0.7.5]: https://github.com/islamdiaa/Arkive/compare/v0.7.4...v0.7.5
[0.7.4]: https://github.com/islamdiaa/Arkive/compare/v0.7.3...v0.7.4
[0.7.3]: https://github.com/islamdiaa/Arkive/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/islamdiaa/Arkive/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/islamdiaa/Arkive/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/islamdiaa/Arkive/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/islamdiaa/Arkive/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/islamdiaa/Arkive/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/islamdiaa/Arkive/compare/v0.2.4...v0.4.0
[0.2.4]: https://github.com/islamdiaa/Arkive/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/islamdiaa/Arkive/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/islamdiaa/Arkive/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/islamdiaa/Arkive/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/islamdiaa/Arkive/compare/a4c1be7cd3f44b64dca5a30e8dd50256ccfecdf9...v0.2.0
[0.1.0]: https://github.com/islamdiaa/Arkive/tree/a4c1be7cd3f44b64dca5a30e8dd50256ccfecdf9
