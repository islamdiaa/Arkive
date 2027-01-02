#!/usr/bin/env python3
"""Drive the real app with real restic and rclone, inside the image.

The backend tests replace restic and rclone with fakes, so they cannot see a
backup that ends in the wrong place, leaves files out, or copies itself. This
script starts the app the way the image does, sets it up through the API and
looks at what really arrived in the repositories.

It runs inside the container and needs nothing but the image. A small stand-in
for the Docker API answers on TCP, so no Docker socket is mounted and the
container needs no network:

    docker run --rm --network none --entrypoint python \
      --tmpfs /data:mode=1777 --tmpfs /config:mode=1777 \
      -v "$PWD/scripts:/scripts:ro" <image> /scripts/app-check.py

Exit code 0 when every check passes.
"""

import http.server
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DATA = Path("/data")
CONFIG = Path("/config")
RCLONE_CONF = CONFIG / "rclone.conf"
LOG = Path("/tmp/arkive-app.log")
URL = "http://127.0.0.1:8200"
DOCKER_PORT = 2375
PASSWORD = "app-check-password"  # noqa: S105 - a throwaway container

failures: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'}  {name}", flush=True)
    if not ok:
        failures.append(name)
        print(f"      {str(detail)[:900]}", flush=True)


# --------------------------------------------------------------- Docker stand-in


def own_container_id() -> str:
    match = re.search(r"/containers/([0-9a-f]{64})/", Path("/proc/self/mountinfo").read_text())
    return match.group(1) if match else "f" * 64


def container(cid: str, name: str, mounts: list[dict] | None, state: str = "running") -> dict:
    # Env is null for an image that defines no variables.
    return {
        "Id": cid,
        "Name": f"/{name}",
        "Created": "2026-01-01T00:00:00Z",
        "State": {"Status": state, "Running": state == "running"},
        "Image": "sha256:" + "a" * 64,
        "Config": {"Image": "example/app:1", "Env": None, "Labels": {}},
        "HostConfig": {},
        "Mounts": mounts,
        "NetworkSettings": {"Networks": {}},
    }


def bind(source: str, destination: str) -> dict:
    return {"Type": "bind", "Source": source, "Destination": destination, "RW": True}


OWN = own_container_id()
CONTAINERS = {
    OWN: container(OWN, "arkive", [bind("/host/data", "/data")]),
    "a" * 64: container("a" * 64, "app", [bind("/host/data/app", "/config"), bind("/host/other", "/other")]),
    "b" * 64: container("b" * 64, "stopped", None, "exited"),
    # Two containers with a database, in folders that Arkive sees under the same path.
    "c" * 64: container("c" * 64, "notes", [bind("/data/apps/notes", "/config")]),
    "e" * 64: container("e" * 64, "books", [bind("/data/apps/books", "/config")]),
    "f" * 64: container("f" * 64, "closed", [bind("/data/apps/closed", "/config")]),
}
DATABASES = {"notes/notes.db": 3000, "books/books.db": 40, "closed/closed.db": 2000}


class DockerApi(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        path = re.sub(r"^/v[\d.]+", "", path)
        inspected = re.fullmatch(r"/containers/(\w+)/json", path)
        status, body = 200, None
        if path == "/version":
            body = {"Version": "28.0", "ApiVersion": "1.44", "MinAPIVersion": "1.24", "Os": "linux", "Arch": "amd64"}
        elif path == "/info":
            body = {"Name": "app-check", "OperatingSystem": "test"}
        elif path == "/_ping":
            body = "OK"
        elif path == "/containers/json":
            # The last one is gone by the time it is inspected, as on a busy host.
            listed = [] if "filters" in query and "label" in query else [*CONTAINERS, "d" * 64]
            body = [{"Id": cid, "Names": ["/x"], "Image": "x"} for cid in listed]
        elif inspected and inspected.group(1) in CONTAINERS:
            body = CONTAINERS[inspected.group(1)]
        else:
            status, body = 404, {"message": "no such object"}
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


# --------------------------------------------------------------- the app


class App:
    def __init__(self) -> None:
        self.key = ""
        self.env = {
            **os.environ,
            "DOCKER_HOST": f"tcp://127.0.0.1:{DOCKER_PORT}",
            "ARKIVE_USER_SHARES_PATH": str(DATA),
        }
        self.start()

    def start(self) -> None:
        command = [sys.executable, "-m", "uvicorn", "app.main:app", "--port", "8200"]
        self.process = subprocess.Popen(command, env=self.env, stdout=LOG.open("a"), stderr=subprocess.STDOUT)
        for _ in range(60):
            try:
                urllib.request.urlopen(f"{URL}/api/status", timeout=2)
                return
            except OSError:
                time.sleep(1)
        sys.exit("The app did not start:\n" + LOG.read_text()[-3000:])

    def call(self, method: str, path: str, body: object = None) -> tuple[int, object]:
        request = urllib.request.Request(
            f"{URL}/api{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "X-API-Key": self.key},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    def kill(self) -> None:
        self.process.kill()
        self.process.wait()

    def run_job(self, job_id: str) -> dict:
        status, started = self.call("POST", f"/jobs/{job_id}/run")
        if status != 202:
            return {"status": "not started", "error_message": f"{status} {started}", "targets": []}
        for _ in range(120):
            time.sleep(1)
            _, run = self.call("GET", f"/jobs/runs/{started['run_id']}")
            if isinstance(run, dict) and run.get("status") not in ("running", "pending", "queued", None):
                return run
        return {"status": "timed out", "error_message": "", "targets": []}


def snapshot_files(remote: str) -> set[str]:
    """Paths of the files in the newest snapshot, read with restic itself."""
    env = {**os.environ, "RCLONE_CONFIG": str(RCLONE_CONF), "RESTIC_PASSWORD": PASSWORD}
    command = ["restic", "-r", f"rclone:{remote}:srv/arkive-backups", "ls", "latest", "--json", "--no-lock"]
    listing = subprocess.run(command, capture_output=True, text=True, env=env)
    if listing.returncode != 0:
        return {f"restic failed: {listing.stderr[-300:]}"}
    return {entry["path"] for entry in map(json.loads, listing.stdout.splitlines()) if entry.get("type") == "file"}


def target_status(run: dict) -> dict[str, str]:
    return {target["target_id"]: target["status"] for target in run.get("targets", [])}


# --------------------------------------------------------------- the checks


def leave_closed_wal_database(path: Path) -> None:
    """What an app can leave behind, seen through a read-only mount: the
    database in write-ahead-log mode, an empty -wal and a -shm nobody uses."""
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.close()
    Path(f"{path}-wal").touch()
    Path(f"{path}-shm").write_bytes(bytes(32768))
    for file in path.parent.iterdir():
        file.chmod(0o444)
    path.parent.chmod(0o555)


def create_data() -> None:
    wanted = ("keep.txt", "sub/keep.txt", "logs/new.txt")
    excluded = ("app.log", "cache/a.bin", "sub/cache/b.bin", "logs/x/old1.txt")
    for name in (*wanted, *excluded):
        path = DATA / "app" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    for name in ("backups", "vault"):
        (DATA / name).mkdir()
    for name, rows in DATABASES.items():
        path = DATA / "apps" / name
        path.parent.mkdir(parents=True)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
            db.executemany("INSERT INTO t (v) VALUES (?)", [("x" * 300,) for _ in range(rows)])
    leave_closed_wal_database(DATA / "apps" / "closed" / "closed.db")


def check_docker_host(app: App) -> None:
    check("the app starts with DOCKER_HOST and no socket", not Path("/var/run/docker.sock").exists())
    status, inventory = app.call("GET", "/directories/docker-mounts")
    mounts = {m["source"]: m for m in inventory["mounts"]} if status == 200 else {}
    check("mount inventory skips a vanished container", status == 200 and inventory["container_count"] == 6, inventory)
    check(
        "a mapped mount is accessible, an unmapped one is not",
        mounts.get("/host/data/app", {}).get("arkive_path") == f"{DATA}/app"
        and mounts["/host/data/app"]["status"] == "accessible"
        and mounts.get("/host/other", {}).get("status") == "unavailable",
        mounts,
    )


def check_remotes_and_exclusions(app: App) -> None:
    hidden = subprocess.run(["rclone", "obscure", "x"], capture_output=True, text=True, check=True).stdout.strip()
    original = (
        "[container]\ntype = local\n\n"
        f"[share]\ntype = alias\nremote = {DATA}/backups\n\n"
        f"[vault]\ntype = crypt\nremote = {DATA}/vault\npassword = {hidden}\n"
    )
    RCLONE_CONF.write_text(original)

    def target(remote: str) -> dict:
        return {"name": remote, "type": "rclone", "config": {"remote_name": remote, "remote_path": "srv"}}

    status, answer = app.call("POST", "/targets", target("container"))
    check("a remote inside the container is refused", status == 422 and "not persistent" in str(answer), answer)
    ids = {}
    for remote in ("share", "vault"):
        status, answer = app.call("POST", "/targets", target(remote))
        check(f"{remote}: target created", status == 201, answer)
        ids[remote] = answer["id"] if status == 201 else ""

    for directory in app.call("GET", "/directories")[1]["directories"]:
        app.call("DELETE", f"/directories/{directory['id']}")
    patterns = ["*.log", "cache/", "app/logs/**/old?.txt"]
    body = {"path": str(DATA), "label": "data", "exclude_patterns": patterns}
    status, directory = app.call("POST", "/directories", body)
    check("directory with exclusions added", status in (200, 201), directory)
    job = next(j["id"] for j in app.call("GET", "/jobs")[1]["items"] if j["type"] == "full")

    run = app.run_job(job)
    check(
        "a repository hidden in a watched directory is reported",
        run["status"] == "partial" and "every backup copies the repository" in run["error_message"],
        run,
    )
    body = {**body, "enabled": True, "exclude_patterns": [*patterns, "./vault/"]}
    status, answer = app.call("PUT", f"/directories/{directory['id']}", body)
    check("the exclusion can be added later", status == 200, answer)
    run = app.run_job(job)
    check("the run is clean afterwards", run["status"] == "success", run)
    check("both remotes got a snapshot", set(target_status(run).values()) == {"success"}, run)
    for remote in ("share", "vault"):
        files = snapshot_files(remote)
        prefix = f"{DATA}/app/"
        found = {path.removeprefix(prefix) for path in files if path.startswith(prefix)}
        check(f"{remote}: exactly the wanted files", found == {"keep.txt", "sub/keep.txt", "logs/new.txt"}, files)
        check(f"{remote}: no repository inside the snapshot", not any("arkive-backups" in p for p in files), files)

    def repository_size() -> int:
        return sum(path.stat().st_size for path in (DATA / "backups").rglob("*") if path.is_file())

    before = repository_size()
    for _ in range(2):
        app.run_job(job)
    grown = repository_size() - before
    check("the repository does not grow without new data", grown < 60_000, f"{grown} bytes in two runs")
    check("rclone.conf is unchanged", RCLONE_CONF.read_text() == original)

    RCLONE_CONF.write_text(original.replace(f"remote = {DATA}/backups", "remote = /lost"))
    run = app.run_job(job)
    statuses = target_status(run)
    check(
        "a remote that later leads into the container fails, the other one still runs",
        statuses.get(ids["share"]) == "failed"
        and statuses.get(ids["vault"]) == "success"
        and not Path("/lost").exists(),
        run,
    )
    RCLONE_CONF.write_text(original)
    status, answer = app.call("DELETE", f"/targets/{ids['share']}")
    check("deleting a target keeps the remote", status == 200 and RCLONE_CONF.read_text() == original, answer)


def check_exports(app: App) -> None:
    time.sleep(1)  # the API lists the newest job first; the export has to be newer than the setup's jobs
    body = {"name": "Export", "type": "db_export", "schedule": "0 5 * * *", "targets": [], "directories": []}
    status, job = app.call("POST", "/jobs", body)
    check("export job created", status == 201, job)
    root = CONFIG / "exports" / job["id"]
    ready = root / "ready"

    def sets() -> list[Path]:
        return sorted(path for path in ready.iterdir() if (path / "arkive-dumps-manifest.json").is_file())

    run = app.run_job(job["id"])
    check("the export succeeds and uploads nothing", run["status"] == "success" and not run["targets"], run)
    names = {d["container_name"] for d in run.get("databases", []) if d["status"] == "success"}
    check("every database is found and dumped", names == {"notes", "books", "closed"}, run)
    check("a closed WAL database on a read-only mount is copied at once", run["duration_seconds"] < 60, run)

    # What the guide tells people to do with it: an external tool copies "ready".
    env = {**os.environ, "RESTIC_REPOSITORY": "/tmp/external", "RESTIC_PASSWORD": "external"}
    for command in (["init"], ["backup", str(ready)], ["restore", "latest", "--target", "/tmp/restored"]):
        subprocess.run(["restic", "--quiet", *command], env=env, check=True, stdout=subprocess.DEVNULL)
    rows = set()
    for path in Path("/tmp/restored").rglob("*"):
        if path.is_file() and path.suffix != ".json":
            db = sqlite3.connect(path)
            check(f"restored {path.name} is intact", db.execute("PRAGMA integrity_check").fetchone() == ("ok",))
            rows.add(db.execute("SELECT count(*) FROM t").fetchone()[0])
    check("the external copy holds every row", rows == set(DATABASES.values()), rows)

    before = {run["id"] for run in app.call("GET", "/jobs/runs")[1]["items"]}
    command = [sys.executable, "-m", "app.cli", "--api-key", app.key, "--url", URL, "backup", "--now"]
    cli = subprocess.run(command, env=app.env, capture_output=True, text=True)
    for _ in range(60):
        time.sleep(1)
        started = [run for run in app.call("GET", "/jobs/runs")[1]["items"] if run["id"] not in before]
        if started and started[0]["status"] != "running":
            break
    kinds = [run["job_type"] for run in started]
    check(
        "'arkive backup --now' starts a backup, not the export", len(kinds) == 1 and kinds != ["db_export"], cli.stdout
    )

    # Every state that an interrupted clean-up can leave behind.
    for folder in (root / ".staging", root / ".pruning"):
        for state in ("half deleted", "only the marker", "empty"):
            folder.mkdir()
            if state != "empty":
                (folder / ".arkive-export").touch()
            if state == "half deleted":
                (folder / "0123abcd").mkdir()
                (folder / "0123abcd" / "part.db").write_text("x")
            run = app.run_job(job["id"])
            recovered = run["status"] == "success" and len(sets()) == 2 and not folder.exists()
            check(f"the next export recovers from {folder.name} ({state})", recovered, run)
    for wait in (0.5, 1.5):
        app.call("POST", f"/jobs/{job['id']}/run")
        time.sleep(wait)
        app.kill()
        whole = len(sets()) == len([path for path in ready.iterdir() if not path.name.startswith(".")])
        app.start()
        run = app.run_job(job["id"])
        check(
            f"killed after {wait} s: only whole sets, the next export works", whole and run["status"] == "success", run
        )

    gone = CONTAINERS.pop("e" * 64)
    kept = sets()
    run = app.run_job(job["id"])
    held = run["status"] == "partial" and "books" in run["error_message"] and sets() == kept
    check("a vanished database holds the export back and is named", held, run)
    CONTAINERS["e" * 64] = gone
    status, answer = app.call("DELETE", f"/jobs/{job['id']}")
    check("deleting the job keeps the files", status == 200 and str(root) in str(answer) and sets() == kept, answer)


def check_failed_scan(app: App) -> None:
    """A container that can't be read must not drop out of the backup unnoticed."""
    job = next(j["id"] for j in app.call("GET", "/jobs")[1]["items"] if j["type"] == "full")
    mounts = CONTAINERS["c" * 64]["Mounts"]
    CONTAINERS["c" * 64]["Mounts"] = [None]
    run = app.run_job(job)
    CONTAINERS["c" * 64]["Mounts"] = mounts
    named = "container notes could not be scanned" in (run["error_message"] or "")
    check("a container that can't be scanned is named, the run is partial", run["status"] == "partial" and named, run)
    check("its last dump stays", any("notes" in path.name for path in (CONFIG / "dumps").iterdir()))
    run = app.run_job(job)
    check("the next run is clean again", run["status"] == "success", run)


def main() -> int:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", DOCKER_PORT), DockerApi)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    create_data()
    app = App()
    try:
        status, answer = app.call("POST", "/auth/setup", {"encryption_password": PASSWORD})
        check("setup", status in (200, 201), answer)
        if failures:
            return 1
        app.key = answer["api_key"]
        # The test disk is smaller than Arkive's default minimum.
        for setting in ("min_disk_space_bytes", "warn_disk_space_bytes"):
            app.call("PUT", f"/settings/{setting}", {"value": "1000000"})
        check_docker_host(app)
        check_remotes_and_exclusions(app)
        check_exports(app)
        check_failed_scan(app)
        log = LOG.read_text()
        check("no traceback in the app's log", "Traceback" not in log, log[log.rfind("Traceback") :])
    finally:
        app.process.terminate()
    print(f"\n{len(failures)} check(s) failed: {failures}" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
