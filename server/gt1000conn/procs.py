"""Is BOSS TONE STUDIO for the GT-1000 open? Two programs editing the GT at
the same time can mix up each other's messages, so edits are refused while
it is running."""
import subprocess
import time

PGREP = "/usr/bin/pgrep"
CACHE_SECONDS = 3


class StudioCheck(object):
    def __init__(self, run=None, clock=time.monotonic):
        self._run = run or self._pgrep
        self._clock = clock
        self._at = None
        self._value = False

    @staticmethod
    def _pgrep():
        """Lines of 'pid command line' for processes with TONE STUDIO in the command line."""
        try:
            p = subprocess.run([PGREP, "-fil", "TONE STUDIO"], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return ""
        return p.stdout[:20000].decode("utf-8", "replace")

    def __call__(self):
        now = self._clock()
        if self._at is None or now - self._at > CACHE_SECONDS:
            try:
                out = self._run()
            except Exception:
                out = ""
            self._value = any(("gt-1000" in line.lower() or "gt1000" in line.lower())
                              and "connector" not in line.lower()
                              for line in str(out).splitlines())
            self._at = now
        return self._value
