"""Talks to macOS's built-in MIDI system (CoreMIDI) using only Python's
standard library (ctypes). No extra packages.

CoreMIDI calls our read function on its own thread with a "packet list". We
copy the bytes out, join SysEx pieces back together, and put whole messages
on a queue that the main thread reads.

Packet list layout (Apple's MIDIServices.h):
  MIDIPacketList: UInt32 numPackets, then the packets
  MIDIPacket:     UInt64 timeStamp, UInt16 length, Byte data[length]
On Apple silicon (ARM) each next packet starts on a 4-byte boundary; on
Intel there is no padding.
"""
import collections
import ctypes
import platform
import queue
import struct
import threading

from .sysex import SysexAssembler

COREMIDI_PATH = "/System/Library/Frameworks/CoreMIDI.framework/CoreMIDI"
COREFOUNDATION_PATH = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
kCFStringEncodingUTF8 = 0x08000100

MAX_PACKETS_PER_LIST = 1024        # flood guard: ignore the rest of a huge list
MAX_PACKET_BYTES = 65535


class MidiError(RuntimeError):
    pass


def is_arm():
    return platform.machine().lower() in ("arm64", "aarch64")


def parse_packet_list(read, arm):
    """read(offset, n) -> bytes. Returns a list of the packets' data.

    Pure function so it can be tested without a Mac.
    """
    num = struct.unpack("<I", read(0, 4))[0]
    out = []
    pos = 4
    for _ in range(min(num, MAX_PACKETS_PER_LIST)):
        header = read(pos, 10)
        length = struct.unpack("<H", header[8:10])[0]
        data = read(pos + 10, length) if length else b""
        out.append(data)
        pos = pos + 10 + length
        if arm:
            pos = (pos + 3) & ~3
    return out


def build_packet_list(data, arm=None):
    """One packet holding `data`, timestamp 0 (= send now)."""
    if len(data) > MAX_PACKET_BYTES:
        raise MidiError("message too long")
    body = struct.pack("<I", 1) + struct.pack("<QH", 0, len(data)) + bytes(data)
    # Room for at least Apple's declared struct size (4 + 268) so CoreMIDI
    # never reads past our buffer.
    if len(body) < 4 + 268:
        body += b"\x00" * (4 + 268 - len(body))
    return body


class CoreMIDI(object):
    """Thin, typed wrapper over the CoreMIDI C functions we use."""

    def __init__(self, coremidi_path=COREMIDI_PATH, cf_path=COREFOUNDATION_PATH):
        try:
            self.cm = ctypes.CDLL(coremidi_path)
            self.cf = ctypes.CDLL(cf_path)
        except OSError:
            raise MidiError("This Mac's MIDI system (CoreMIDI) couldn't be loaded.")
        cm, cf = self.cm, self.cf
        u32 = ctypes.c_uint32
        p = ctypes.POINTER
        self.ReadProc = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, u32]
        cf.CFStringGetCString.restype = ctypes.c_ubyte
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, u32]
        cf.CFRelease.restype = None
        cf.CFRelease.argtypes = [ctypes.c_void_p]

        self._runloop_mode = None
        try:
            cf.CFRunLoopRunInMode.restype = ctypes.c_int32
            cf.CFRunLoopRunInMode.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_ubyte]
            self._runloop_mode = ctypes.c_void_p.in_dll(cf, "kCFRunLoopDefaultMode").value
        except (AttributeError, ValueError):
            self._runloop_mode = None

        cm.MIDIClientCreate.restype = ctypes.c_int32
        cm.MIDIClientCreate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, p(u32)]
        cm.MIDIClientDispose.restype = ctypes.c_int32
        cm.MIDIClientDispose.argtypes = [u32]
        cm.MIDIInputPortCreate.restype = ctypes.c_int32
        cm.MIDIInputPortCreate.argtypes = [u32, ctypes.c_void_p, self.ReadProc, ctypes.c_void_p, p(u32)]
        cm.MIDIOutputPortCreate.restype = ctypes.c_int32
        cm.MIDIOutputPortCreate.argtypes = [u32, ctypes.c_void_p, p(u32)]
        cm.MIDIPortDispose.restype = ctypes.c_int32
        cm.MIDIPortDispose.argtypes = [u32]
        cm.MIDIGetNumberOfSources.restype = ctypes.c_ulong
        cm.MIDIGetNumberOfSources.argtypes = []
        cm.MIDIGetSource.restype = u32
        cm.MIDIGetSource.argtypes = [ctypes.c_ulong]
        cm.MIDIGetNumberOfDestinations.restype = ctypes.c_ulong
        cm.MIDIGetNumberOfDestinations.argtypes = []
        cm.MIDIGetDestination.restype = u32
        cm.MIDIGetDestination.argtypes = [ctypes.c_ulong]
        cm.MIDIObjectGetStringProperty.restype = ctypes.c_int32
        cm.MIDIObjectGetStringProperty.argtypes = [u32, ctypes.c_void_p, p(ctypes.c_void_p)]
        cm.MIDIPortConnectSource.restype = ctypes.c_int32
        cm.MIDIPortConnectSource.argtypes = [u32, u32, ctypes.c_void_p]
        cm.MIDIPortDisconnectSource.restype = ctypes.c_int32
        cm.MIDIPortDisconnectSource.argtypes = [u32, u32]
        cm.MIDISend.restype = ctypes.c_int32
        cm.MIDISend.argtypes = [u32, u32, ctypes.c_char_p]
        # Apple fills in the property-name constants only once the library has been
        # used: read straight after loading, they are NULL (seen on a real Mac, where
        # every device name then came back blank). So make one harmless call first,
        # and read them again later if they are still empty (see _keys).
        cm.MIDIGetNumberOfSources()
        self.kDisplayName = None
        self.kName = None
        self._keys()

    def _keys(self):
        """The two property-name constants, read when needed and never kept as NULL."""
        if not self.kDisplayName or not self.kName:
            try:
                self.kDisplayName = ctypes.c_void_p.in_dll(self.cm, "kMIDIPropertyDisplayName").value
                self.kName = ctypes.c_void_p.in_dll(self.cm, "kMIDIPropertyName").value
            except ValueError:
                raise MidiError("CoreMIDI is missing an expected setting name.")
        return [k for k in (self.kDisplayName, self.kName) if k]

    def pump(self, seconds=0.02):
        """Give macOS a moment to deliver device plug/unplug news, so the
        device list is current. Must be called on the thread that made the client."""
        if self._runloop_mode:
            self.cf.CFRunLoopRunInMode(self._runloop_mode, float(seconds), 0)
        else:
            import time
            time.sleep(seconds)

    def cfstr(self, s):
        ref = self.cf.CFStringCreateWithCString(None, s.encode("utf-8"), kCFStringEncodingUTF8)
        if not ref:
            raise MidiError("couldn't make a text value for CoreMIDI")
        return ref

    def pystr(self, ref):
        if not ref:
            return ""
        buf = ctypes.create_string_buffer(512)
        ok = self.cf.CFStringGetCString(ref, buf, 512, kCFStringEncodingUTF8)
        return buf.value.decode("utf-8", "replace") if ok else ""

    def endpoint_name(self, ep):
        for key in self._keys():
            out = ctypes.c_void_p()
            if self.cm.MIDIObjectGetStringProperty(ep, key, ctypes.byref(out)) == 0 and out.value:
                try:
                    name = self.pystr(out.value)
                finally:
                    self.cf.CFRelease(out.value)
                if name:
                    return name
        return ""

    def sources(self):
        n = min(int(self.cm.MIDIGetNumberOfSources()), 256)
        return [(self.cm.MIDIGetSource(i), self.endpoint_name(self.cm.MIDIGetSource(i))) for i in range(n)]

    def destinations(self):
        n = min(int(self.cm.MIDIGetNumberOfDestinations()), 256)
        return [(self.cm.MIDIGetDestination(i), self.endpoint_name(self.cm.MIDIGetDestination(i))) for i in range(n)]


class MidiPort(object):
    """One input (from the GT) and one output (to the GT).

    received: queue of whole SysEx messages (bytes).
    """

    # macOS may still be inside a callback while a port is being closed. Keep the last few
    # callbacks alive so it never calls memory Python has already freed.
    _recent_callbacks = collections.deque(maxlen=32)

    def __init__(self, api=None, arm=None):
        self.api = api or CoreMIDI()
        self.arm = is_arm() if arm is None else arm
        self.received = queue.Queue(maxsize=4096)
        self._client = ctypes.c_uint32(0)
        self._in = ctypes.c_uint32(0)
        self._out = ctypes.c_uint32(0)
        self._dest = None
        self._connected_sources = []
        self._asm = {}
        self._lock = threading.Lock()
        self.dropped = 0
        # Keep a reference so Python never frees the callback CoreMIDI holds
        self._cb = self.api.ReadProc(self._on_packets)
        self._recent_callbacks.append(self._cb)
        cm = self.api.cm
        name = self.api.cfstr("GT-1000 MCP")
        try:
            if cm.MIDIClientCreate(name, None, None, ctypes.byref(self._client)) != 0:
                raise MidiError("macOS wouldn't open a MIDI connection.")
            if cm.MIDIInputPortCreate(self._client.value, name, self._cb, None, ctypes.byref(self._in)) != 0:
                raise MidiError("macOS wouldn't open a MIDI input.")
            if cm.MIDIOutputPortCreate(self._client.value, name, ctypes.byref(self._out)) != 0:
                raise MidiError("macOS wouldn't open a MIDI output.")
        except MidiError:
            self.close()             # don't leave a half-open connection behind
            raise
        finally:
            self.api.cf.CFRelease(name)

    def _on_packets(self, pktlist, read_refcon, src_refcon):
        # Runs on CoreMIDI's thread. Never let an exception escape into C.
        try:
            if not pktlist:
                return
            base = pktlist

            def read(offset, n):
                return ctypes.string_at(base + offset, n)

            key = src_refcon or 0
            asm = self._asm.get(key)
            if asm is None:
                asm = self._asm[key] = SysexAssembler()
            for data in parse_packet_list(read, self.arm):
                for msg in asm.feed(data):
                    try:
                        self.received.put_nowait(msg)
                    except queue.Full:
                        self.dropped += 1
        except Exception:
            self.dropped += 1

    def listen_to(self, source, tag):
        st = self.api.cm.MIDIPortConnectSource(self._in.value, source, ctypes.c_void_p(tag))
        if st != 0:
            raise MidiError("couldn't listen to a MIDI device")
        self._connected_sources.append(source)

    def stop_listening(self):
        for s in self._connected_sources:
            self.api.cm.MIDIPortDisconnectSource(self._in.value, s)
        self._connected_sources = []
        self._asm = {}

    def set_destination(self, dest):
        self._dest = dest

    def send(self, data, dest=None):
        dest = self._dest if dest is None else dest
        if dest is None:
            raise MidiError("no MIDI device chosen")
        buf = build_packet_list(bytes(data))
        with self._lock:
            st = self.api.cm.MIDISend(self._out.value, dest, buf)
        if st != 0:
            raise MidiError("macOS refused to send to the GT (error %d)." % st)

    def drain(self):
        n = 0
        while n < 2 * self.received.maxsize:      # a flood can't keep this busy forever
            try:
                self.received.get_nowait()
                n += 1
            except queue.Empty:
                break
        return n

    def close(self):
        self.stop_listening()
        cm = self.api.cm
        for port in (self._in, self._out):
            if port.value:
                cm.MIDIPortDispose(port.value)
                port.value = 0
        if self._client.value:
            cm.MIDIClientDispose(self._client.value)
            self._client.value = 0
