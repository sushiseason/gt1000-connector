import random, unittest
import _path
from gt1000conn import sysex
from gt1000conn.sysex import SysexAssembler, SysexError


class TestSysex(unittest.TestCase):
    def test_known_messages(self):
        # Captured GT-1000 traffic documented in pygt1000's constants
        self.assertEqual(sysex.build_dt1(0x10, sysex.addr_to_int((0x7F, 0, 0, 1)), [1]),
                         bytes([0xF0, 0x41, 0x10, 0, 0, 0, 0x4F, 0x12, 0x7F, 0, 0, 1, 1, 0x7F, 0xF7]))
        self.assertEqual(sysex.build_rq1(0x10, sysex.addr_to_int((0x7F, 0, 0, 3)), 1),
                         bytes([0xF0, 0x41, 0x10, 0, 0, 0, 0x4F, 0x11, 0x7F, 0, 0, 3, 0, 0, 0, 1, 0x7D, 0xF7]))
        self.assertEqual(sysex.build_rq1(0x10, sysex.addr_to_int((0x52, 0, 0, 0)), 128),
                         bytes([0xF0, 0x41, 0x10, 0, 0, 0, 0x4F, 0x11, 0x52, 0, 0, 0, 0, 0, 1, 0, 0x2D, 0xF7]))
        self.assertEqual(sysex.build_dt1(0x10, sysex.addr_to_int((0x7F, 0, 0, 0)), [8])[-2], 0x79)

    def test_addr_roundtrip_fuzz(self):
        r = random.Random(7)
        for _ in range(5000):
            n = r.randint(0, sysex.MAX_ADDR)
            self.assertEqual(sysex.addr_to_int(sysex.int_to_addr(n)), n)
        for bad in (-1, sysex.MAX_ADDR + 1, 1.5, True, "1", None):
            with self.assertRaises(SysexError):
                sysex.int_to_addr(bad)
        for bad in ((0, 0, 0), (0, 0, 0, 128), (0, 0, 0, -1), (0, 0, 0, True), (0, 0, 0, 1.0)):
            with self.assertRaises(SysexError):
                sysex.addr_to_int(bad)

    def test_dt1_roundtrip_fuzz(self):
        r = random.Random(8)
        for _ in range(3000):
            dev = r.choice(list(range(0x20)) + [0x7F])
            n = r.randint(1, sysex.MAX_DT1_DATA)
            addr = r.randint(0, sysex.MAX_ADDR - n)
            data = [r.randint(0, 127) for _ in range(n)]
            m = sysex.build_dt1(dev, addr, data)
            self.assertTrue(all(b < 0x80 for b in m[1:-1]))
            self.assertEqual(sysex.parse(m), ("dt1", dev, addr, bytes(data)))
            # any single corrupted byte in address/data/checksum is rejected
            i = r.randint(8, len(m) - 2)
            bad = bytearray(m); bad[i] = (bad[i] + r.randint(1, 127)) % 128
            self.assertIsNone(sysex.parse(bytes(bad)))

    def test_build_rejects(self):
        a = 100
        for dev in (-1, 0x20, 0x7E, 0x80, True, 1.0, "1"):
            with self.assertRaises(SysexError):
                sysex.build_dt1(dev, a, [1])
            with self.assertRaises(SysexError):
                sysex.build_rq1(dev, a, 1)
        for data in ([], [128], [-1], [1.0], [True], [0] * (sysex.MAX_DT1_DATA + 1)):
            with self.assertRaises(SysexError):
                sysex.build_dt1(0x10, a, data)
        for size in (0, -1, sysex.MAX_ADDR + 1, 1.0, True):
            with self.assertRaises(SysexError):
                sysex.build_rq1(0x10, a, size)
        with self.assertRaises(SysexError):
            sysex.build_rq1(0x10, sysex.MAX_ADDR, 2)
        with self.assertRaises(SysexError):
            sysex.build_dt1(0x10, sysex.MAX_ADDR, [1, 2])

    def test_parse_garbage_never_raises(self):
        r = random.Random(9)
        for _ in range(20000):
            n = r.randint(0, 40)
            m = bytes(r.randint(0, 255) for _ in range(n))
            sysex.parse(m)
            sysex.parse(b"\xF0" + m + b"\xF7")
            sysex.parse(bytes([0xF0, 0x41, 0x10, 0, 0, 0, 0x4F, 0x12]) + m + b"\xF7")
        for x in (None, "x", 5, [], b"", b"\xF0\xF7"):
            self.assertIsNone(sysex.parse(x))

    def test_identity(self):
        m = bytes([0xF0, 0x7E, 0x10, 6, 2, 0x41, 0x4F, 3, 0, 0, 2, 0, 0, 0, 0xF7])
        self.assertEqual(sysex.parse(m), ("identity", 0x10, (0x4F, 3), (0, 0, 2, 0, 0, 0)))

    def test_nibbles(self):
        for v in (0, 1, 15, 16, 499, 1200, 2500, 65535):
            self.assertEqual(sysex.nibbles_decode(sysex.nibbles_encode(v, 4)), v)
        self.assertEqual(sysex.nibbles_encode(0x1F3, 4), [0, 1, 15, 3])
        for bad in (-1, 65536, 1.0, True):
            with self.assertRaises(SysexError):
                sysex.nibbles_encode(bad, 4)
        with self.assertRaises(SysexError):
            sysex.nibbles_decode([0, 16])

    def test_assembler_fuzz(self):
        r = random.Random(10)
        for _ in range(400):
            msgs = []
            stream = bytearray()
            for _ in range(r.randint(1, 6)):
                kind = r.random()
                if kind < 0.6:
                    m = sysex.build_dt1(0x10, r.randint(0, 10 ** 6), [r.randint(0, 127) for _ in range(r.randint(1, 100))])
                    msgs.append(m)
                    for b in m:
                        if r.random() < 0.1:
                            stream.append(r.choice([0xFE, 0xF8]))   # real-time bytes inside SysEx
                        stream.append(b)
                elif kind < 0.8:
                    stream += bytes([0x90, 60, 100, 0xB0, 7, 5, 0xC0, 3])   # notes / CC / PC
                else:
                    stream += bytes([0xF0, 0x41, 0x10, 0x90])               # SysEx cut off by a status byte
            asm = SysexAssembler()
            got = []
            pos = 0
            while pos < len(stream):
                n = r.randint(1, 17)
                got += asm.feed(bytes(stream[pos:pos + n]))
                pos += n
            self.assertEqual(got, msgs)

    def test_assembler_runaway(self):
        asm = SysexAssembler()
        self.assertEqual(asm.feed(b"\xF0" + b"\x01" * 10000 + b"\xF7"), [])
        m = sysex.build_dt1(0x10, 5, [1])
        self.assertEqual(asm.feed(m), [m])


if __name__ == "__main__":
    unittest.main()
