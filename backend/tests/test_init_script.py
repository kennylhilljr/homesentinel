"""init.sh sets up a checkout without replacing certificates or hiding failures."""

import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def checkout(tmp_path):
    shutil.copy2(PROJECT_ROOT / "init.sh", tmp_path)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "gen-cert.sh").write_text(
        "mkdir -p backend/certs\n"
        "for name in cert key; do echo new > backend/certs/$name.pem; done\n"
    )
    (tmp_path / "start-dev.sh").write_text("echo started\n")
    return tmp_path


def _run(checkout):
    return subprocess.run(
        [str(checkout / "init.sh")], capture_output=True, text=True, timeout=30
    )


def test_certificates_are_made_once_and_then_kept(checkout):
    result = _run(checkout)
    assert (result.returncode, result.stdout) == (0, "started\n"), result.stderr
    certificate = checkout / "backend" / "certs" / "cert.pem"
    assert certificate.read_text() == "new\n"

    certificate.write_text("trusted\n")
    assert _run(checkout).returncode == 0
    assert certificate.read_text() == "trusted\n"


@pytest.mark.parametrize("step", ["scripts/gen-cert.sh", "start-dev.sh"])
def test_a_failed_step_is_reported(checkout, step):
    (checkout / step).write_text("exit 3\n")

    result = _run(checkout)

    assert result.returncode == 3
    assert "started" not in result.stdout
