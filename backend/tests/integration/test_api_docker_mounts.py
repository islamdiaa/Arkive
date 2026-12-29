"""Read-only mount inventory API regression tests."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import mount_discovery
from app.services.discovery import DiscoveryEngine
from tests.conftest import auth_headers, do_setup

pytestmark = pytest.mark.asyncio


async def test_docker_mount_inventory_requires_auth(client):
    await do_setup(client)
    assert (await client.get("/api/directories/docker-mounts")).status_code in (401, 403)


async def test_docker_mount_inventory_is_read_only(client, tmp_path):
    data = await do_setup(client)
    headers = auth_headers(data["api_key"])
    url = "/api/directories/docker-mounts"
    assert (await client.get(url, headers=headers)).status_code == 503
    watched = tmp_path / "watched"
    watched.mkdir()
    assert (
        await client.post("/api/directories", json={"path": str(watched), "label": "Keep"}, headers=headers)
    ).status_code == 201
    paths = ("/api/directories", "/api/jobs", "/api/targets")
    before = [(await client.get(path, headers=headers)).json() for path in paths]
    docker = Mock()
    docker.containers.list.return_value = []
    state = client._transport.app.state
    state.docker_client = docker
    response = await client.get(url, headers=headers)
    assert response.status_code == 200
    assert response.json()["mounts"] == []
    docker.containers.list.assert_called_once_with(all=True, ignore_removed=True)
    assert before == [(await client.get(path, headers=headers)).json() for path in paths]
    docker.containers.list.side_effect = RuntimeError("daemon unavailable")
    assert (await client.get(url, headers=headers)).status_code == 503


async def test_docker_mount_inventory_uses_unraid_discovery_rewrite(client, tmp_path, monkeypatch):
    data = await do_setup(client)
    headers = auth_headers(data["api_key"])
    share = tmp_path / "share"
    (share / "appdata" / "sonarr").mkdir(parents=True)
    docker = Mock()
    own = SimpleNamespace(
        id="arkive",
        name="arkive",
        status="running",
        attrs={
            "Mounts": [
                {"Type": "bind", "Source": "/mnt/user", "Destination": str(share)},
            ]
        },
    )
    app = SimpleNamespace(
        id="sonarr",
        name="sonarr",
        status="exited",
        attrs={
            "Mounts": [
                {"Type": "bind", "Source": "/mnt/cache/appdata/sonarr", "Destination": "/config", "RW": False},
            ]
        },
    )
    docker.containers.list.return_value = [own, app]
    monkeypatch.setattr(mount_discovery, "own_container_id", lambda: "arkive")
    state = client._transport.app.state
    state.docker_client = docker
    state.discovery = DiscoveryEngine(docker, state.config)
    url = "/api/directories/docker-mounts"
    response = await client.get(url, headers=headers)
    assert response.status_code == 200
    entry = next(m for m in response.json()["mounts"] if m["source"] == "/mnt/cache/appdata/sonarr")
    assert entry["arkive_path"] == str(share / "appdata" / "sonarr")
    assert entry["status"] == "accessible"
    assert entry["consumers"][0]["read_only"] is True
    state.platform = "linux"
    response = await client.get(url, headers=headers)
    assert response.status_code == 200
    entry = next(m for m in response.json()["mounts"] if m["source"] == "/mnt/cache/appdata/sonarr")
    assert entry["status"] == "unavailable"
