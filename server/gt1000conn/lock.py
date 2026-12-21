"""One-at-a-time guard. If two copies of this program are running (Claude
Desktop can start more than one), only one may talk to the GT at any moment.
Each tool call holds a lock file for its whole duration; the other copy waits
its turn, and gives up with a plain message if the wait is too long."""
import os
import time

try:
    import fcntl
except ImportError:          # not a Mac/Linux system
    fcntl = None

WAIT_SECONDS = 10


class Busy(Exception):
    pass


class CallLock(object):
    def __init__(self, path, wait=WAIT_SECONDS, clock=time.monotonic, sleep=time.sleep):
        self.path = path
        self.wait = wait
        self._clock = clock
        self._sleep = sleep
        self._fd = None

    def __enter__(self):
        if fcntl is None:
            return self
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        end = self._clock() + self.wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if self._clock() >= end:
                    os.close(fd)
                    raise Busy()
                self._sleep(0.05)
        self._fd = fd
        return self

    def __exit__(self, *exc):
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
        return False
