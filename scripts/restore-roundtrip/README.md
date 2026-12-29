# Restore round trip (real engines)

`restore_roundtrip.py` checks that what Arkive backs up can actually be put
back, using real database servers and a real Arkive instance:

1. starts a throwaway Docker-in-Docker daemon (nothing on the host is
   discovered, dumped, or swept by the Arkive under test)
2. starts the fixtures: Postgres 16 and 17, MariaDB 11.4 (with and without
   `MARIADB_DATABASE`), LinuxServer's MariaDB image (`latest`), MySQL 8.4, an
   app that holds SQLite databases open in WAL mode and has full-text tables
   with its own tokenizer, and Redis 7.4 and 6.2
   with the append-only file and 8.0 without it
3. sets Arkive up through its API and runs the `full` backup job
4. restores `/config/dumps` from the snapshot through the restore API
5. follows the database steps of the restore plan Arkive generates
   (`restore-plan.html`) into fresh servers, then compares data, owners,
   grants, roles, extensions, large objects, encodings, routines, events and
   the second database of each server with the source. For MariaDB and MySQL
   the fresh server is created with the same `MYSQL_USER` environment as the
   source but a different root password; after the plan's accounts step,
   every application account must have the same `SHOW CREATE USER` (password
   hash included) and `SHOW GRANTS` as on the source, log in with its
   original password and be refused what it was not granted, while root,
   the system accounts and the MariaDB healthcheck stay as the new server
   created them. In LinuxServer's image `root@localhost` has no password and
   refuses the one from the environment, so that server covers Arkive's
   fallback to a login without one. The accounts step is also run from a
   folder without an accounts dump (what a restore holds when Arkive had no
   root password), where it must say so and succeed. For Redis, the plan's steps run against
   fresh servers that already hold other data (and their own append-only
   files), and the data must survive a restart
6. runs a restore drill and expects every database to pass
7. gives a MariaDB user, and a database name in a MySQL grant, a line break
   and runs the backup again: the accounts dumps of those servers must fail
   (run `partial`) and keep their previous files

Each check prints `PASS`/`FAIL`; the exit status is 0 only when all passed.

```sh
docker build -t arkive-rt:dev .
python3 scripts/restore-roundtrip/restore_roundtrip.py --image arkive-rt:dev
# test backend changes without rebuilding the image:
python3 scripts/restore-roundtrip/restore_roundtrip.py --image arkive-rt:dev --live-code
# keep the environment, rerun against it, remove it:
python3 scripts/restore-roundtrip/restore_roundtrip.py --image arkive-rt:dev --live-code --keep
python3 scripts/restore-roundtrip/restore_roundtrip.py --image arkive-rt:dev --reuse --keep
python3 scripts/restore-roundtrip/restore_roundtrip.py --down
```

Requirements: Python 3.9+, a Docker host that can run a privileged
`docker:dind` container, and network access to pull the fixture images
(about 2 GB; `--load-local-images` copies them from the host instead). A run
takes 10-20 minutes. Everything it creates is named after `--prefix`
(default `arkive-rt`) and lives in `--workdir` (default `/tmp/<prefix>`); the
API listens on `--port` (default 8320) inside the Arkive container only, and
the harness calls it from there, so no port is published on the host. The workdir must be new or
empty: the harness marks it with a `.arkive-restore-roundtrip` file, refuses a
non-empty directory without that marker, and teardown deletes only a marked
directory (its contents are removed as root).

It is not part of the CI workflow that every pull request must pass: it needs
a privileged container and pulls several database images. The "Release tests"
workflow (`.github/workflows/release-tests.yml`) runs it, the guided round trip
below and the upgrade-path test on a hosted runner, for pull requests that
touch the image, the schema, the dump and restore code or the version files,
and on demand from the Actions tab. The problems it found are covered by unit tests
(`backend/tests/unit/test_restore_roundtrip_findings.py` and the
"Real-engine findings" section of `test_restore_drill.py`).

## Guided restore round trip (MongoDB and Redis)

`guided_roundtrip.py` runs guided restores against real engines in the same
kind of throwaway Docker-in-Docker daemon, without publishing any port on the
host (the API is called from inside the Arkive container):

- MongoDB 8.0 with a root login and `MONGO_INITDB_DATABASE` (one database is
  restored; another database on the server must stay as it is), MongoDB 8.0
  without a login (the whole server) and a single-node MongoDB 7.0 replica
  set: write data, back up, change it, restore through the API, compare,
  undo through the API, compare again;
- Redis 7.4 with the append-only file and a password, Redis 8.0 without it
  and Redis 6.2 with the single-file append-only file: the harness runs the
  steps Arkive returns exactly as written, restarts Redis to prove the data is
  persisted the way Redis loads it next time, then runs the same steps with
  the safety copy to go back.

```sh
python3 scripts/restore-roundtrip/guided_roundtrip.py --image arkive-rt:dev --live-code
```

It uses `--prefix` (default `arkive-grt`) and `--workdir` with the same
ownership marker and teardown rules as `restore_roundtrip.py`.
