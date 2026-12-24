#!/usr/bin/env python3
"""Move HomeSentinel's state (database, credential key, certificates) into the data folder.

Used by install-macos-runtime.sh. Nothing that already exists is ever overwritten.

    macos_state.py adopt DATA APP_BACKEND SOURCE_BACKEND
        Fill what DATA lacks from the installed app, then from the source checkout.
    macos_state.py import FOLDER DATA
        Take the state of another HomeSentinel folder. Refuses if DATA has a database.
    macos_state.py backup DATA FOLDER
        Copy the database to FOLDER before an upgrade changes it.
"""

import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Callable, Iterable, Optional

DATABASE = "homesentinel.db"
KEY = ".credential_key"
STATE_FILES = (KEY, "certs/cert.pem", "certs/key.pem")
# Where a checkout or an installed runtime folder keeps its state.
LAYOUTS = ("data", "backend", "app/backend", ".")


def _find(folders: Iterable[Path], name: str) -> Optional[Path]:
    return next(
        (folder / name for folder in folders if (folder / name).is_file()), None
    )


def _create(target: Path, fill: Callable[[Path], None]) -> None:
    """Build `target` in a temporary file and link it in place only if it is still absent."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.{os.getpid()}.partial")
    os.close(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        fill(partial)
        os.link(partial, target)
        print(f"Saved {target}")
    except FileExistsError:
        pass
    finally:
        partial.unlink()


def _copy_file(source: Path, target: Path) -> None:
    if not target.exists():
        _create(target, lambda partial: partial.write_bytes(source.read_bytes()))


def _copy_database(source: Path, target: Path) -> None:
    """Copy through the backup API: the source may be in use and in WAL mode."""

    def fill(partial: Path) -> None:
        uri = f"{source.resolve().as_uri()}?mode=ro"
        with (
            closing(sqlite3.connect(uri, uri=True)) as live,
            closing(sqlite3.connect(partial)) as copy,
        ):
            live.backup(copy)

    if not target.exists():
        _create(target, fill)


def adopt(data: Path, app_backend: Path, source_backend: Path) -> None:
    folders = (app_backend, source_backend)
    for name in STATE_FILES:
        if found := _find(folders, name):
            _copy_file(found, data / name)
    if found := _find(folders, DATABASE):
        _copy_database(found, data / DATABASE)


def import_state(source: Path, data: Path) -> None:
    folders = [source / layout for layout in LAYOUTS]
    database = _find(folders, DATABASE)
    if database is None:
        raise SystemExit(
            f"Refusing to import: no HomeSentinel database found in {source}"
        )
    if (data / DATABASE).exists():
        raise SystemExit(f"Refusing to import: {data / DATABASE} already exists")
    key = _find(folders, KEY)
    if (
        key
        and (data / KEY).exists()
        and (data / KEY).read_bytes().strip() != key.read_bytes().strip()
    ):
        raise SystemExit(
            f"Refusing to import: {data / KEY} differs from the key of the imported database"
        )
    if key is None:
        print(
            "No credential key found: saved credentials will have to be entered again."
        )
    for name in STATE_FILES:
        if found := _find(folders, name):
            _copy_file(found, data / name)
    # Last, so an interrupted import can simply be run again.
    _copy_database(database, data / DATABASE)


def main(argv: list) -> None:
    if len(argv) == 4 and argv[0] == "adopt":
        adopt(Path(argv[1]), Path(argv[2]), Path(argv[3]))
    elif len(argv) == 3 and argv[0] == "import":
        import_state(Path(argv[1]), Path(argv[2]))
    elif len(argv) == 3 and argv[0] == "backup":
        if (Path(argv[1]) / DATABASE).is_file():
            _copy_database(Path(argv[1]) / DATABASE, Path(argv[2]) / DATABASE)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
