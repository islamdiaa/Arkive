"""Named rclone remote path validation, shared by API and repository construction."""

import pytest

from app.services.repo_paths import build_repo_path, existing_remote, existing_remote_location


@pytest.mark.parametrize("path", ["", "zerobyte/db", "snapshots/arkive-backups", "nas//"])
def test_exact_location_is_independent_of_arkive_subdirectory(path):
    config = {"remote_name": "koofr", "remote_path": path}
    assert existing_remote_location(config) == ("koofr", path)
    target = {"id": "internal", "type": "rclone", "config": config}
    prefix = path.rstrip("/") + "/" if path else ""
    assert build_repo_path(target) == f"rclone:koofr:{prefix}arkive-backups"


@pytest.mark.parametrize("path,expected", [("", "arkive-backups"), ("backup/arkive", "backup/arkive/arkive-backups")])
def test_repository_uses_remote_not_target_id(path, expected):
    target = {"id": "internal-id", "type": "rclone", "config": {"remote_name": "pcloud", "remote_path": path}}
    assert build_repo_path(target) == f"rclone:pcloud:{expected}"


@pytest.mark.parametrize("name", ["", ":s3", "pcloud,token=x", "pcloud:foo", "pcloud\nssh=x", "--flag", None])
def test_invalid_remote_name(name):
    with pytest.raises(ValueError):
        existing_remote({"remote_name": name})


@pytest.mark.parametrize("path", ["../escape", "a/../b", "a/./b", "/absolute", "a:b", "a\\b", "a\nb", "a;cmd", None])
def test_invalid_remote_directory(path):
    with pytest.raises(ValueError):
        existing_remote_location({"remote_name": "pcloud", "remote_path": path})
    with pytest.raises(ValueError):
        build_repo_path({"type": "rclone", "config": {"remote_name": "pcloud", "remote_path": path}})
