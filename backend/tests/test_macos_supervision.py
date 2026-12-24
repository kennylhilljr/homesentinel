"""Install, state, stop/start and rollback behaviour of the macOS scripts."""

import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from tests.macos_stubs import stub_environment, write_stub

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND = "com.homesentinel.backend"
FRONTEND = "com.homesentinel.frontend"
WATCHDOG = "com.homesentinel.watchdog"


class Mac:
    """A temporary HOME, a clean clone of the project and stubbed system commands."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.env = stub_environment(
            tmp_path,
            curl="#!/bin/bash\nprintf 200\n",
            lsof="#!/bin/bash\nexit 0\n",
        )
        self.home = Path(self.env["HOME"])
        self.clone = tmp_path / "clone"
        shutil.copytree(PROJECT_ROOT / "scripts", self.clone / "scripts")
        shutil.copy2(PROJECT_ROOT / "homesentinel-ctl.sh", self.clone)
        (self.clone / "backend").mkdir()
        (self.clone / "backend" / "requirements.txt").write_text("")
        (self.clone / "frontend").mkdir()
        self.runtime = self.home / "Library" / "Application Support" / "HomeSentinel"
        self.app = self.runtime / "app" / "backend"
        self.data = self.runtime / "data"
        self.agents = self.home / "Library" / "LaunchAgents"

    def run(self, script, *args):
        return subprocess.run(
            ["bash", str(self.clone / script), *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def install(self, *args):
        return self.run("scripts/install-macos-runtime.sh", *args)

    def plist(self, label):
        return plistlib.loads((self.agents / f"{label}.plist").read_bytes())

    def loaded(self):
        folder = self.home / "loaded"
        return sorted(os.listdir(folder)) if folder.exists() else []


@pytest.fixture
def mac(tmp_path):
    return Mac(tmp_path)


def _state(folder, marker):
    """A credential key and certificates with recognisable, fake content."""
    (folder / "certs").mkdir(parents=True, exist_ok=True)
    (folder / ".credential_key").write_text(f"{marker}-key")
    (folder / "certs" / "cert.pem").write_text(f"{marker}-cert")
    (folder / "certs" / "key.pem").write_text(f"{marker}-tls-key")


def _read_state(folder):
    names = (".credential_key", "certs/cert.pem", "certs/key.pem")
    return [(folder / name).read_text() for name in names]


def _database(path, value):
    """A WAL database whose row is still only in the -wal file; keep it open."""
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.execute("CREATE TABLE marker (value TEXT)")
    connection.execute("INSERT INTO marker VALUES (?)", (value,))
    connection.commit()
    return connection


def _marker(path):
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT value FROM marker").fetchone()[0]
    finally:
        connection.close()


# ── Install ──────────────────────────────────────────────────────────────────


def test_install_runs_one_supervised_backend_and_a_watchdog(mac):
    result = mac.install()

    assert result.returncode == 0, result.stderr
    assert mac.loaded() == [BACKEND, WATCHDOG]
    backend = mac.plist(BACKEND)
    assert backend["KeepAlive"] is True
    assert backend["EnvironmentVariables"]["HOMESENTINEL_UI_PORT"] == "2026"
    assert backend["EnvironmentVariables"]["DB_PATH"] == str(
        mac.data / "homesentinel.db"
    )
    watchdog = mac.plist(WATCHDOG)
    assert watchdog["StartInterval"] == 30
    assert watchdog["ProgramArguments"][-1] == str(
        mac.runtime / "app" / "scripts" / "watchdog.sh"
    )
    for plist in (backend, watchdog):
        for key in ("StandardOutPath", "StandardErrorPath"):
            assert plist[key].startswith(
                str(mac.home / "Library" / "Logs" / "HomeSentinel")
            )


def test_install_builds_the_dashboard_and_retires_the_dev_server(mac):
    mac.agents.mkdir(parents=True)
    (mac.agents / f"{FRONTEND}.plist").write_text("old dev server agent")
    (mac.home / "loaded").mkdir()
    (mac.home / "loaded" / FRONTEND).touch()

    result = mac.install()

    assert result.returncode == 0, result.stderr
    assert (mac.home / "npm.log").read_text().splitlines() == [
        "npm ci",
        "npm run build",
    ]
    assert (mac.runtime / "app" / "frontend" / "build" / "index.html").is_file()
    assert not (mac.agents / f"{FRONTEND}.plist").exists()
    assert FRONTEND not in mac.loaded()
    backups = list((mac.runtime / "plist-backups").glob(f"*/{FRONTEND}.plist"))
    assert [b.read_text() for b in backups] == ["old dev server agent"]


def test_install_keeps_the_home_latency_of_the_old_agent(mac):
    # Stands in for plutil -extract, which only exists on a Mac.
    plutil = """#!/bin/bash
[ "$1" = "-extract" ] || exit 0
exec REAL -c 'import plistlib, sys
print(plistlib.load(open(sys.argv[1], "rb"))["EnvironmentVariables"]["HOME_LATENCY_MS"])' "$4"
"""
    write_stub(mac.tmp / "stubs" / "plutil", plutil.replace("REAL", sys.executable))

    def latency():
        return mac.plist(BACKEND)["EnvironmentVariables"]["HOME_LATENCY_MS"]

    assert mac.install().returncode == 0
    assert latency() == "3"

    old = {"Label": BACKEND, "EnvironmentVariables": {"HOME_LATENCY_MS": "25"}}
    (mac.agents / f"{BACKEND}.plist").write_bytes(plistlib.dumps(old))
    assert mac.install().returncode == 0
    assert mac.install().returncode == 0
    assert latency() == "25"

    mac.env["HOME_LATENCY_MS"] = "fast"
    assert mac.install().returncode == 64


def test_reinstall_keeps_the_hiboost_choice(mac):
    def choice():
        return mac.plist(BACKEND)["EnvironmentVariables"]["HIBOOST_ENABLED"]

    assert mac.install().returncode == 0
    assert choice() == "true"

    mac.env["HIBOOST_ENABLED"] = "false"
    assert mac.install().returncode == 0
    del mac.env["HIBOOST_ENABLED"]
    assert mac.install().returncode == 0
    assert choice() == "false"

    mac.env["HIBOOST_ENABLED"] = "</string>"
    assert mac.install().returncode == 64
    assert choice() == "false"


# ── Upgrade ──────────────────────────────────────────────────────────────────


def _version(mac, name):
    """Make the clone recognisable as one version of the program."""
    (mac.clone / "backend" / "main.py").write_text(name)


def _calls(mac):
    return (mac.home / "launchctl.log").read_text()


@pytest.mark.parametrize("step", ["ci", "build"])
def test_failed_build_leaves_the_installed_version_running(mac, step):
    _version(mac, "old")
    assert mac.install().returncode == 0
    calls = _calls(mac)
    plist = (mac.agents / f"{BACKEND}.plist").read_bytes()

    _version(mac, "new")
    write_stub(mac.tmp / "stubs" / "node", f'#!/bin/bash\n[ "${{@: -1}}" != {step} ]\n')
    result = mac.install()

    assert result.returncode != 0
    assert "The installed version was not changed" in result.stderr
    assert (mac.app / "main.py").read_text() == "old"
    assert (mac.agents / f"{BACKEND}.plist").read_bytes() == plist
    assert mac.loaded() == [BACKEND, WATCHDOG]
    assert _calls(mac) == calls, "no agent may be stopped before the build is done"


def test_rollback_after_an_upgrade_brings_the_old_program_back(mac):
    _version(mac, "old")
    assert mac.install().returncode == 0
    (mac.runtime / "venv" / "marker").write_text("old venv")
    _database(mac.data / "homesentinel.db", "before").close()

    _version(mac, "new")
    result = mac.install()
    assert result.returncode == 0, result.stderr
    assert (mac.app / "main.py").read_text() == "new"
    assert not (mac.runtime / "venv" / "marker").exists()
    backup = Path((mac.runtime / "latest-plist-backup").read_text().strip())
    assert _marker(backup / "homesentinel.db") == "before"
    connection = sqlite3.connect(mac.data / "homesentinel.db")
    connection.execute("UPDATE marker SET value = 'after'")
    connection.commit()
    connection.close()

    result = mac.run("scripts/rollback-macos-runtime.sh")

    assert result.returncode == 0, result.stderr
    assert (mac.app / "main.py").read_text() == "old"
    assert (mac.runtime / "venv" / "marker").read_text() == "old venv"
    assert (backup / "app.rolled-back" / "backend" / "main.py").read_text() == "new"
    assert mac.loaded() == [BACKEND, WATCHDOG]
    assert _marker(mac.data / "homesentinel.db") == "after", "newer data is kept"
    assert _marker(backup / "homesentinel.db") == "before"

    # A second rollback has nothing left to swap and does no harm.
    assert mac.run("scripts/rollback-macos-runtime.sh").returncode == 0
    assert (mac.app / "main.py").read_text() == "old"


def test_upgrade_waits_for_a_slow_stop(mac):
    _version(mac, "old")
    assert mac.install().returncode == 0
    (mac.home / "linger").write_text("5")

    _version(mac, "new")
    result = mac.install()

    assert result.returncode == 0, result.stderr
    assert (mac.app / "main.py").read_text() == "new"
    calls = _calls(mac)
    after_stop = calls[calls.rindex(f"bootout gui/{os.getuid()}/{BACKEND}") :]
    before_start = after_stop[: after_stop.index("bootstrap")]
    assert before_start.count(f"print gui/{os.getuid()}/{BACKEND}") == 6


@pytest.mark.parametrize("script", ["install", "rollback"])
def test_nothing_is_replaced_when_the_running_version_does_not_stop(mac, script):
    _version(mac, "old")
    assert mac.install().returncode == 0
    _version(mac, "new")
    if script == "rollback":
        assert mac.install().returncode == 0
    installed = (mac.app / "main.py").read_text()
    (mac.home / "linger").write_text("1000")

    result = mac.run(f"scripts/{script}-macos-runtime.sh")

    assert result.returncode != 0
    assert "Could not stop" in result.stderr
    assert "homesentinel-ctl.sh start" in result.stderr
    assert (mac.app / "main.py").read_text() == installed


def test_unhealthy_new_version_is_reported_with_the_way_back(mac):
    _version(mac, "old")
    assert mac.install().returncode == 0

    _version(mac, "new")
    write_stub(mac.tmp / "stubs" / "curl", "#!/bin/bash\nexit 7\n")
    result = mac.install()

    assert result.returncode != 0
    assert "does not answer" in result.stderr
    assert "rollback-macos-runtime.sh" in result.stderr
    assert mac.loaded() == [BACKEND, WATCHDOG]
    assert mac.run("scripts/rollback-macos-runtime.sh").returncode == 0
    assert (mac.app / "main.py").read_text() == "old"


# ── State survives a reinstall ───────────────────────────────────────────────


def test_upgrade_from_a_clean_clone_keeps_the_key_and_certificates(mac):
    _state(mac.app, "live")

    result = mac.install()

    assert result.returncode == 0, result.stderr
    assert _read_state(mac.data) == ["live-key", "live-cert", "live-tls-key"]
    assert (mac.data / ".credential_key").stat().st_mode & 0o777 == 0o600
    assert _read_state(mac.app) == [
        "live-key",
        "live-cert",
        "live-tls-key",
    ]  # for a rollback
    assert mac.install().returncode == 0
    assert _read_state(mac.app) == ["live-key", "live-cert", "live-tls-key"]


def test_install_never_overwrites_state_in_the_data_folder(mac):
    _state(mac.data, "kept")
    _state(mac.app, "app")
    _state(mac.clone / "backend", "clone")
    kept = _database(mac.data / "homesentinel.db", "kept")
    other = _database(mac.clone / "backend" / "homesentinel.db", "clone")

    result = mac.install()

    assert result.returncode == 0, result.stderr
    assert _read_state(mac.data) == ["kept-key", "kept-cert", "kept-tls-key"]
    assert _marker(mac.data / "homesentinel.db") == "kept"
    kept.close()
    other.close()


@pytest.mark.parametrize("where", ["app", "clone"])
def test_first_database_is_copied_completely_even_in_wal_mode(mac, where):
    source = mac.app if where == "app" else mac.clone / "backend"
    live = _database(source / "homesentinel.db", where)

    result = mac.install()

    assert result.returncode == 0, result.stderr
    assert _marker(mac.data / "homesentinel.db") == where
    live.close()


# ── Import from another folder ───────────────────────────────────────────────


@pytest.mark.parametrize("layout", ["backend", "data"])
def test_import_state_from_another_folder(mac, layout):
    other = mac.tmp / "other"
    _state(other / layout, "imported")
    live = _database(other / layout / "homesentinel.db", "imported")

    result = mac.install("--import-state", str(other))

    assert result.returncode == 0, result.stderr
    assert _marker(mac.data / "homesentinel.db") == "imported"
    assert _read_state(mac.data) == [
        "imported-key",
        "imported-cert",
        "imported-tls-key",
    ]
    live.close()


@pytest.mark.parametrize("existing", ["database", "key"])
def test_import_refuses_to_replace_existing_state(mac, existing):
    other = mac.tmp / "other"
    _state(other / "backend", "imported")
    live = _database(other / "backend" / "homesentinel.db", "imported")
    mac.data.mkdir(parents=True)
    if existing == "database":
        _database(mac.data / "homesentinel.db", "mine").close()
    else:
        (mac.data / ".credential_key").write_text("mine-key")

    result = mac.install("--import-state", str(other))

    assert result.returncode != 0
    assert "Refusing to import" in result.stderr
    if existing == "database":
        assert _marker(mac.data / "homesentinel.db") == "mine"
        assert not (mac.data / ".credential_key").exists()
    else:
        assert (mac.data / ".credential_key").read_text() == "mine-key"
        assert not (mac.data / "homesentinel.db").exists()
    assert not (mac.home / "launchctl.log").exists()  # nothing was touched
    live.close()


def test_import_of_a_folder_without_a_database_fails(mac):
    result = mac.install("--import-state", str(mac.tmp / "nothing-here"))

    assert result.returncode != 0
    assert "no HomeSentinel database" in result.stderr


# ── Stop, start, rollback ────────────────────────────────────────────────────


def test_stop_unloads_everything_and_start_brings_it_back(mac):
    assert mac.install().returncode == 0

    assert mac.run("homesentinel-ctl.sh", "stop").returncode == 0
    assert mac.loaded() == []
    calls = (mac.home / "launchctl.log").read_text()
    assert calls.rindex(f"bootout gui/{os.getuid()}/{WATCHDOG}") < calls.rindex(
        f"bootout gui/{os.getuid()}/{BACKEND}"
    ), "the watchdog must go first"

    assert mac.run("homesentinel-ctl.sh", "start").returncode == 0
    assert mac.loaded() == [BACKEND, WATCHDOG]

    assert mac.run("homesentinel-ctl.sh", "restart").returncode == 0
    assert mac.loaded() == [BACKEND, WATCHDOG]


def test_dashboard_controls_without_a_frontend_agent(mac):
    assert mac.install().returncode == 0
    (mac.home / "launchctl.log").write_text("")

    assert (
        mac.run("scripts/control-macos-service.sh", "frontend", "restart").returncode
        == 0
    )
    assert (
        f"kickstart -k gui/{os.getuid()}/{BACKEND}"
        in (mac.home / "launchctl.log").read_text()
    )
    stop = mac.run("scripts/control-macos-service.sh", "frontend", "stop")
    assert stop.returncode != 0
    assert "served by the backend" in stop.stderr


def test_rollback_removes_the_watchdog_and_restores_the_old_agents(mac):
    mac.agents.mkdir(parents=True)
    for label in (BACKEND, FRONTEND):
        (mac.agents / f"{label}.plist").write_text(f"old {label}")
    assert mac.install().returncode == 0

    (mac.home / "busy").write_text("2")  # the old service is still stopping
    result = mac.run("scripts/rollback-macos-runtime.sh")

    assert result.returncode == 0, result.stderr
    assert mac.loaded() == [BACKEND, FRONTEND]
    assert not (mac.agents / f"{WATCHDOG}.plist").exists()
    assert (mac.agents / f"{FRONTEND}.plist").read_text() == f"old {FRONTEND}"
