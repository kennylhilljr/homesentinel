"""Stand-ins for launchd and friends, so the macOS scripts run in a temporary HOME."""

import sys
from pathlib import Path

# Keeps one file per loaded label in $HOME/loaded and logs every call.
LAUNCHCTL = """#!/bin/bash
mkdir -p "$HOME/loaded"
echo "$*" >> "$HOME/launchctl.log"
last="${@: -1}"
case "$1" in
  bootstrap) [ -f "$3" ] || exit 5
             # Still stopping: a test sets how many attempts fail.
             busy=$(cat "$HOME/busy" 2>/dev/null || echo 0)
             if [ "$busy" -gt 0 ]; then echo $((busy - 1)) > "$HOME/busy"; exit 5; fi
             touch "$HOME/loaded/$(basename "$3" .plist)" ;;
  bootout) [ -f "$HOME/loaded/${last##*/}" ] || exit 3; rm "$HOME/loaded/${last##*/}"
           # A test sets for how many checks a stopping agent is still there.
           cp "$HOME/linger" "$HOME/stopping-${last##*/}" 2>/dev/null || true ;;
  print) left=$(cat "$HOME/stopping-${last##*/}" 2>/dev/null || echo 0)
         if [ "$left" -gt 0 ]; then echo $((left - 1)) > "$HOME/stopping-${last##*/}"; exit 0; fi
         [ -f "$HOME/loaded/${last##*/}" ] || exit 113
         echo "	pid = $(cat "$HOME/pid" 2>/dev/null || echo 4242)" ;;
  kickstart) [ -f "$HOME/loaded/${last##*/}" ] || exit 113 ;;
  list) ls "$HOME/loaded" ;;
esac
"""

# npm runs as `node <path to npm> ...`; "run build" leaves a dashboard behind.
NODE = """#!/bin/bash
shift
echo "npm $*" >> "$HOME/npm.log"
if [ "$1" = "run" ] && [ "$2" = "build" ]; then
  mkdir -p build && echo built > build/index.html
fi
"""

# Reports itself as a supported interpreter; helper scripts run for real.
PYTHON = """#!/bin/bash
case "$1" in
  -c) exit 0 ;;
  -m) if [ "$2" = "venv" ]; then mkdir -p "$3/bin"; cp "$0" "$3/bin/python"; fi; exit 0 ;;
  *) exec {real} "$@" ;;
esac
"""


def write_stub(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


def stub_environment(tmp_path: Path, **stubs: str) -> dict:
    """An environment with a temporary HOME and the stub commands first on PATH."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    folder = tmp_path / "stubs"
    defaults = {
        "launchctl": LAUNCHCTL,
        "node": NODE,
        "plutil": "#!/bin/bash\nexit 0\n",
        "sleep": "#!/bin/bash\nexit 0\n",
        "python3.11": PYTHON.replace("{real}", sys.executable),
    }
    for name, body in {**defaults, **stubs}.items():
        write_stub(folder / name, body)
    return {
        "HOME": str(home),
        "PATH": f"{folder}:/usr/bin:/bin:/usr/sbin:/sbin",
        "PYTHON_BIN": str(folder / "python3.11"),
        "NODE_BIN": str(folder / "node"),
    }
