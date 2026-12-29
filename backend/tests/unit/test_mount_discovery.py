from types import SimpleNamespace
from unittest.mock import Mock

from app.services import mount_discovery as md


def mount(source, destination, kind="bind", **kwargs):
    return {"Type": kind, "Source": source, "Destination": destination, **kwargs}


def container(name, mounts, status="running", **attrs):
    return SimpleNamespace(id=name, name=name, status=status, attrs={"Mounts": mounts, **attrs})


def scan(monkeypatch, containers, protected=(), own="arkive", rewrite_path=None):
    monkeypatch.setattr(md, "own_container_id", lambda: own)
    docker = Mock()
    docker.containers.list.return_value = containers
    result = md.scan_mounts(docker, list(protected), rewrite_path)
    docker.containers.list.assert_called_once_with(all=True, ignore_removed=True)
    return result


def test_shared_stopped_file_and_volume(monkeypatch, tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "file").touch()
    (tmp_path / "volume").mkdir()
    result = scan(
        monkeypatch,
        [
            container("arkive", [mount("/host/data", str(tmp_path))]),
            container("one", [mount("/host/data/app", "/app"), mount("/host/data/file", "/file")]),
            container(
                "two",
                [mount("/host/data/app", "/shared", RW=False), mount("/host/data/volume", "/db", "volume", Name="db")],
                "exited",
            ),
        ],
    )
    entries = {item["source"]: item for item in result["mounts"]}
    assert result["container_count"] == 3
    app = entries["/host/data/app"]
    assert app["arkive_path"] == str(tmp_path / "app")
    assert app["status"] == "accessible"
    assert len(app["consumers"]) == 2
    assert app["consumers"][1]["status"] == "exited"
    assert app["consumers"][1]["read_only"] is True
    assert entries["/host/data/file"]["path_kind"] == "file"
    assert entries["/host/data/volume"]["volume_name"] == "db"


def test_no_mapping_does_not_trust_same_named_file(monkeypatch, tmp_path):
    result = scan(monkeypatch, [container("app", [mount(str(tmp_path), "/data")])])
    assert not result["mapping_verified"]
    assert result["mounts"][0]["status"] == "unavailable"


def test_system_tmpfs_protected_and_missing(monkeypatch, tmp_path):
    (tmp_path / "config").mkdir()
    result = scan(
        monkeypatch,
        [
            container("arkive", [mount("/host/data", str(tmp_path))]),
            container(
                "app",
                [
                    mount("/var/run/docker.sock", "/socket"),
                    mount("/", "/host"),
                    mount("/host/data/config", "/config"),
                    mount("/host/data/missing", "/missing"),
                ],
                HostConfig={"Tmpfs": {"/tmp": "rw"}},
            ),
        ],
        [str(tmp_path / "config")],
    )
    entries = {item["source"]: item for item in result["mounts"]}
    for path in ("/var/run/docker.sock", "/", "/host/data/config", "/host/data", ""):
        assert entries[path]["status"] == "excluded"
    assert entries["/host/data/missing"]["status"] == "unavailable"
    assert entries[""]["type"] == "tmpfs"


def test_shadowed_mount_not_misidentified():
    mappings = [("/host", "/data"), ("/other", "/data/app")]
    assert md._translate("/host/app", mappings, []) is None
    assert md._translate("/host", mappings, []) is None
    assert md._translate("/other", mappings, []) == "/data/app"
    assert md._translate("/host/tmp", mappings, ["/data/tmp"]) is None


def test_symlink_and_marker(monkeypatch, tmp_path):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / ".arkive-exclude").touch()
    (tmp_path / "alias").symlink_to(tmp_path / "repo")
    result = scan(
        monkeypatch,
        [
            container("arkive", [mount("/host", str(tmp_path))]),
            container("app", [mount("/host/repo", "/repo"), mount("/host/alias", "/alias")]),
        ],
    )
    entries = {item["source"]: item for item in result["mounts"]}
    assert entries["/host/repo"]["status"] == "excluded"
    assert entries["/host/alias"]["status"] == "unavailable"


def test_arkive_only_storage_excluded(monkeypatch, tmp_path):
    (tmp_path / "repo").mkdir()
    result = scan(monkeypatch, [container("arkive", [mount("/host/repo", str(tmp_path / "repo"))])])
    assert result["mounts"][0]["status"] == "excluded"
    assert result["mounts"][0]["consumers"][0]["is_arkive"] is True


def test_unavailable_arkive_only_volume_is_excluded(monkeypatch, tmp_path):
    result = scan(
        monkeypatch,
        [
            container(
                "arkive",
                [
                    mount(
                        "/var/lib/docker/volumes/own/_data",
                        str(tmp_path / "missing"),
                        "volume",
                        Name="own",
                    )
                ],
            )
        ],
    )
    assert result["mounts"][0]["status"] == "excluded"
    assert result["mounts"][0]["consumers"][0]["is_arkive"] is True


def test_unraid_pool_mapping_preserves_original_source(monkeypatch, tmp_path):
    from app.services.discovery import DiscoveryEngine

    (tmp_path / "appdata" / "sonarr").mkdir(parents=True)
    engine = DiscoveryEngine(Mock(), SimpleNamespace(profiles_dir=tmp_path, user_shares_path="/mnt/user"))
    result = scan(
        monkeypatch,
        [
            container("arkive", [mount("/mnt/user", str(tmp_path))]),
            container("sonarr", [mount("/mnt/cache/appdata/sonarr", "/config")]),
            container("other", [mount("/mnt/disk1/appdata/sonarr", "/data")]),
        ],
        rewrite_path=engine._rewrite_path,
    )
    entries = {item["source"]: item for item in result["mounts"]}
    for source in ("/mnt/cache/appdata/sonarr", "/mnt/disk1/appdata/sonarr"):
        assert entries[source]["arkive_path"] == str(tmp_path / "appdata" / "sonarr")
        assert entries[source]["status"] == "accessible"


def test_unraid_named_pool_uses_existing_discovery_rule(monkeypatch, tmp_path):
    from app.services.discovery import DiscoveryEngine

    (tmp_path / "appdata" / "sonarr").mkdir(parents=True)
    engine = DiscoveryEngine(Mock(), SimpleNamespace(profiles_dir=tmp_path, user_shares_path="/mnt/user"))
    exists = md.os.path.exists
    monkeypatch.setattr(
        md.os.path,
        "exists",
        lambda path: (
            str(path) == "/mnt/user/appdata/sonarr" or (str(path) != "/mnt/nvme/appdata/sonarr" and exists(path))
        ),
    )
    result = scan(
        monkeypatch,
        [
            container("arkive", [mount("/mnt/user", str(tmp_path))]),
            container("sonarr", [mount("/mnt/nvme/appdata/sonarr", "/config")]),
        ],
        rewrite_path=engine._rewrite_path,
    )
    entry = next(item for item in result["mounts"] if item["source"] == "/mnt/nvme/appdata/sonarr")
    assert entry["arkive_path"] == str(tmp_path / "appdata" / "sonarr")
    assert entry["status"] == "accessible"


def test_unraid_alias_cannot_bypass_protection_or_shadowing(monkeypatch, tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "app").mkdir()
    result = scan(
        monkeypatch,
        [
            container("arkive", [mount("/mnt/user", str(tmp_path)), mount("/other", str(tmp_path / "app"))]),
            container("app", [mount("/mnt/cache/config", "/config"), mount("/mnt/cache/app", "/app")]),
        ],
        [str(tmp_path / "config")],
        rewrite_path=lambda path: path.replace("/mnt/cache/", "/mnt/user/", 1),
    )
    entries = {item["source"]: item for item in result["mounts"]}
    assert entries["/mnt/cache/config"]["status"] == "excluded"
    assert entries["/mnt/cache/app"]["status"] == "unavailable"


def test_unraid_rewrite_does_not_replace_direct_mapping(monkeypatch, tmp_path):
    direct = tmp_path / "direct"
    share = tmp_path / "share"
    direct.mkdir()
    share.mkdir()
    result = scan(
        monkeypatch,
        [
            container("arkive", [mount("/mnt/cache/app", str(direct)), mount("/mnt/user/app", str(share))]),
            container("app", [mount("/mnt/cache/app", "/data")]),
        ],
        rewrite_path=lambda path: path.replace("/mnt/cache/", "/mnt/user/", 1),
    )
    entry = next(item for item in result["mounts"] if item["source"] == "/mnt/cache/app")
    assert entry["arkive_path"] == str(direct)


def test_unraid_rewrite_without_verified_mapping_is_unavailable(monkeypatch, tmp_path):
    result = scan(
        monkeypatch,
        [container("app", [mount("/mnt/cache/app", "/data")])],
        rewrite_path=lambda _: str(tmp_path),
    )
    assert result["mounts"][0]["status"] == "unavailable"


def test_sdk_skips_container_removed_during_listing(monkeypatch):
    from docker.errors import NotFound
    from docker.models.containers import ContainerCollection

    client = Mock()
    client.api.containers.return_value = [{"Id": "gone"}, {"Id": "remaining"}]
    collection = ContainerCollection(client=client)
    remaining = container("remaining", [mount("/host/data", "/data")])
    monkeypatch.setattr(collection, "get", Mock(side_effect=[NotFound("container removed"), remaining]))
    docker = SimpleNamespace(containers=collection)
    monkeypatch.setattr(md, "own_container_id", lambda: None)
    result = md.scan_mounts(docker, [])
    assert result["container_count"] == 1
    assert result["mounts"][0]["consumers"][0]["container"] == "remaining"
