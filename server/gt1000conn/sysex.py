"""Roland/BOSS SysEx messages for the GT-1000 / GT-1000CORE.

Everything here is pure: bytes in, bytes out. No MIDI ports, no threads.

Message shapes (BOSS GT-1000 MIDI Implementation):
  RQ1 (ask for data):  F0 41 dev 00 00 00 4F 11 a1 a2 a3 a4 s1 s2 s3 s4 sum F7
  DT1 (data / write):  F0 41 dev 00 00 00 4F 12 a1 a2 a3 a4 d...        sum F7
  Identity request:    F0 7E 7F 06 01 F7
  Identity reply:      F0 7E dev 06 02 41 4F 03 00 00 rev1 00 rev3 00 F7

Addresses and sizes use 7 bits per byte, so "00 00 01 00" means 128.
"""

ROLAND = 0x41
MODEL = (0x00, 0x00, 0x00, 0x4F)
RQ1 = 0x11
DT1 = 0x12
BROADCAST = 0x7F
IDENTITY_REQUEST = bytes([0xF0, 0x7E, 0x7F, 0x06, 0x01, 0xF7])
GT_FAMILY = (0x4F, 0x03)

# Largest address the 4-byte, 7-bit address space can hold
MAX_ADDR = (1 << 28) - 1
# Data bytes per DT1 we send. Kept well under CoreMIDI's 256-byte packet.
MAX_DT1_DATA = 128


class SysexError(ValueError):
    pass


def addr_to_int(a):
    """(a1, a2, a3, a4) -> number. Each byte must be 0-127."""
    if len(a) != 4:
        raise SysexError("address must be 4 bytes")
    n = 0
    for b in a:
        if not isinstance(b, int) or isinstance(b, bool) or b < 0 or b > 127:
            raise SysexError("address byte out of range")
        n = (n << 7) | b
    return n


def int_to_addr(n):
    if not isinstance(n, int) or isinstance(n, bool) or n < 0 or n > MAX_ADDR:
        raise SysexError("address out of range")
    return ((n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F)


def addr_hex(n):
    return " ".join("%02X" % b for b in int_to_addr(n))


def checksum(body):
    """Roland checksum over address + data bytes."""
    s = 0
    for b in body:
        s += b
    return (128 - (s % 128)) % 128


def _check_dev(dev):
    if not isinstance(dev, int) or isinstance(dev, bool) or dev < 0 or dev > 0x7F:
        raise SysexError("device id out of range")
    if 0x20 <= dev < 0x7F:
        raise SysexError("device id must be 0x00-0x1F or 0x7F")


def build_rq1(dev, addr, size):
    _check_dev(dev)
    if not isinstance(size, int) or isinstance(size, bool) or size < 1 or size > MAX_ADDR:
        raise SysexError("size out of range")
    if addr + size - 1 > MAX_ADDR:
        raise SysexError("request runs past the end of the address space")
    body = list(int_to_addr(addr)) + list(int_to_addr(size))
    return bytes([0xF0, ROLAND, dev]) + bytes(MODEL) + bytes([RQ1] + body + [checksum(body), 0xF7])


def build_dt1(dev, addr, data):
    _check_dev(dev)
    data = list(data)
    if not data:
        raise SysexError("no data to send")
    if len(data) > MAX_DT1_DATA:
        raise SysexError("too much data for one message")
    for b in data:
        if not isinstance(b, int) or isinstance(b, bool) or b < 0 or b > 127:
            raise SysexError("data byte out of range")
    if addr + len(data) - 1 > MAX_ADDR:
        raise SysexError("write runs past the end of the address space")
    body = list(int_to_addr(addr)) + data
    return bytes([0xF0, ROLAND, dev]) + bytes(MODEL) + bytes([DT1] + body + [checksum(body), 0xF7])


def parse(msg):
    """Classify one complete SysEx message (F0 ... F7).

    Returns one of:
      ("dt1", dev, addr_int, bytes_data)
      ("identity", dev, family_tuple, revision_tuple)
      None  -- anything else, malformed, or a bad checksum
    """
    if not isinstance(msg, (bytes, bytearray)):
        return None
    if len(msg) < 6 or msg[0] != 0xF0 or msg[-1] != 0xF7:
        return None
    inner = msg[1:-1]
    for b in inner:
        if b > 0x7F:
            return None
    # Identity reply
    if len(inner) == 13 and inner[0] == 0x7E and inner[2] == 0x06 and inner[3] == 0x02 and inner[4] == ROLAND:
        return ("identity", inner[1], (inner[5], inner[6]), (inner[7], inner[8], inner[9], inner[10], inner[11], inner[12]))
    # DT1 from a GT-1000
    if len(inner) >= 13 and inner[0] == ROLAND and tuple(inner[2:6]) == MODEL and inner[6] == DT1:
        body = inner[7:-1]
        if len(body) < 5:
            return None
        if checksum(body) != inner[-1]:
            return None
        return ("dt1", inner[1], addr_to_int(body[0:4]), bytes(body[4:]))
    return None


def nibbles_encode(value, count):
    """Value -> `count` bytes of 4 bits each, most significant first."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value >= 16 ** count:
        raise SysexError("value does not fit")
    return [(value >> (4 * (count - 1 - i))) & 0x0F for i in range(count)]


def nibbles_decode(data):
    v = 0
    for b in data:
        if b < 0 or b > 0x0F:
            raise SysexError("nibble byte over 15")
        v = (v << 4) | b
    return v


class SysexAssembler:
    """Collects raw MIDI bytes (which may arrive split across packets, with
    real-time bytes like Active Sensing mixed in) and yields whole SysEx
    messages. Anything malformed is dropped."""

    MAX_LEN = 4096

    def __init__(self):
        self._buf = None

    def feed(self, data):
        out = []
        for b in data:
            if b >= 0xF8:          # real-time bytes can appear anywhere; ignore
                continue
            if b == 0xF0:
                self._buf = bytearray([0xF0])
                continue
            if self._buf is None:
                continue           # not inside a SysEx (notes, CCs, PCs): ignore
            if b == 0xF7:
                self._buf.append(0xF7)
                out.append(bytes(self._buf))
                self._buf = None
                continue
            if b >= 0x80:          # any other status byte aborts the SysEx
                self._buf = None
                continue
            self._buf.append(b)
            if len(self._buf) > self.MAX_LEN:
                self._buf = None   # runaway message: drop it
        return out
