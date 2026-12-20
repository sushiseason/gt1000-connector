import ctypes, os, random, struct, subprocess, tempfile, unittest
import _path
from fake_gt import FakeGT
from gt1000conn import coremidi, device as device_mod, sysex, spec
from gt1000conn.device import Device

HERE = os.path.dirname(os.path.abspath(__file__))


def packet_list(chunks, arm):
    out = struct.pack("<I", len(chunks))
    for c in chunks:
        out += struct.pack("<QH", 12345, len(c)) + c
        if arm:
            out += b"\x00" * ((4 - len(out) % 4) % 4)
    return out


class TestPackets(unittest.TestCase):
    def test_parse_both_layouts_fuzz(self):
        r = random.Random(5)
        for _ in range(2000):
            chunks = [bytes(r.randint(0, 255) for _ in range(r.randint(0, 300))) for _ in range(r.randint(0, 6))]
            for arm in (False, True):
                buf = packet_list(chunks, arm) + b"\xAA" * 8
                self.assertEqual(coremidi.parse_packet_list(lambda o, n: buf[o:o + n], arm), chunks)

    def test_flood_guard(self):
        buf = struct.pack("<I", 0xFFFFFFFF) + (struct.pack("<QH", 0, 1) + b"\xFE") * 2000
        got = coremidi.parse_packet_list(lambda o, n: buf[o:o + n].ljust(n, b"\0"), False)
        self.assertEqual(len(got), coremidi.MAX_PACKETS_PER_LIST)

    def test_build(self):
        m = sysex.build_dt1(0x10, 5, [1, 2, 3])
        b = coremidi.build_packet_list(m)
        self.assertGreaterEqual(len(b), 272)
        self.assertEqual(struct.unpack("<I", b[:4])[0], 1)
        self.assertEqual(struct.unpack("<Q", b[4:12])[0], 0)
        self.assertEqual(struct.unpack("<H", b[12:14])[0], len(m))
        self.assertEqual(b[14:14 + len(m)], m)
        for arm in (False, True):
            self.assertEqual(coremidi.parse_packet_list(lambda o, n: b[o:o + n], arm), [m])
        with self.assertRaises(coremidi.MidiError):
            coremidi.build_packet_list(b"\0" * 70000)

    def test_missing_library(self):
        with self.assertRaises(coremidi.MidiError):
            coremidi.CoreMIDI("/nonexistent/CoreMIDI", "/nonexistent/CF")


class TestThroughFakeLibrary(unittest.TestCase):
    """Runs the real ctypes code against a compiled stand-in with Apple's function signatures."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.lib_path = os.path.join(cls.tmp, "libfakecoremidi.so")
        subprocess.run(["gcc", "-shared", "-fPIC", "-O1", "-w", "-o", cls.lib_path, os.path.join(HERE, "fake_coremidi.c")], check=True)
        cls.lib = ctypes.CDLL(cls.lib_path)
        cls.lib.fake_last.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32)]
        cls.lib.fake_deliver.argtypes = [ctypes.c_char_p, ctypes.c_int]

    def counter(self, i):
        return self.lib.fake_counter(i)

    def make_port(self):
        api = coremidi.CoreMIDI(self.lib_path, self.lib_path)
        port = coremidi.MidiPort(api=api, arm=False)
        gt, lib = self.gt, self.lib
        real_send = port.send

        def send(data, dest=None):
            real_send(data, dest)
            buf = ctypes.create_string_buffer(70000)
            d = ctypes.c_uint32()
            n = lib.fake_last(buf, ctypes.byref(d))
            self.assertEqual(buf.raw[:n], bytes(data))
            if d.value != 21:
                return
            for reply in gt.handle(buf.raw[:n]):
                # split each reply over several packets and lists, with Active Sensing between
                cut = max(1, len(reply) // 3)
                lib.fake_deliver(packet_list([reply[:cut], b"\xFE", reply[cut:2 * cut]], False), 0)
                lib.fake_deliver(packet_list([reply[2 * cut:]], False), 0)
        port.send = send
        self.port = port
        return port

    def setUp(self):
        self.gt = FakeGT()
        self.gt.set_name(spec.TEMP_BASE[1], "Premium Drive")
        device_mod.REPLY_TIMEOUT = device_mod.CHUNK_TIMEOUT = device_mod.IDENTITY_TIMEOUT = 0.2
        self.dev = Device(self.make_port, sleep=lambda s: None, name_hint="")

    def test_connect_read_write_close(self):
        strings0 = self.counter(1)
        self.dev.connect()
        self.assertEqual(self.dev.model, "GT-1000CORE")
        self.assertEqual(self.dev.port_name, "GT-1000")
        self.assertGreaterEqual(self.counter(0), 1)             # run loop pumped
        self.assertEqual(self.counter(4), 2)                    # listening to both GT sources
        self.assertEqual(self.dev.read_name(spec.TEMP_BASE[1]), "Premium Drive")
        self.dev.write(spec.TEMP_BASE[1] + 300, list(range(100)) + list(range(100)))   # two DT1 messages
        self.assertEqual(self.gt.get(spec.TEMP_BASE[1] + 300, 200), bytes(list(range(100)) * 2))
        self.assertEqual(len(self.gt.writes), 2)
        self.assertEqual(self.port.dropped, 0)
        self.dev.close()
        self.assertEqual(self.counter(2), 0)                    # ports disposed
        self.assertEqual(self.counter(3), 0)                    # client disposed
        self.assertEqual(self.counter(1), strings0)             # every CF string released

    def test_name_constants_are_null_until_the_library_is_used(self):
        """Found on the real Mac: read too early, the property-name constants are NULL and
        every device name comes back blank. Each test starts a fresh copy of the library."""
        import shutil
        fresh = os.path.join(self.tmp, "fresh_%d.so" % id(self))
        shutil.copy(self.lib_path, fresh)
        raw = ctypes.CDLL(fresh)
        self.assertIsNone(ctypes.c_void_p.in_dll(raw, "kMIDIPropertyDisplayName").value)   # NULL straight after loading
        api = coremidi.CoreMIDI(fresh, fresh)
        self.assertTrue(api.kDisplayName and api.kName)
        self.assertEqual([n for _, n in api.sources()], ["GT-1000", "GT-1000 DAW CTRL"])
        api.kDisplayName = api.kName = None                    # even if lost, they are read again
        self.assertEqual([n for _, n in api.destinations()], ["GT-1000", "GT-1000 DAW CTRL"])

    def test_names_blank_at_first_like_a_real_mac(self):
        self.lib.fake_blank(8)            # 4 endpoints x 2 name keys fail on the first look
        self.dev.connect()
        self.assertEqual(self.dev.port_name, "GT-1000")
        self.assertGreaterEqual(self.counter(0), 2)
        self.dev.close()

    def test_send_failure_is_plain(self):
        self.dev.connect()
        self.lib.fake_set(0, 1)
        try:
            with self.assertRaises(coremidi.MidiError) as cm:
                self.dev.read(spec.TEMP_BASE[1], 4)
            self.assertIn("refused", str(cm.exception))
        finally:
            self.lib.fake_set(0, 0)
            self.dev.close()

    def test_callback_survives_garbage(self):
        self.dev.connect()
        r = random.Random(6)
        for _ in range(300):
            chunks = [bytes(r.randint(0, 255) for _ in range(r.randint(0, 50))) for _ in range(r.randint(0, 5))]
            self.lib.fake_deliver(packet_list(chunks, False), r.randint(0, 1))
        self.port.drain()
        self.assertEqual(self.dev.read_name(spec.TEMP_BASE[1]), "Premium Drive")
        self.dev.close()

    def test_queue_flood_is_capped(self):
        self.dev.connect()
        m = sysex.build_dt1(0x10, 1, [1])
        for _ in range(6000):
            self.lib.fake_deliver(packet_list([m], False), 0)
        self.assertEqual(self.port.received.qsize(), 4096)
        self.assertGreater(self.port.dropped, 0)
        self.assertEqual(self.dev.read_name(spec.TEMP_BASE[1]), "Premium Drive")
        self.dev.close()

    def test_no_devices(self):
        self.lib.fake_set(1, 0); self.lib.fake_set(2, 0)
        try:
            with self.assertRaises(device_mod.NotFound):
                self.dev.connect()
            self.assertEqual(self.counter(3), 0)
        finally:
            self.lib.fake_set(1, 2); self.lib.fake_set(2, 2)

    def test_reconnect_many_times_no_leak(self):
        for _ in range(200):
            self.dev.connect()
            self.dev.read(spec.TEMP_BASE[1], 16)
            self.dev.close()
        self.assertEqual((self.counter(2), self.counter(3)), (0, 0))


if __name__ == "__main__":
    unittest.main()
