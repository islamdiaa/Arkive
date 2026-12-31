"""Scoped file exclusions, including a real Restic round trip when installed."""

import os
import shutil
import subprocess

import pytest
from pydantic import ValidationError

from app.models.discovery import DirectoryCreate
from app.utils.directory_excludes import (
    clear_legacy_suggested_patterns,
    filter_explicit_sources,
    normalize_directory_patterns,
    scoped_directory_excludes,
)


@pytest.mark.parametrize(
    ("patterns", "expected"),
    [
        (["*.log"], []),
        (["cache/", "*.log"], []),
        (["thumbs/", "*.log", "cache/"], []),
        (["cache/", "thumbs/"], ["cache/", "thumbs/"]),
        (["*.log", "cache/", "custom/"], ["*.log", "cache/", "custom/"]),
        (["*.log", "*.log"], ["*.log", "*.log"]),
        ([" *.log"], [" *.log"]),
        (["[Cc]ache"], ["[Cc]ache"]),
        (["*.log", 1], ["*.log", 1]),
        ("*.log", "*.log"),
        (None, None),
    ],
)
def test_clear_only_exact_legacy_suggested_sets(patterns, expected):
    assert clear_legacy_suggested_patterns(patterns) == expected


def test_scoped_relative_patterns():
    assert scoped_directory_excludes(
        "/data/app-a/", ["*.log", "cache/", "./data/", "db/tmp", "logs/**/old?.txt", "*.log", " "]
    ) == [
        "/data/app-a/**/*.log",
        "/data/app-a/**/cache",
        "/data/app-a/data",
        "/data/app-a/db/tmp",
        "/data/app-a/logs/**/old?.txt",
    ]


def test_literal_watched_path_and_root():
    assert scoped_directory_excludes("/data/app[1]*?", ["*.log"]) == [r"/data/app\[1\]\*\?/**/*.log"]
    assert scoped_directory_excludes("/", ["./tmp/"]) == ["/tmp"]
    assert scoped_directory_excludes("//data/app-a", ["./tmp"]) == ["/data/app-a/tmp"]


def test_normalization_and_api_model():
    assert normalize_directory_patterns(["  *.log ", "", "cache/", "*.log"]) == ["*.log", "cache/"]
    body = DirectoryCreate(path="/data/app-a", label="A", exclude_patterns=[" *.log ", "*.log"])
    assert body.exclude_patterns == ["*.log"]
    assert DirectoryCreate(path="/data/app-a", label="A").exclude_patterns == []


@pytest.mark.parametrize(
    "pattern",
    ["/etc", "../app-b", "foo/../../bar", "!*.log", "./!file", "./", "**", "**/**", "a//b", "a**b", "[", "a\\b", "a\n"],
)
def test_invalid_patterns_rejected(pattern):
    with pytest.raises(ValueError):
        scoped_directory_excludes("/data/app-a", [pattern])
    with pytest.raises(ValidationError):
        DirectoryCreate(path="/data/app-a", label="A", exclude_patterns=[pattern])


@pytest.mark.parametrize("patterns", [None, "*.log", {"pattern": "*.log"}, [1]])
def test_invalid_stored_pattern_list_rejected(patterns):
    with pytest.raises(ValueError):
        scoped_directory_excludes("/data/app-a", patterns)


def test_explicit_sources_under_excluded_paths_are_removed():
    paths = [
        "/data",
        "/data/app-a",
        "/data/app-a/cache",
        "/data/app-a/cache/sub",
        "/data/app-a/nested/cache/item",
        "/data/app-a/data",
        "/data/app-a/nested/data",
        "/data/app-a/logs/sub/old1.txt",
        "/data/app-a/logs/old2.txt",
        "/data/app-a/logs/new.txt",
        "/data/app-a-copy/cache",
        "/data/app-b/cache",
        "/data/app-a/cache-other",
    ]
    rules = [("/data/app-a", ["cache/", "./data/", "logs/**/old?.txt"])]
    assert filter_explicit_sources(paths, rules) == [
        "/data",
        "/data/app-a",
        "/data/app-a/nested/data",
        "/data/app-a/logs/new.txt",
        "/data/app-a-copy/cache",
        "/data/app-b/cache",
        "/data/app-a/cache-other",
    ]
    assert filter_explicit_sources(["relative"], []) == ["relative"]
    assert filter_explicit_sources(["relative"], [("/data/app-a", [])]) == ["relative"]
    assert filter_explicit_sources(["/", "/tmp", "/var/tmp"], [("/", ["./tmp"])]) == ["/", "/var/tmp"]
    assert filter_explicit_sources(["/data/app[1]/data", "/data/app1/data"], [("/data/app[1]", ["data/"])]) == [
        "/data/app1/data"
    ]


@pytest.mark.skipif(shutil.which("restic") is None, reason="Restic executable not installed")
def test_real_restic_backup_and_restore(tmp_path):
    """Use overlapping sources, a sibling, and a literal metacharacter in a root."""
    source = tmp_path / "source"
    app_a = source / "app[1]"
    app_b = source / "app1"
    repo = tmp_path / "repo"
    restore = tmp_path / "restore"
    for app in (app_a, app_b):
        for name in (
            "config.yaml",
            "data/value.txt",
            "nested/data/value.txt",
            "debug.log",
            "nested/debug.log",
            "nested/cache/value.txt",
            "logs/sub/old1.txt",
            "logs/keep.txt",
            "global.tmp",
        ):
            path = app / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{app.name}: {name}")

    env = {**os.environ, "RESTIC_PASSWORD": "temporary-test-repository", "RESTIC_CACHE_DIR": str(tmp_path / "cache")}

    def restic(*args):
        return subprocess.run(
            ["restic", "-r", str(repo), *args], env=env, check=True, capture_output=True, text=True, timeout=60
        ).stdout

    restic("init")
    patterns = ["./data/", "*.log", "cache/", "logs/**/old?.txt"]
    filters = scoped_directory_excludes(str(app_a), patterns)
    flags = [arg for pattern in ["*.tmp", *filters] for arg in ("--exclude", pattern)]
    sources = [str(source), str(app_a), str(app_a / "data"), str(app_a / "debug.log")]
    restic("backup", *flags, "--", *filter_explicit_sources(sources, [(str(app_a), patterns)]))
    restic("check", "--read-data")
    restic("restore", "latest", "--target", str(restore))
    restored_a = restore / app_a.relative_to("/")
    restored_b = restore / app_b.relative_to("/")
    expected_a = {"config.yaml", "nested/data/value.txt", "logs/keep.txt"}
    expected_b = {str(p.relative_to(app_b)) for p in app_b.rglob("*") if p.is_file()} - {"global.tmp"}
    for original, restored, expected in ((app_a, restored_a, expected_a), (app_b, restored_b, expected_b)):
        assert {str(p.relative_to(restored)) for p in restored.rglob("*") if p.is_file()} == expected
        for name in expected:
            assert (restored / name).read_bytes() == (original / name).read_bytes()
    assert not (restored_a / "data").exists()
