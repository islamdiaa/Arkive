"""
Shared fixtures for Arkive v3 test suite.

Provides:
- Async test client with isolated temp database and config directory
- Helper to run initial setup (returns API key)
- Auth header builder
- Mock Docker client fixture
- Mock config fixture
- Daemon thread cleanup to prevent aiosqlite hangs
"""

import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

SLOW_DIR_MARKERS = {
    "tests/cloud_providers/": ("provider", "slow"),
    "tests/docker_integration/": ("docker", "slow"),
}

LIVE_PATH_MARKERS = {
    "tests/runtime_qa_api.py": ("live", "slow"),
    "tests/runtime_qa_cli.py": ("live", "slow"),
}


# ---------------------------------------------------------------------------
# pytest-forked compatibility with pytest >= 9.2
# ---------------------------------------------------------------------------
#
# pytest 9.2 stores a report's node id as ``TestReport._id`` (a ``NodeId``
# dataclass) behind a ``nodeid`` property. pytest-forked 1.7.5 sends reports
# from the child to the parent with ``marshal.dumps(rep.__dict__)``, which
# cannot encode a ``NodeId``: the child dies with ValueError and every
# ``@pytest.mark.forked`` test is reported as "EXITED with status 3". Send the
# node id as the ``nodeid`` string instead, as pytest's own report
# serialization does; ``TestReport(nodeid=...)`` rebuilds the ``NodeId``.


def _patch_pytest_forked_serialization() -> None:
    try:
        import pytest_forked
    except ImportError:
        return
    original = pytest_forked.serialize_report
    if getattr(original, "_arkive_nodeid_compat", False):
        return

    def serialize_report(rep):
        d = original(rep)
        if "_id" in d:
            d["nodeid"] = str(d.pop("_id"))
        return d

    serialize_report._arkive_nodeid_compat = True
    pytest_forked.serialize_report = serialize_report


_patch_pytest_forked_serialization()


# ---------------------------------------------------------------------------
# Stray files from mocked configs
# ---------------------------------------------------------------------------

_MOCK_ARTIFACT_PREFIX = "<MagicMock"
_TRACE_ARTIFACTS = os.environ.get("ARKIVE_TRACE_MOCK_ARTIFACTS") == "1"


def _mock_artifacts() -> set[str]:
    return {p.name for p in Path.cwd().iterdir() if p.name.startswith(_MOCK_ARTIFACT_PREFIX)}


_artifacts_at_start = _mock_artifacts()


@pytest.fixture(autouse=True)
def _trace_mock_path_artifacts():
    """With ARKIVE_TRACE_MOCK_ARTIFACTS=1 (and no -n), fail the test that
    creates a file named after a MagicMock — code under test opened
    ``config.<path>`` on a mocked config with no real path. Off by default:
    concurrent pytest processes share the working directory."""
    if not _TRACE_ARTIFACTS:
        yield
        return
    before = _mock_artifacts()
    yield
    created = sorted(_mock_artifacts() - before)
    if created:
        pytest.fail(f"test created files from mocked config paths: {created}")


# ---------------------------------------------------------------------------
# Local-target persistence check
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session", autouse=True)
def _neutralize_ephemeral_path_check():
    """Tests run inside a container where tmp_path sits on the overlay root,
    which the local-target validation correctly flags as non-persistent. Treat
    every path as persistent for the whole session (session scope so that
    module-scoped client fixtures are covered too); tests can opt back in to
    the real check with the ``real_ephemeral_check`` fixture."""
    import app.api.targets as targets_mod
    import app.services.rclone_remotes as remotes_mod

    mp = pytest.MonkeyPatch()
    mp.setattr(targets_mod, "ephemeral_path_reason", lambda *a, **k: None)
    mp.setattr(remotes_mod, "ephemeral_path_reason", lambda *a, **k: None)
    yield
    mp.undo()


@pytest.fixture
def real_ephemeral_check(monkeypatch):
    """Restore the real persistent-storage check for this test."""
    import app.api.targets as targets_mod
    from app.utils.mounts import ephemeral_path_reason

    monkeypatch.setattr(targets_mod, "ephemeral_path_reason", ephemeral_path_reason)
    return ephemeral_path_reason


# ---------------------------------------------------------------------------
# Async test client — isolated DB, no scheduler/Docker dependencies
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def client(tmp_path):
    """
    Create a fresh test client with isolated database and config dir.
    Bypasses the lifespan to avoid scheduler/Docker dependencies.
    """
    async with build_test_client(tmp_path) as ac:
        yield ac


@asynccontextmanager
async def build_test_client(config_dir: Path):
    """Build an isolated test client for a given config dir."""
    db_path = config_dir / "arkive.db"
    previous_config_dir = os.environ.get("ARKIVE_CONFIG_DIR")
    os.environ["ARKIVE_CONFIG_DIR"] = str(config_dir)

    # Patch config before importing anything that reads it
    import app.core.config as cfg_mod

    original_config = cfg_mod.ArkiveConfig

    class TestConfig(original_config):
        """Config override for tests with temp paths."""

        def __init__(self, **kwargs):
            kwargs.setdefault("config_dir", config_dir)
            super().__init__(**kwargs)

    # Patch the database module to use our temp DB path
    import app.core.database as db_mod

    await db_mod.init_db(db_path)
    await db_mod.run_migrations(db_path)

    # Ensure encryption keyfile exists in the temp config dir and set module cache
    from app.core.security import _load_fernet_from_dir, _reset_fernet

    _reset_fernet()  # Clear any cached instance from previous test
    _load_fernet_from_dir(str(config_dir))

    # Patch dependencies module config
    import app.core.dependencies as deps_mod

    original_deps_config = deps_mod._config
    test_config = TestConfig()
    deps_mod._config = test_config

    # Patch scheduler functions to no-ops for tests
    with (
        patch("app.services.scheduler.ArkiveScheduler", MagicMock()),
        patch("app.core.config.ArkiveConfig", TestConfig),
    ):
        from app.api.auth import _reset_setup_rate_limit
        from app.main import create_app

        _reset_setup_rate_limit()

        test_app = create_app()
        # Override lifespan by skipping it — we already initialized DB
        test_app.router.lifespan_context = _noop_lifespan

        # Attach state that routes may need
        test_app.state.config = test_config
        test_app.state.event_bus = MagicMock()
        test_app.state.docker_client = None
        test_app.state.discovery = None
        test_app.state.db_dumper = None
        test_app.state.flash_backup = None
        test_app.state.backup_engine = None
        test_app.state.cloud_manager = None
        test_app.state.notifier = None
        test_app.state.restore_plan = None
        test_app.state.orchestrator = None
        test_app.state.scheduler = None
        test_app.state.platform = "unraid"

        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            yield ac

    # Reset rate limiter state between tests
    deps_mod._failed_attempts.clear()
    deps_mod._lockouts.clear()
    deps_mod._config = original_deps_config

    # Reset setup endpoint rate-limit state between tests
    import app.api.auth as auth_mod

    auth_mod._setup_attempts.clear()

    # Reset security module cache
    from app.core.security import _reset_fernet

    _reset_fernet()

    if previous_config_dir is None:
        os.environ.pop("ARKIVE_CONFIG_DIR", None)
    else:
        os.environ["ARKIVE_CONFIG_DIR"] = previous_config_dir


@asynccontextmanager
async def _noop_lifespan(app):
    """No-op lifespan for tests — DB already initialized."""
    yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def do_setup(client: AsyncClient, keep_session: bool = False, **kwargs) -> dict:
    """Helper to run setup and return the response JSON including api_key.

    Most tests exercise header-based API auth and should not inherit the
    browser-session cookie emitted by setup. Opt in with keep_session=True
    when testing the browser session flow explicitly.
    """
    body = {"run_first_backup": False, "encryption_password": "test-password", **kwargs}
    resp = await client.post("/api/auth/setup", json=body)
    assert resp.status_code in (200, 201), resp.text
    data = resp.json()
    if not keep_session:
        client.cookies.clear()
    return data


def auth_headers(api_key: str) -> dict:
    """Return auth headers dict."""
    return {"X-API-Key": api_key}


async def seed_api_key(db_path) -> str:
    """Store an API key hash so the instance counts as set up; returns the key.

    For fixtures that build their own app: protected routes are closed until
    an API key exists.
    """
    import aiosqlite

    from app.core.security import generate_api_key, hash_api_key

    api_key = generate_api_key()
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, encrypted) VALUES ('api_key_hash', ?, 0)",
            (hash_api_key(api_key),),
        )
        await conn.commit()
    return api_key


# ---------------------------------------------------------------------------
# Mock Docker client fixture
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_docker_client():
    """Create a mock Docker client with common container methods."""
    client = MagicMock()
    client.containers = MagicMock()
    client.containers.list = MagicMock(return_value=[])
    client.containers.get = MagicMock()
    return client


# ---------------------------------------------------------------------------
# Mock config fixture
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_config(tmp_path):
    """Create a test ArkiveConfig with temp directories."""
    from app.core.config import ArkiveConfig

    config = ArkiveConfig(config_dir=tmp_path)
    config.ensure_dirs()
    return config


# ---------------------------------------------------------------------------
# Test API key fixture
# ---------------------------------------------------------------------------


@pytest.fixture
def test_api_key():
    """Generate a test API key."""
    from app.core.security import generate_api_key

    return generate_api_key()


# ---------------------------------------------------------------------------
# Enhanced Docker mock with container simulation
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_docker_client_enhanced():
    """Docker mock with container exec, env, and mount simulation."""
    docker_client = MagicMock()
    docker_client.containers = MagicMock()
    docker_client.containers.list = MagicMock(return_value=[])

    def make_container(name="test-container", image="postgres:16", status="running", env=None, mounts=None):
        container = MagicMock()
        container.name = name
        container.status = status
        container.image.tags = [image]
        env_list = [f"{k}={v}" for k, v in (env or {}).items()]
        container.attrs = {
            "Config": {"Env": env_list},
            "Mounts": mounts or [],
        }
        container.exec_run = MagicMock(return_value=(0, b""))
        return container

    docker_client._make_container = make_container
    return docker_client


# ---------------------------------------------------------------------------
# Isolated temp DB with migrations
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def db_for_tests(tmp_path):
    """Create an isolated temp database with full schema for unit tests."""
    from app.core.database import init_db, run_migrations

    db_path = tmp_path / "test_arkive.db"
    await init_db(db_path)
    await run_migrations(db_path)
    return db_path


# ---------------------------------------------------------------------------
# Event bus mock
# ---------------------------------------------------------------------------


@pytest.fixture
def event_bus_mock():
    """AsyncMock event bus with publish tracking."""
    bus = AsyncMock()
    bus.publish = AsyncMock()
    bus._published = []

    async def _track_publish(event_type, data):
        bus._published.append({"event": event_type, "data": data})

    bus.publish.side_effect = _track_publish
    return bus


# ---------------------------------------------------------------------------
# Log capture for assertions
# ---------------------------------------------------------------------------


@pytest.fixture
def logging_context():
    """Capture log output for assertion in tests."""
    import logging

    class LogCapture(logging.Handler):
        def __init__(self):
            super().__init__()
            self.records: list[logging.LogRecord] = []

        def emit(self, record):
            self.records.append(record)

        @property
        def messages(self):
            return [self.format(r) for r in self.records]

        def has_message_containing(self, text):
            return any(text in msg for msg in self.messages)

    handler = LogCapture()
    handler.setLevel(logging.DEBUG)
    yield handler


# ---------------------------------------------------------------------------
# Daemon thread cleanup — prevents aiosqlite hangs on exit
# ---------------------------------------------------------------------------


def pytest_sessionfinish(session, exitstatus):
    """Force exit if orphaned aiosqlite daemon threads would block shutdown.

    aiosqlite spawns a daemon thread per connection that blocks on
    SimpleQueue.get(). When connections are GC'd without explicit close(),
    the thread never receives the stop sentinel and blocks process exit.

    Also fails the session when tests left files named after a MagicMock in
    the working directory (rerun with ARKIVE_TRACE_MOCK_ARTIFACTS=1 to find
    the test).
    """
    if not os.environ.get("PYTEST_XDIST_WORKER"):
        stray = sorted(_mock_artifacts() - _artifacts_at_start)
        if stray:
            print(
                f"\nTests created files from mocked config paths in {Path.cwd()}: {stray}\n"
                "Rerun with ARKIVE_TRACE_MOCK_ARTIFACTS=1 (without -n) to find the test."
            )
            if session.exitstatus == 0:
                session.exitstatus = 1
            exitstatus = session.exitstatus
    alive = [t for t in threading.enumerate() if t.is_alive() and t != threading.main_thread() and t.daemon]
    if alive:
        os._exit(exitstatus)


def pytest_collection_modifyitems(config, items):
    """Auto-assign cost-tier markers based on test path.

    This keeps CI/local suite splitting declarative without requiring every
    expensive test file to repeat marker boilerplate.
    """
    for item in items:
        rel_path = item.nodeid.split("::", 1)[0].replace("\\", "/")

        for prefix, marker_names in SLOW_DIR_MARKERS.items():
            if rel_path.startswith(prefix):
                for marker_name in marker_names:
                    item.add_marker(getattr(pytest.mark, marker_name))
                break

        marker_names = LIVE_PATH_MARKERS.get(rel_path)
        if marker_names:
            for marker_name in marker_names:
                item.add_marker(getattr(pytest.mark, marker_name))
