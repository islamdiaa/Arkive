"""Test the actual startup validation without contacting Docker."""

from pathlib import Path
from unittest.mock import patch

import pytest


def _run_startup_validation(dev_mode: bool, docker_exists: bool, which_map: dict, docker_host: str = "") -> bool:
    from app.main import _validate_startup

    with (
        patch.dict("os.environ", {"DOCKER_HOST": docker_host}),
        patch("app.services.docker_client.Path.exists", return_value=docker_exists),
        patch("app.main.Path.mkdir"),
        patch("app.main.shutil.which", side_effect=which_map.get),
    ):
        return _validate_startup(Path("/unused-test-config"), dev_mode)


# ---------------------------------------------------------------------------
# Test: dev_mode=1 allows startup without docker.sock
# ---------------------------------------------------------------------------


def test_dev_mode_allows_missing_docker_socket():
    """When ARKIVE_DEV_MODE=1, missing docker.sock only warns — no SystemExit."""
    # Should not raise
    _run_startup_validation(
        dev_mode=True,
        docker_exists=False,
        which_map={"restic": "/usr/bin/restic", "rclone": "/usr/bin/rclone", "sqlite3": None},
    )


def test_dev_mode_allows_missing_restic():
    """When ARKIVE_DEV_MODE=1, missing restic only warns — no SystemExit."""
    _run_startup_validation(
        dev_mode=True,
        docker_exists=True,
        which_map={"restic": None, "rclone": "/usr/bin/rclone", "sqlite3": None},
    )


def test_dev_mode_allows_missing_rclone():
    """When ARKIVE_DEV_MODE=1, missing rclone only warns — no SystemExit."""
    _run_startup_validation(
        dev_mode=True,
        docker_exists=True,
        which_map={"restic": "/usr/bin/restic", "rclone": None, "sqlite3": None},
    )


def test_dev_mode_all_missing_does_not_raise():
    """When ARKIVE_DEV_MODE=1, all deps missing — still no SystemExit."""
    _run_startup_validation(
        dev_mode=True,
        docker_exists=False,
        which_map={"restic": None, "rclone": None, "sqlite3": None},
    )


# ---------------------------------------------------------------------------
# Test: dev_mode=0 raises SystemExit without docker.sock
# ---------------------------------------------------------------------------


def test_production_mode_raises_on_missing_docker_socket():
    """When ARKIVE_DEV_MODE=0, missing docker.sock raises SystemExit."""
    with pytest.raises(SystemExit) as exc_info:
        _run_startup_validation(
            dev_mode=False,
            docker_exists=False,
            which_map={"restic": "/usr/bin/restic", "rclone": "/usr/bin/rclone", "sqlite3": "/usr/bin/sqlite3"},
        )
    assert "Docker socket" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Test: dev_mode=0 raises SystemExit without restic binary
# ---------------------------------------------------------------------------


def test_production_mode_raises_on_missing_restic():
    """When ARKIVE_DEV_MODE=0, missing restic binary raises SystemExit."""
    with pytest.raises(SystemExit) as exc_info:
        _run_startup_validation(
            dev_mode=False,
            docker_exists=True,
            which_map={"restic": None, "rclone": "/usr/bin/rclone", "sqlite3": "/usr/bin/sqlite3"},
        )
    assert "restic" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Test: dev_mode=0 raises SystemExit without rclone binary
# ---------------------------------------------------------------------------


def test_production_mode_raises_on_missing_rclone():
    """When ARKIVE_DEV_MODE=0, missing rclone binary raises SystemExit."""
    with pytest.raises(SystemExit) as exc_info:
        _run_startup_validation(
            dev_mode=False,
            docker_exists=True,
            which_map={"restic": "/usr/bin/restic", "rclone": None, "sqlite3": "/usr/bin/sqlite3"},
        )
    assert "rclone" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Test: production mode with all deps present — no SystemExit
# ---------------------------------------------------------------------------


def test_production_mode_all_present_does_not_raise():
    """When all deps are present, production mode does not raise."""
    _run_startup_validation(
        dev_mode=False,
        docker_exists=True,
        which_map={"restic": "/usr/bin/restic", "rclone": "/usr/bin/rclone", "sqlite3": "/usr/bin/sqlite3"},
    )


# ---------------------------------------------------------------------------
# Test: sqlite3 is always optional (even in production)
# ---------------------------------------------------------------------------


def test_sqlite3_optional_in_production():
    """sqlite3 being missing never causes SystemExit even in production."""
    _run_startup_validation(
        dev_mode=False,
        docker_exists=True,
        which_map={"restic": "/usr/bin/restic", "rclone": "/usr/bin/rclone", "sqlite3": None},
    )


@pytest.mark.parametrize("docker_host", ["tcp://socket-proxy:2375", "unix:///run/user/1000/docker.sock"])
@pytest.mark.parametrize("dev_mode", [False, True])
def test_explicit_docker_host_without_default_socket(docker_host, dev_mode):
    assert (
        _run_startup_validation(
            dev_mode=dev_mode,
            docker_exists=False,
            which_map={"restic": "/usr/bin/restic", "rclone": "/usr/bin/rclone"},
            docker_host=docker_host,
        )
        is True
    )


def test_dev_mode_without_endpoint_returns_false():
    assert _run_startup_validation(dev_mode=True, docker_exists=False, which_map={}) is False


def test_default_socket_returns_true():
    assert _run_startup_validation(dev_mode=True, docker_exists=True, which_map={}) is True


def test_docker_host_does_not_skip_binary_validation():
    with pytest.raises(SystemExit, match="restic"):
        _run_startup_validation(
            dev_mode=False,
            docker_exists=False,
            which_map={},
            docker_host="tcp://socket-proxy:2375",
        )
