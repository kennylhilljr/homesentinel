"""Where the files that must survive a reinstall live.

The credential key and the TLS certificates sit in the same folder as the
database: the folder of DB_PATH when it is set (the installed service), else
this folder (a checkout or the container).
"""

import os

CODE_DIR = os.path.dirname(os.path.abspath(__file__))


def data_dir() -> str:
    db_path = os.getenv("DB_PATH")
    return os.path.dirname(os.path.abspath(db_path)) if db_path else CODE_DIR


def write_new_file(path: str, content: bytes) -> None:
    """Create `path` readable by the owner only. Fails if it already exists."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)


def state_path(name: str) -> str:
    """Path of a state file in the data folder.

    A copy that an earlier version left beside the code is carried over first. The
    original stays where it is, and an existing file is never overwritten.
    """
    path = os.path.join(data_dir(), name)
    legacy = os.path.join(CODE_DIR, name)
    if path != legacy and not os.path.exists(path) and os.path.isfile(legacy):
        with open(legacy, "rb") as handle:
            write_new_file(path, handle.read())
    return path
