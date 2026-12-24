"""Locking for objects and functions shared between request threads."""

import functools
import threading


class ReentrantLock:
    """An RLock that can also say whether it is held (RLock.locked() needs Python 3.14)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._depth = 0

    def __enter__(self) -> "ReentrantLock":
        self._lock.acquire()
        self._depth += 1
        return self

    def __exit__(self, *exc: object) -> None:
        self._depth -= 1
        self._lock.release()

    def locked(self) -> bool:
        return self._depth > 0


def synchronized(lock_attribute: str):
    """Run the method while holding ``self.<lock_attribute>``."""

    def decorate(method):
        @functools.wraps(method)
        def locked(self, *args, **kwargs):
            with getattr(self, lock_attribute):
                return method(self, *args, **kwargs)

        return locked

    return decorate


def locked_by(lock):
    """Run the function while holding ``lock``."""

    def decorate(function):
        @functools.wraps(function)
        def locked(*args, **kwargs):
            with lock:
                return function(*args, **kwargs)

        return locked

    return decorate
