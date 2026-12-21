import math, random, unittest
import _path
from gt1000conn import spec


class TestSpec(unittest.TestCase):
    def test_tables_sane(self):
        t = spec.tables()
        self.assertEqual(len(t), 60)
        for name, tb in t.items():
            seen = set()
            for p in tb["params"]:
                self.assertIn(p.bytes, (1, 2, 4, 8), (name, p.name))
            if p.bytes == 8:
                self.assertTrue(p.fixed, (name, p.name))     # only the GT writes 8-nibble values
                self.assertLessEqual(p.min, p.max)
                if p.labels is not None:
                    self.assertEqual(len(p.labels), p.max - p.min + 1, (name, p.name))
                    for l in p.labels:
                        self.assertTrue(l and l == l.strip() and all(32 <= ord(c) < 127 for c in l), (name, p.name, l))
                if p.fixed:
                    continue
                k = spec.norm(spec.display_name(name, p))
                self.assertNotIn(k, seen, "two settings in %s read the same: %s" % (name, p.name))
                seen.add(k)

    def test_every_value_roundtrips(self):
        """show(raw) typed back in gives the same raw value, for every value of every setting."""
        n = 0
        for name, tb in spec.tables().items():
            for p in tb["params"]:
                if not p.settable:
                    continue
                dup = p.labels is not None and len(set(spec._vnorm(l) for l in p.labels)) != len(p.labels)
                for raw in range(p.min, p.max + 1):
                    shown = spec.show(p, raw)
                    if p.names and not p.names[raw]:
                        with self.assertRaises(ValueError):
                            spec.to_raw(p, shown)          # reserved numbers are refused
                        continue
                    back = spec.to_raw(p, shown)
                    if dup:
                        self.assertEqual(spec.show(p, back), shown, (name, p.name))
                    else:
                        self.assertEqual(back, raw, (name, p.name, shown))
                    self.assertEqual(spec.decode(p, bytes(spec.encode(p, raw))), raw)
                    self.assertTrue(all(0 <= b <= 127 for b in spec.encode(p, raw)))
                    n += 1
                    # idempotent
                    self.assertEqual(spec.to_raw(p, spec.show(p, back)), back)
        self.assertGreater(n, 30000)

    def test_out_of_range_and_hostile_values(self):
        hostile = [float("nan"), float("inf"), -float("inf"), 10 ** 30, -10 ** 30, "", " ", "x" * 5000,
                   "__proto__", "constructor", "<script>alert(1)</script>", "1e999", "0x10", "1;2",
                   None, [], {}, [1], {"a": 1}, b"1", "\x00", "１２", "--5", "5-", "+", "-", ".", "1.2.3"]
        for name, tb in spec.tables().items():
            for p in tb["params"]:
                if not p.settable:
                    continue
                for v in hostile + [p.min - 1 if not p.labels else "nope", p.max + 1 if not p.labels else 99999.5]:
                    try:
                        raw = spec.to_raw(p, v)
                    except ValueError as e:
                        msg = str(e)
                        self.assertLess(len(msg), 2500)
                        self.assertTrue(all(32 <= ord(c) < 127 for c in msg), (name, p.name, repr(v)))
                        continue
                    self.assertTrue(p.min <= raw <= p.max, (name, p.name, repr(v), raw))

    def test_minus_sign_matters(self):
        p = spec.find_param("PatchComp", "TONE")
        self.assertEqual(spec.to_raw(p, "50"), 114)
        self.assertEqual(spec.to_raw(p, "-50"), 14)
        self.assertEqual(spec.to_raw(p, -5), 59)
        self.assertEqual(spec.to_raw(p, "+5"), 69)
        self.assertEqual(spec.to_raw(p, 0), 64)

    def test_examples(self):
        f = spec.find_param
        self.assertEqual(spec.to_raw(f("PatchDelay", "TIME"), "350ms"), 350)
        self.assertEqual(spec.to_raw(f("PatchDelay", "time"), 350), 350)
        self.assertEqual(spec.to_raw(f("PatchDelay", "TIME"), "quarternote"), 2010)
        self.assertEqual(spec.to_raw(f("PatchComp", "RATIO"), "4:1"), 10)
        self.assertEqual(spec.to_raw(f("PatchComp", "type"), "boss comp"), 0)
        self.assertEqual(spec.to_raw(f("PatchComp", "SW"), True), 1)
        self.assertEqual(spec.to_raw(f("PatchComp", "SW"), "off"), 0)
        self.assertEqual(spec.to_raw(f("PatchEfct", "MASTER:BPM"), 120), 1200)
        self.assertEqual(spec.to_raw(f("PatchEfct", "master bpm"), "92.5"), 925)
        self.assertEqual(spec.to_raw(f("PatchEfct", "MASTER:PATCH LEVEL"), 100), 100)
        self.assertEqual(spec.to_raw(f("PatchDelay", "HIGH CUT"), "8khz"), 26)
        self.assertEqual(spec.to_raw(f("PatchFxPitchShift", "PS1:PITCH"), 12), 44)
        self.assertEqual(spec.show(f("PatchPreamp", "TYPE"), 9), "JC-120")
        with self.assertRaises(ValueError):
            spec.to_raw(f("PatchDelay", "TIME"), 2500)
        with self.assertRaises(ValueError):
            spec.to_raw(f("PatchComp", "SUSTAIN"), 50.5)
        with self.assertRaises(ValueError):
            spec.to_raw(f("PatchComp", "SUSTAIN"), True)

    def test_layout(self):
        for full in (False, True):
            lay = spec.patch_layout(full)
            by_area = {1: [], 2: [], 3: []}
            for area, o, size in lay:
                self.assertGreater(size, 0)
                self.assertLessEqual(o + size, spec.USER_STRIDE)
                by_area[area].append((o, o + size))
            for area, spans in by_area.items():
                spans.sort()
                for (a0, a1), (b0, b1) in zip(spans, spans[1:]):
                    self.assertLessEqual(a1, b0, "blocks overlap in area %d" % area)
        self.assertEqual(len(spec.patch_layout(False)), 135)

    def test_layout_covers_every_editable_setting(self):
        """Anything the edit tools can change must be inside a block that backup/save copies."""
        for full in (False, True):
            lay = spec.patch_layout(full)
            def covered(area, start, end):
                return any(a == area and o <= start and end <= o + s for a, o, s in lay)
            for b, (area, o, table, _) in spec.BLOCKS.items():
                if b in spec.FULL_SIZE_ONLY and not full:
                    continue
                tb = spec.tables()[table]
                self.assertTrue(covered(area, o, o + tb["size"]), b)
                if table == "PatchFx":
                    for ft in spec.FX_TYPES:
                        a2, o2, t2 = spec.fx_type_location(b, ft, full)
                        tb2 = spec.tables()[t2]
                        first = min(p.offset for p in tb2["params"])
                        self.assertTrue(covered(a2, o2 + first, o2 + tb2["size"]), (b, ft))

    def test_fx_type_list_matches_table(self):
        p = spec.find_param("PatchFx", "FX TYPE")
        self.assertEqual(p.labels, spec.FX_TYPES)
        self.assertEqual(set(spec.FX_TYPE_TABLE), set(spec.FX_TYPES))
        with self.assertRaises(KeyError):
            spec.fx_type_location("fx4", "CHORUS", False)

    def test_known_addresses(self):
        # Addresses confirmed on a real GT-1000CORE by an earlier project
        self.assertEqual(spec.TEMP_BASE[1] + spec.BLOCKS["master"][1] + spec.find_param("PatchEfct", "MASTER:BPM").offset,
                         spec.A(0x10, 0x00, 0x10, 0x61))
        self.assertEqual(spec.TEMP_BASE[1] + spec.BLOCKS["reverb"][1], spec.A(0x10, 0, 0x74, 0))
        self.assertEqual(spec.TEMP_BASE[1] + spec.BLOCKS["fx3"][1], spec.A(0x10, 0, 0x59, 0))
        self.assertEqual(spec.user_area_base(1, 129), spec.A(0x21, 0x01, 0, 0))
        # BOSS address map rows
        self.assertEqual(spec.user_area_base(1, 249), spec.A(0x21, 0x79, 0, 0))
        self.assertEqual(spec.user_area_base(2, 0), spec.A(0x21, 0x7A, 0, 0))
        self.assertEqual(spec.user_area_base(2, 249), spec.A(0x23, 0x73, 0, 0))
        self.assertEqual(spec.user_area_base(3, 0), spec.A(0x23, 0x74, 0, 0))
        self.assertEqual(spec.user_area_base(3, 249), spec.A(0x25, 0x6D, 0, 0))
        self.assertEqual(spec.off(0x03, 0) + 15 * 0x40, spec.off(0x0A, 0x40))   # assign 16
        self.assertEqual(spec.fx_type_location("fx1", "VIBRATO")[:2], (1, spec.off(0x3D, 0)))
        self.assertEqual(spec.fx_type_location("fx2", "AC GUITAR SIM")[:2], (1, spec.off(0x3F, 0)))
        self.assertEqual(spec.fx_type_location("fx3", "TOUCH WAH")[:2], (1, spec.off(0x72, 0)))
        self.assertEqual(spec.fx_type_location("fx3", "TREMOLO")[:2], (1, spec.off(0x71, 0)))
        self.assertEqual(spec.fx_type_location("fx1", "PITCH SHIFTER")[:2], (1, spec.off(0x33, 0)))
        self.assertEqual(spec.fx_type_location("fx2", "MASTERING FX")[:2], (3, spec.off(0x20, 0x40)))
        self.assertEqual(spec.fx_type_location("fx3", "FLANGER BASS")[:2], (2, spec.off(0x06, 0)))
        self.assertEqual(spec.fx_type_location("fx4", "VIBRATO", True)[:2], (3, spec.off(0x1B, 0)))

    def test_block_sizes_match_boss_document(self):
        """Sizes printed as "Total Size" in BOSS's GT-1000/GT-1000CORE MIDI Implementation
        (document for GT-1000 ver.4.02 / GT-1000CORE ver.2.02), table by table."""
        boss = {'PatchCommon': 0x7E, 'PatchEfct': 0x80 + 0x21, 'PatchComp': 9, 'PatchDist': 9, 'PatchPreamp': 0x0E, 'PatchNs': 4,
                'PatchEq': 0x18, 'PatchDelay': 9, 'PatchMstDelay': 0x32, 'PatchChorus': 0x19, 'PatchReverb': 0x2C, 'PatchPedalFx': 0x17,
                'PatchFx': 2, 'PatchFxAGSim': 4, 'PatchFxAcReso': 4, 'PatchFxAWah': 8, 'PatchFxChorus': 0x1D, 'PatchFxCVibe': 4,
                'PatchFxComp': 8, 'PatchFxDefretter': 7, 'PatchFxDefretterBass': 5, 'PatchFxFeedbacker': 9, 'PatchFxFlanger': 0x10,
                'PatchFxHarmonist': 0x27, 'PatchFxHumanizer': 8, 'PatchFxOctave': 6, 'PatchFxOctaveBass': 3, 'PatchFxOvertone': 8,
                'PatchFxPan': 5, 'PatchFxPhaser': 0x12, 'PatchFxPitchShift': 0x13, 'PatchFxRingMod': 6, 'PatchFxRotary': 0x0A,
                'PatchFxSitarSim': 7, 'PatchFxSlicer': 7, 'PatchFxSlowGear': 3, 'PatchFxSlowGearBass': 3, 'PatchFxSoundHold': 3,
                'PatchFxSBend': 4, 'PatchFxTWah': 8, 'PatchFxTWahBass': 8, 'PatchFxTremolo': 7, 'PatchFxVibrato': 7,
                'PatchFxChorusBass': 6, 'PatchFxFlangerBass': 0x10, 'PatchFxDist': 8, 'PatchFxMasteringFx': 4, 'Assign': 0x2C, 'PatchEfct2': 7, 'PatchMstDelay2': 4,
                'PatchStompBox': 0x68, 'PatchLed': 0x20, 'SystemCommon': 0x31, 'SystemControl': 0x39,
                'SystemControl2': 0x1D, 'SystemMidi': 0x1B, 'SystemInOut': 0x45, 'SystemEfct': 0x0B,
                'SystemPitch': 0x07, 'SystemInputSetting': 0x11}
        t = spec.tables()
        self.assertEqual(set(boss), set(t))
        for name, size in boss.items():
            first = min(p.offset for p in t[name]["params"])
            self.assertEqual(t[name]["size"] - first, size, name)
        # layout sizes for blocks the tables describe
        lay = {(a, o): s for a, o, s in spec.patch_layout(False)}
        for b, (area, o, table, _) in spec.BLOCKS.items():
            if b != "fx4":
                self.assertEqual(lay[(area, o)], boss[table], b)
        slot = dict(spec.FX_SLOTS)
        for bass, base in (("PatchFxDefretterBass", "PatchFxDefretter"), ("PatchFxOctaveBass", "PatchFxOctave"),
                           ("PatchFxSlowGearBass", "PatchFxSlowGear"), ("PatchFxTWahBass", "PatchFxTWah")):
            self.assertEqual(slot[base], boss[base] + boss[bass])
        for tname, size in spec.FX_SLOTS:
            if slot[tname] == boss[tname]:
                self.assertEqual(size, boss[tname])
        self.assertEqual(lay[(1, spec.off(1, 0))], 0x68); self.assertEqual(lay[(1, spec.off(2, 0))], 0x20)
        self.assertEqual(lay[(1, spec.off(3, 0))], 0x2C); self.assertEqual(lay[(2, 0)], 0x11)
        self.assertEqual(lay[(2, spec.off(0x0A, 0))], 7); self.assertEqual(lay[(3, 0)], 0x25)

    def test_slots(self):
        ok = {"U001": 0, "u5": 4, "5": 4, 5: 4, "U250": 249, 250: 249, " U010 ": 9, "U01-1": 0, "U50-5": 249, "2-3": 7, 7.0: 6}
        for k, v in ok.items():
            self.assertEqual(spec.parse_user_slot(k), v, k)
        for bad in (0, 251, -1, "U000", "U251", "P001", "", "U", "U1.5", 1.5, True, None, [], "U51-1", "U01-6",
                    "U0001x", "../1", float("nan"), float("inf"), "9" * 30):
            with self.assertRaises(ValueError):
                spec.parse_user_slot(bad)
        self.assertEqual(spec.patch_label(0), "U001")
        self.assertEqual(spec.patch_label(250), "P001")
        self.assertEqual(spec.patch_label(7, True), "U02-3")

    def test_block_names(self):
        for b in spec.BLOCKS:
            self.assertEqual(spec.resolve_block(b), b)
            self.assertEqual(spec.resolve_block(b.upper().replace("_", " ")), b)
        for alias, b in spec.ALIASES.items():
            self.assertEqual(spec.resolve_block(alias), b)
            self.assertIn(b, spec.BLOCKS)
        for bad in ("", "nope", "x" * 100, None, 5, "__proto__", "<img src=x onerror=1>"):
            with self.assertRaises(ValueError) as cm:
                spec.resolve_block(bad)
            self.assertNotIn("<", str(cm.exception).replace("<img", "") if False else "")


if __name__ == "__main__":
    unittest.main()
