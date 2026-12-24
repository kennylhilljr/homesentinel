"""The watchdog restarts a backend that runs but no longer answers."""

import subprocess
from pathlib import Path

import pytest

from tests.macos_stubs import stub_environment

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "watchdog.sh"
LABEL = "com.homesentinel.backend"

# The test sets the time and whether the health request succeeds.
DATE = """#!/bin/bash
if [ "$1" = "+%s" ]; then cat "$HOME/now"; else exec /bin/date "$@"; fi
"""
CURL = """#!/bin/bash
echo "$*" >> "$HOME/curl.log"
[ -f "$HOME/healthy" ]
"""


class Watchdog:
    def __init__(self, tmp_path):
        self.env = stub_environment(tmp_path, date=DATE, curl=CURL)
        self.home = Path(self.env["HOME"])
        self.now = 1_000_000
        (self.home / "loaded").mkdir()
        (self.home / "loaded" / LABEL).touch()
        (self.home / "Library" / "Application Support" / "HomeSentinel").mkdir(
            parents=True
        )
        self.logs = self.home / "Library" / "Logs" / "HomeSentinel"
        self.logs.mkdir(parents=True)
        self.output = ""

    def tick(self, seconds=30, healthy=False, times=1):
        for _ in range(times):
            self.now += seconds
            (self.home / "now").write_text(str(self.now))
            marker = self.home / "healthy"
            if healthy:
                marker.touch()
            else:
                marker.unlink(missing_ok=True)
            result = subprocess.run(
                ["bash", str(SCRIPT)],
                env=self.env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert result.returncode == 0, result.stderr
            self.output += result.stdout

    def restarts(self):
        log = self.home / "launchctl.log"
        return log.read_text().count("kickstart -k") if log.exists() else 0

    def settle(self):
        """Run healthy until the start grace period is over."""
        self.tick(times=5, healthy=True)


@pytest.fixture
def watchdog(tmp_path):
    return Watchdog(tmp_path)


def test_restarts_after_three_failures_in_a_row_and_logs_it(watchdog):
    watchdog.settle()
    watchdog.tick(times=2)
    assert watchdog.restarts() == 0
    watchdog.tick()
    assert watchdog.restarts() == 1
    assert "restarting" in watchdog.output


def test_one_good_answer_resets_the_count(watchdog):
    watchdog.settle()
    for _ in range(3):
        watchdog.tick(times=2)
        watchdog.tick(healthy=True)
    assert watchdog.restarts() == 0


def test_does_not_restart_during_startup(watchdog):
    watchdog.tick(times=3)  # first runs for this process: still inside the grace period
    assert watchdog.restarts() == 0


def test_a_new_process_gets_its_own_grace_period(watchdog):
    watchdog.settle()
    watchdog.tick(times=2)
    (watchdog.home / "pid").write_text("5555")
    watchdog.tick(times=3)
    assert watchdog.restarts() == 0
    watchdog.tick(times=4)  # still hung well after starting
    assert watchdog.restarts() == 1


def test_does_not_restart_right_after_the_mac_wakes(watchdog):
    watchdog.settle()
    watchdog.tick(times=2)
    watchdog.tick(seconds=8 * 3600)  # first run after sleeping
    watchdog.tick(times=2)
    assert watchdog.restarts() == 0


def test_leaves_a_stopped_backend_alone(watchdog):
    (watchdog.home / "loaded" / LABEL).unlink()
    watchdog.tick(times=10)
    assert watchdog.restarts() == 0
    assert not (watchdog.home / "curl.log").exists()


def test_large_logs_are_rotated_in_place(watchdog):
    log = watchdog.logs / "backend.stderr.log"
    log.write_bytes(b"x" * (6 * 1024 * 1024))
    inode = log.stat().st_ino

    watchdog.tick(healthy=True)

    assert log.stat().st_size == 0
    assert log.stat().st_ino == inode  # launchd keeps the file open
    assert (watchdog.logs / "backend.stderr.log.1").stat().st_size == 6 * 1024 * 1024
