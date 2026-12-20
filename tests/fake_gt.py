"""A simulated GT-1000CORE for tests. It keeps a memory of bytes and answers
RQ1/DT1/identity messages the way BOSS's MIDI Implementation describes."""
import queue
import random

from gt1000conn import spec, sysex
from gt1000conn.sysex import SysexAssembler


class FakeGT(object):
    def __init__(self, model_byte=0x02, dev=0x10, seed=1):
        self.mem = {}
        self.dev = dev
        self.model_byte = model_byte
        self.online = True
        self.answer_identity = True
        self.corrupt = False
        self.ignore_writes = False       # simulates a GT that doesn't keep a value
        self.reply_chunk = 64
        self.writes = []                 # (addr, bytes) of every DT1 received
        self.requests = 0
        self.rng = random.Random(seed)
        self.select_lag = 0              # after a patch change, this many reads still show the old patch
        self._pending_load = None
        self.lag_reads = 0               # after a write, this many reads still show the old bytes
        self._lagging = {}
        self.names_need_editor = False
        self.reject_chain = False
        self.silent_ranges = []          # (start, end) address ranges that never answer
        self.preset_names = {}
        self.put(spec.SYSTEM_PATCH_NUMBER, sysex.nibbles_encode(0, 4))

    def put(self, addr, data):
        for i, b in enumerate(data):
            self.mem[addr + i] = b

    def get(self, addr, n):
        return bytes(self._byte(addr + i) for i in range(n))

    def _byte(self, a):
        k = a - spec.PATCH_NAMES_BASE
        if 0 <= k < 500 * 16:
            n, i = divmod(k, 16)
            if n < 250:
                return self.mem.get(spec.user_area_base(1, n) + i, 0x20)
            return self.preset_names.get(n, "Preset %d" % (n - 249)).ljust(16).encode("ascii")[i]
        return self.mem.get(a, 0)

    def editor_mode(self):
        return self.mem.get(spec.EDITOR_MODE, 0) == 1

    def set_name(self, base, name):
        self.put(base, name.ljust(16).encode("ascii")[:16])

    def _inside(self):
        """Addresses in the current-patch area that lie inside a multi-byte setting."""
        if getattr(self, "_inside_set", None) is None:
            s = set()
            for area, o, table, _ in spec.BLOCKS.values():
                for p in spec.tables()[table]["params"]:
                    for k in range(1, p.bytes):
                        s.add(spec.TEMP_BASE[area] + o + p.offset + k)
            self._inside_set = s
        return self._inside_set

    def _load(self, n):
        for area, o, size in spec.patch_layout(self.model_byte != 0x02):
            self.put(spec.TEMP_BASE[area] + o, self.get(spec.user_area_base(area, n) + o, size))

    def handle(self, msg):
        """One message in -> list of reply messages (bytes)."""
        if not self.online:
            return []
        msg = bytes(msg)
        if self.mem.get(spec.SYSTEM_USB_IN_THRU, 0) in (2, 3) and not getattr(self, "_echoing", False):
            # USB IN THRU = USB OUT: the GT sends back whatever it receives, then acts on it
            self._echoing = True
            try:
                return [msg] + self.handle(msg)
            finally:
                self._echoing = False
        if msg == sysex.IDENTITY_REQUEST:
            if not self.answer_identity:
                return []
            return [bytes([0xF0, 0x7E, self.dev, 0x06, 0x02, 0x41, 0x4F, 0x03, 0x00, 0x00,
                           self.model_byte, 0x00, 0x00, 0x00, 0xF7])]
        if len(msg) < 14 or msg[0] != 0xF0 or msg[-1] != 0xF7 or msg[1] != 0x41:
            return []
        if msg[2] not in (self.dev, 0x7F) or tuple(msg[3:7]) != sysex.MODEL:
            return []
        body = msg[8:-2]
        if sysex.checksum(body) != msg[-2]:
            return []
        addr = sysex.addr_to_int(body[0:4])
        if msg[7] == sysex.RQ1:
            if len(body) != 8:
                return []
            self.requests += 1
            if self._pending_load:
                self._pending_load[1] -= 1
                if self._pending_load[1] <= 0:
                    self._load(self._pending_load[0])
                    self._pending_load = None
            size = sysex.addr_to_int(body[4:8])
            if any(s <= addr + size - 1 and addr <= e for s, e in self.silent_ranges):
                return []
            # Like the real GT: no answer to a read that starts or stops in the middle
            # of a setting that is several bytes long.
            if addr in self._inside() or (addr + size) in self._inside():
                return []
            if self.names_need_editor and not self.editor_mode() and \
                    spec.PATCH_NAMES_BASE <= addr < spec.PATCH_NAMES_BASE + 8000:
                return []
            out = []
            whole = bytearray(self.get(addr, size))
            for a, (old, left) in list(self._lagging.items()):
                if addr <= a < addr + size:
                    whole[a - addr] = old
                    if left <= 1:
                        del self._lagging[a]
                    else:
                        self._lagging[a] = (old, left - 1)
            pos = 0
            while pos < size:
                n = min(self.reply_chunk, size - pos)
                m = bytearray(sysex.build_dt1(self.dev, addr + pos, list(whole[pos:pos + n])))
                if self.corrupt:
                    m[-2] = (m[-2] + 1) % 128
                out.append(bytes(m))
                pos += n
            return out
        if msg[7] == sysex.DT1:
            data = body[4:]
            self.writes.append((addr, bytes(data)))
            chain0 = spec.TEMP_BASE[1] + spec.off(0x10, 0) + 0x68
            if self.reject_chain and addr <= chain0 < addr + len(data):
                return []
            if not self.ignore_writes:
                if self.lag_reads:
                    for i, b in enumerate(data):
                        if self._byte(addr + i) != b:
                            self._lagging[addr + i] = (self._byte(addr + i), self.lag_reads)
                self.put(addr, data)
                if addr == spec.SYSTEM_PATCH_NUMBER and len(data) == 4:
                    n = sysex.nibbles_decode(data)
                    if n < 250:       # selecting a user patch loads it as the playing patch
                        if self.select_lag:
                            self._pending_load = [n, self.select_lag]
                        else:
                            self._load(n)
            return []
        return []


class FakeApi(object):
    blank_looks = 0          # class-wide: the first N looks return blank names (seen on a real Mac)

    def __init__(self, names):
        self.names = names
        self.pumped = 0
        self.looks = 0

    def pump(self, seconds=0.02):
        self.pumped += 1

    def _names(self):
        self.looks += 1
        if self.looks <= 2 * FakeApi.blank_looks:
            return ["" for _ in self.names]
        return self.names

    def sources(self):
        return [(100 + i, n) for i, n in enumerate(self._names())]

    def destinations(self):
        return [(200 + i, n) for i, n in enumerate(self._names())]


class FakePort(object):
    """Stands in for coremidi.MidiPort. Replies travel as raw bytes, split at
    random places with Active Sensing (FE) mixed in, through the real assembler."""

    def __init__(self, gt, names=("GT-1000 MIDI 1", "GT-1000 MIDI 2", "IAC Driver Bus 1"), gt_dest=200):
        self.gt = gt
        self.api = FakeApi(list(names))
        self.received = queue.Queue(maxsize=4096)
        self._asm = SysexAssembler()
        self._dest = None
        self.gt_dest = gt_dest
        self.listening = []
        self.closed = False
        self.sent = []

    def listen_to(self, source, tag):
        self.listening.append(source)

    def stop_listening(self):
        self.listening = []

    def set_destination(self, dest):
        self._dest = dest

    def send(self, data, dest=None):
        dest = self._dest if dest is None else dest
        assert dest is not None
        self.sent.append((dest, bytes(data)))
        if dest != self.gt_dest:
            return
        for reply in self.gt.handle(data):
            raw = bytearray()
            for b in reply:
                if self.gt.rng.random() < 0.05:
                    raw.append(0xFE)
                raw.append(b)
            pos = 0
            while pos < len(raw):
                n = self.gt.rng.randint(1, 40)
                for m in self._asm.feed(bytes(raw[pos:pos + n])):
                    self.received.put_nowait(m)
                pos += n

    def drain(self):
        n = 0
        while True:
            try:
                self.received.get_nowait()
                n += 1
            except queue.Empty:
                return n

    def close(self):
        self.closed = True


def fill_random_patch(gt, base_of_area, rng, full_size=False):
    """Give a patch valid random contents in every block of the layout."""
    for area, o, size in spec.patch_layout(full_size):
        gt.put(base_of_area(area) + o, [rng.randint(0, 15) for _ in range(size)])
