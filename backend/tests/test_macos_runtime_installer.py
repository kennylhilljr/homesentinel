import shutil
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_installer_uses_unprotected_application_support_runtime():
    installer = (PROJECT_ROOT / "scripts" / "install-macos-runtime.sh").read_text()

    assert "Library/Application Support/HomeSentinel" in installer
    assert "Library/Logs/HomeSentinel" in installer
    assert "Documents/GitHub" not in installer


def test_installer_backs_up_launch_agents_and_uses_bootstrap():
    installer = (PROJECT_ROOT / "scripts" / "install-macos-runtime.sh").read_text()

    assert "plist-backups" in installer
    assert "launchctl bootstrap" in installer
    assert "launchctl bootout" in installer


def test_rollback_restores_previous_launch_agents():
    rollback = (PROJECT_ROOT / "scripts" / "rollback-macos-runtime.sh").read_text()

    assert "plist-backups" in rollback
    assert "com.homesentinel.backend.plist" in rollback
    assert "com.homesentinel.frontend.plist" in rollback
    assert "launchctl bootstrap" in rollback


def test_installed_backend_uses_external_database_and_logs():
    installer = (PROJECT_ROOT / "scripts" / "install-macos-runtime.sh").read_text()

    assert "DB_PATH" in installer
    assert "data/homesentinel.db" in installer
    assert "backend.stderr.log" in installer
    assert "watchdog.log" in installer
    assert "/tmp" not in installer


def test_service_control_script_is_allowlisted_and_never_accepts_a_pid():
    controller = (PROJECT_ROOT / "scripts" / "control-macos-service.sh").read_text()

    assert "backend|frontend" in controller
    assert "restart|stop" in controller
    assert "launchctl kickstart" in controller
    assert "launchctl bootout" in controller
    assert "kill -9" not in controller


def test_frontend_launch_agent_does_not_force_wildcard_host():
    installer = (PROJECT_ROOT / "scripts" / "install-macos-runtime.sh").read_text()
    assert "<string>0.0.0.0</string>" not in installer
    assert "<string>--host</string>" not in installer


def test_dashboard_port_is_served_by_the_backend_not_a_dev_server():
    installer = (PROJECT_ROOT / "scripts" / "install-macos-runtime.sh").read_text()
    assert "<key>HOMESENTINEL_UI_PORT</key>" in installer
    assert "vite.js" not in installer
    assert "HOMESENTINEL_FRONTEND_HOST" not in installer


FAKE_PYTHON = """#!/bin/bash
# Stub interpreter: reports itself as Python {version}.
if [ "$1" = "-c" ]; then
  exec {real} -c 'import sys; raise SystemExit(0 if {version_tuple} >= (3, 11) else 1)'
fi
if [[ "$1" == *.py ]]; then
  exec {real} "$@"
fi
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
  mkdir -p "$3/bin"
  cp "$0" "$3/bin/python"
  echo "{version}" > "$3/created-by"
  exit 0
fi
exit 0
"""


def _write_fake_python(path, version):
    path.parent.mkdir(parents=True, exist_ok=True)
    version_tuple = tuple(int(part) for part in version.split("."))
    path.write_text(
        FAKE_PYTHON.format(
            version=version, version_tuple=version_tuple, real=sys.executable
        )
    )
    path.chmod(0o755)


def _run_installer(tmp_path, python_version):
    home = tmp_path / "home"
    clone = tmp_path / "clone"
    shutil.copytree(PROJECT_ROOT / "scripts", clone / "scripts")
    (clone / "backend").mkdir()
    (clone / "backend" / "requirements.txt").write_text("")
    (clone / "frontend").mkdir()
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    # Fail at the npm step, before any launch agent is written or loaded.
    for name in ("node", "npm", "launchctl", "plutil"):
        stub = stubs / name
        stub.write_text("#!/bin/bash\nexit 1\n")
        stub.chmod(0o755)
    python_bin = stubs / "python3.11"
    _write_fake_python(python_bin, python_version)
    env = {
        "HOME": str(home),
        "PATH": f"{stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
        "PYTHON_BIN": str(python_bin),
        "NODE_BIN": str(stubs / "node"),
    }
    result = subprocess.run(
        ["bash", str(clone / "scripts" / "install-macos-runtime.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return home / "Library" / "Application Support" / "HomeSentinel", result


def test_installer_rejects_python_older_than_311(tmp_path):
    runtime_root, result = _run_installer(tmp_path, "3.10")

    assert result.returncode != 0
    assert "Python 3.11 or newer is required" in result.stderr
    assert not runtime_root.exists()


def test_installer_recreates_runtime_venv_built_with_old_python(tmp_path):
    runtime_root = (
        tmp_path / "home" / "Library" / "Application Support" / "HomeSentinel"
    )
    _write_fake_python(runtime_root / "venv" / "bin" / "python", "3.10")

    _, result = _run_installer(tmp_path, "3.11")

    # The npm step fails, so the installed environment must still be the old one.
    assert result.returncode != 0
    assert "The installed version was not changed" in result.stderr
    assert (runtime_root / "venv.new" / "created-by").read_text().strip() == "3.11"
    assert (runtime_root / "venv" / "bin" / "python").exists()
    assert not (runtime_root / "venv" / "created-by").exists()
    assert not (
        tmp_path
        / "home"
        / "Library"
        / "LaunchAgents"
        / "com.homesentinel.backend.plist"
    ).exists()


def test_installer_keeps_runtime_venv_built_with_supported_python(tmp_path):
    runtime_root = (
        tmp_path / "home" / "Library" / "Application Support" / "HomeSentinel"
    )
    _write_fake_python(runtime_root / "venv" / "bin" / "python", "3.11")

    _, result = _run_installer(tmp_path, "3.11")

    assert not (runtime_root / "venv" / "created-by").exists()
    assert not list(runtime_root.glob("venv.*.bak"))


def test_installer_recreates_runtime_venv_with_dangling_python(tmp_path):
    runtime_root = (
        tmp_path / "home" / "Library" / "Application Support" / "HomeSentinel"
    )
    (runtime_root / "venv" / "bin").mkdir(parents=True)
    (runtime_root / "venv" / "bin" / "python").symlink_to(tmp_path / "missing-python")

    _run_installer(tmp_path, "3.11")

    assert (runtime_root / "venv.new" / "created-by").read_text().strip() == "3.11"
    assert (runtime_root / "venv" / "bin" / "python").is_symlink()
