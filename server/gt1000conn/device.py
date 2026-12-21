"""Conversation with the GT-1000 / GT-1000CORE: find it, read, write, verify.

All reads and writes go through read() and write(). write() always reads the
same bytes back and fails loudly if the GT doesn't hold what was sent.
"""
import hashlib
import os
import queue
import time

from . import spec, sysex

REPLY_TIMEOUT = 0.8      # seconds to wait for the first reply to a read
CHUNK_TIMEOUT = 0.5      # seconds to wait between reply pieces of one read
IDENTITY_TIMEOUT = 0.6
WRITE_GAP = 0.01         # pause between write messages
FIND_TRIES = 12          # looks at the Mac's MIDI device list this many times...
FIND_GAP = 0.2           # ...this far apart, before deciding the GT isn't there. Seen on a
                         # real Mac: the first look returns the devices with BLANK names;
                         # a moment later the names are filled in.
SETTLE_TRIES = 5         # read-backs after a write before deciding the GT didn't keep it
SETTLE_GAP = 0.1         # seconds between those read-backs (a real GT can report the old
                         # value for a moment after a change)

MODELS = {0x00: "GT-1000", 0x01: "GT-1000L", 0x02: "GT-1000CORE"}


class GTError(RuntimeError):
    """A problem to show the user as-is (plain wording, no secrets)."""


class NotFound(GTError):
    pass


class NoReply(GTError):
    pass


class Device(object):
    def __init__(self, port_factory, clock=time.monotonic, sleep=time.sleep, log=None, name_hint=None):
        self._port_factory = port_factory
        self._clock = clock
        self._sleep = sleep
        self._log = log or (lambda *a: None)
        self._name_hint = name_hint if name_hint is not None else os.environ.get("GT1000_MIDI_NAME", "")
        self.port = None
        self.dev = sysex.BROADCAST
        self.model = None
        self.revision = None
        self.port_name = None

    # ---------------------------------------------------------------- connect
    @property
    def connected(self):
        return self.port is not None and self.model is not None

    @property
    def full_size(self):
        return self.model in ("GT-1000", "GT-1000L")

    def _wanted(self, name):
        n = (name or "").lower()
        if self._name_hint:
            return self._name_hint.lower()[:64] in n
        return "gt-1000" in n or "gt1000" in n

    def connect(self):
        if self.connected:
            return
        if self.port is None:
            self.port = self._port_factory()
        api = self.port.api
        pump = getattr(api, "pump", None)
        sources = dests = []
        for attempt in range(FIND_TRIES):
            if pump:
                pump(0.02 if attempt == 0 else FIND_GAP)
            sources = [(ep, nm) for ep, nm in api.sources() if self._wanted(nm)]
            dests = [(ep, nm) for ep, nm in api.destinations() if self._wanted(nm)]
            if sources and dests:
                break
        if not sources or not dests:
            self.close()
            raise NotFound(
                "The GT-1000 isn't showing up in this Mac's MIDI devices. Check that it's "
                "switched on and plugged in by USB (the USB port on the GT, not a MIDI cable), "
                "then try again. If BOSS TONE STUDIO can see it, this program should too.")
        # Prefer ports whose name doesn't look like a secondary/DAW port
        def rank(item):
            nm = item[1].lower()
            return (("daw" in nm) or ("ctrl" in nm) or nm.rstrip().endswith("2"), nm)
        sources.sort(key=rank)
        dests.sort(key=rank)
        self.port.stop_listening()
        for i, (ep, _) in enumerate(sources):
            self.port.listen_to(ep, i + 1)
        for ep, nm in dests:
            self.port.drain()
            self.port.send(sysex.IDENTITY_REQUEST, dest=ep)
            ident = self._wait_identity()
            if ident is not None:
                dev, rev = ident
                self.port.set_destination(ep)
                self.dev = dev
                self.revision = rev
                self.model = MODELS.get(rev[2], "GT-1000 family")
                self.port_name = nm
                self._log("connected", self.model)
                return
        self.close()
        raise NoReply(
            "Found the GT-1000 in the Mac's MIDI list, but it didn't answer. Turn the GT off "
            "and on again, wait for it to finish starting, then try again.")

    def _wait_identity(self):
        end = self._clock() + IDENTITY_TIMEOUT
        while True:
            left = end - self._clock()
            if left <= 0:
                return None
            try:
                msg = self.port.received.get(timeout=min(left, 0.1))
            except queue.Empty:
                continue
            p = sysex.parse(msg)
            if p and p[0] == "identity" and p[2] == sysex.GT_FAMILY:
                dev = p[1]
                if dev > 0x1F:
                    continue
                return dev, p[3]

    def close(self):
        if self.port is not None:
            try:
                self.port.close()
            except Exception:
                pass
        self.port = None
        self.model = None
        self.dev = sysex.BROADCAST

    def drop(self):
        """Forget the connection after a failure, so the next call re-checks."""
        self.close()

    # ---------------------------------------------------------- read / write
    def read(self, addr, size):
        if size < 1 or size > 16384:
            raise GTError("internal: read size out of range")
        self.port.drain()
        self.port.send(sysex.build_rq1(self.dev, addr, size))
        buf = [None] * size
        missing = size
        deadline = self._clock() + REPLY_TIMEOUT
        while missing:
            left = deadline - self._clock()
            if left <= 0:
                raise NoReply("The GT stopped answering (no reply at %s). Check the USB cable "
                              "and that the GT is on." % sysex.addr_hex(addr))
            try:
                msg = self.port.received.get(timeout=min(left, 0.1))
            except queue.Empty:
                continue
            p = sysex.parse(msg)
            if not p or p[0] != "dt1" or p[1] != self.dev:
                continue
            start, data = p[2], p[3]
            before = missing
            for i, b in enumerate(data):
                k = start + i - addr
                if 0 <= k < size and buf[k] is None:
                    buf[k] = b
                    missing -= 1
            # Only a piece of the answer buys more time. Other data from the GT must not,
            # or a steady stream of it would keep this waiting forever.
            if missing < before:
                deadline = self._clock() + CHUNK_TIMEOUT
        return bytes(buf)

    def write(self, addr, data, verify=True, together=()):
        """Send data to the GT. `together` lists (start, length) runs inside the
        data that must travel in one message (BOSS "group parameters")."""
        data = bytes(data)
        for start, end in split_points(len(data), together):
            self.port.send(sysex.build_dt1(self.dev, addr + start, data[start:end]))
            self._sleep(WRITE_GAP)
        if verify:
            back = self.read_settled(addr, data)
            if back != data:
                raise GTError("The GT didn't keep the value that was sent (at %s). Nothing else "
                              "was changed." % sysex.addr_hex(addr))

    def read_settled(self, addr, expect):
        """Read back after a write. If the GT still shows something else, wait a
        moment and read again, a few times, before giving that answer."""
        expect = bytes(expect)
        back = self.read(addr, len(expect))
        tries = 1
        while back != expect and tries < SETTLE_TRIES:
            self._sleep(SETTLE_GAP)
            back = self.read(addr, len(expect))
            tries += 1
        return back

    # --------------------------------------------------------------- patches
    def current_patch_number(self):
        n = sysex.nibbles_decode(self.read(spec.SYSTEM_PATCH_NUMBER, 4))
        if n > 499:
            raise GTError("The GT reported an impossible patch number.")
        return n

    def read_name(self, base):
        raw = self.read(base, 16)
        return clean_name(raw)

    def temp_addr(self, area, offset):
        return spec.TEMP_BASE[area] + offset

    def fx_type(self, fx):
        area, o, _, _ = spec.BLOCKS[fx]
        raw = self.read(self.temp_addr(area, o) + 1, 1)[0]
        if raw >= len(spec.FX_TYPES):
            raise GTError("The GT reported an unknown FX type.")
        return spec.FX_TYPES[raw]

    def read_layout(self, base_of_area, progress=None):
        """Read every block of one patch. base_of_area(area) -> start address."""
        out = []
        for area, o, size in spec.patch_layout(self.full_size):
            out.append((area, o, self.read(base_of_area(area) + o, size)))
        return out

    def write_layout(self, base_of_area, blocks):
        groups = spec.group_runs()
        for area, o, data in blocks:
            self.write(base_of_area(area) + o, data, verify=True, together=groups.get((area, o), ()))


def split_points(length, together=()):
    """(start, end) pieces of at most MAX_DT1_DATA bytes that never cut through a
    run listed in `together`."""
    edges = {0, length}
    for start, n in together:
        if n > sysex.MAX_DT1_DATA or start < 0 or start + n > length:
            raise GTError("internal: group run doesn't fit one message")
        edges.add(start)
        edges.add(start + n)
    edges = sorted(edges)
    out = []
    for a, b in zip(edges, edges[1:]):
        pos = a
        while pos < b:
            end = min(pos + sysex.MAX_DT1_DATA, b)
            out.append((pos, end))
            pos = end
    return out


def clean_name(raw):
    s = "".join(chr(b) if 32 <= b <= 126 else " " for b in raw)
    return s.rstrip()


def layout_digest(blocks):
    h = hashlib.sha256()
    for area, o, data in blocks:
        h.update(bytes([area]))
        h.update(o.to_bytes(4, "big"))
        h.update(len(data).to_bytes(4, "big"))
        h.update(data)
    return h.hexdigest()
