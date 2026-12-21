"""Tests for the v10 additions: edit guard, compare, editing saved patches, system
settings, stompbox and LED blocks."""
import json, os, unittest
import _path
from test_tools import Base
from gt1000conn import spec, sysex, tools as tools_mod


def copy_temp_to_slot(gt, slot, full=False):
    for area, o, size in spec.patch_layout(full):
        gt.put(spec.user_area_base(area, slot) + o, gt.get(spec.TEMP_BASE[area] + o, size))


class TestEditGuard(Base):
    def foot(self, n):
        self.gt.put(spec.SYSTEM_PATCH_NUMBER, sysex.nibbles_encode(n, 4))

    def test_edit_refused_after_patch_changed_on_the_gt(self):
        self.ok("gt_read_current_patch")
        self.ok("gt_set_parameter", block="comp", parameter="LEVEL", value=20)
        self.foot(7)                                    # someone presses the patch switch
        self.gt.writes = []
        s = self.bad("gt_set_parameter", block="comp", parameter="LEVEL", value=30)
        self.assertIn("changed on the GT itself", s); self.assertIn("U008", s); self.assertIn("not U001", s)
        self.assertEqual(self.gt.writes, [])
        # still refused until the patch is read again
        for name, args in (("gt_set_effect", dict(block="comp", on=False)),
                           ("gt_set_parameter", dict(block="common", parameter="NAME", value="X")),
                           ("gt_set_assign", dict(assign=1, settings={"SW": "ON"})),
                           ("gt_save_patch", dict(slot="U005"))):
            self.assertIn("changed on the GT itself", self.bad(name, **args))
        self.assertEqual(self.gt.writes, [])
        self.ok("gt_read_current_patch", block="comp")
        self.ok("gt_set_parameter", block="comp", parameter="LEVEL", value=30)

    def test_select_and_status_rearm(self):
        self.ok("gt_status")
        self.foot(3)
        self.bad("gt_set_effect", block="comp", on=True)
        self.ok("gt_select_patch", patch="U002")
        self.ok("gt_set_effect", block="comp", on=True)
        self.foot(9)
        self.bad("gt_set_effect", block="comp", on=False)
        self.ok("gt_status")
        self.ok("gt_set_effect", block="comp", on=False)

    def test_first_edit_without_a_read_is_allowed(self):
        self.ok("gt_set_parameter", block="comp", parameter="LEVEL", value=11)

    def test_chain_guarded(self):
        self.ok("gt_status")
        self.foot(4)
        self.assertIn("changed on the GT itself", self.bad("gt_set_chain", order=["x"]))


class TestCompare(Base):
    def test_identical_and_differences(self):
        copy_temp_to_slot(self.gt, 2)
        copy_temp_to_slot(self.gt, 3)
        self.assertIn("No differences", self.ok("gt_compare_patches", a="U003", b="U004"))
        self.assertIn("No differences", self.ok("gt_compare_patches", a="current", b="U003"))
        area, o, _, _ = spec.BLOCKS["delay1"]
        fb = spec.find_param("PatchDelay", "FEEDBACK")
        self.gt.put(spec.user_area_base(area, 3) + o + fb.offset, [77])
        self.gt.set_name(spec.user_area_base(1, 3), "Other")
        s = self.ok("gt_compare_patches", a="U003", b="U004")
        self.assertIn("NAME:", s); self.assertIn("\"Other\"", s)
        self.assertIn("delay1: FEEDBACK", s); self.assertIn("-> 77", s)
        self.assertEqual(s.count("\n  "), 2)          # exactly two lines of differences

    def test_fx_type_settings_and_pedal_position(self):
        copy_temp_to_slot(self.gt, 2)
        copy_temp_to_slot(self.gt, 3)
        area, o, _, _ = spec.BLOCKS["fx1"]
        ftype = spec.FX_TYPES[self.gt.get(spec.TEMP_BASE[1] + o + 1, 1)[0]]
        a2, o2, t2 = spec.fx_type_location("fx1", ftype, False)
        p = [q for q in spec.tables()[t2]["params"] if not q.fixed and q.bytes == 1 and q.max >= 3][0]
        cur = self.gt.get(spec.user_area_base(a2, 3) + o2 + p.offset, 1)[0]
        self.gt.put(spec.user_area_base(a2, 3) + o2 + p.offset, [p.min if cur != p.min else p.min + 1])
        s = self.ok("gt_compare_patches", a="U003", b="U004")
        self.assertIn("fx1 %s: %s" % (ftype, spec.display_name(t2, p)), s)
        # a moved pedal is not a difference
        for ra, ro, start, n in spec.pedal_position_ranges():
            self.gt.put(spec.user_area_base(ra, 3) + ro + start, [1] * n if n == 1 else sysex.nibbles_encode(5, n))
        self.assertNotIn("PEDAL POSITION", self.ok("gt_compare_patches", a="U003", b="U004"))
        # different FX types: only the type is reported
        other = (self.gt.get(spec.TEMP_BASE[1] + o + 1, 1)[0] + 1) % 26
        self.gt.put(spec.user_area_base(1, 3) + o + 1, [other])
        s = self.ok("gt_compare_patches", a="U003", b="U004")
        self.assertIn("fx1: FX TYPE", s); self.assertNotIn("fx1 %s:" % ftype, s)

    def test_chain_and_bad_input(self):
        copy_temp_to_slot(self.gt, 2)
        copy_temp_to_slot(self.gt, 3)
        chain = [p for p in spec.tables()["PatchEfct"]["params"] if p.group]
        base = spec.user_area_base(1, 3) + spec.BLOCKS["master"][1]
        a, b = self.gt.get(base + chain[2].offset, 1)[0], self.gt.get(base + chain[3].offset, 1)[0]
        self.gt.put(base + chain[2].offset, [b]); self.gt.put(base + chain[3].offset, [a])
        self.assertIn("chain order:", self.ok("gt_compare_patches", a="U003", b="U004"))
        for bad in ("U251", "P001", "", "x" * 3000, True, 0, -1, None, ["U1"]):
            self.bad("gt_compare_patches", a=bad, b="U001")
        self.assertEqual([w for w in self.gt.writes if w[0] != spec.EDITOR_MODE], [])


class TestStoredEdit(Base):
    def setUp(self):
        Base.setUp(self)
        for s in range(0, 12):
            copy_temp_to_slot(self.gt, s)
        self.p = spec.find_param("PatchEfct", "CONTROL/ASSIGN:TEMPO HOLD")
        self.mo = spec.BLOCKS["master"][1]
        for s in range(0, 12):
            self.gt.put(spec.user_area_base(1, s) + self.mo + self.p.offset, [1])

    def hold(self, s):
        return self.gt.get(spec.user_area_base(1, s) + self.mo + self.p.offset, 1)[0]

    def test_two_steps_change_only_that_setting(self):
        before = {s: [self.gt.get(spec.user_area_base(a, s) + o, n) for a, o, n in spec.patch_layout(False)] for s in range(12)}
        s1 = self.ok("gt_set_stored_parameter", slots="U003-U010", block="master", parameter="TEMPO HOLD", value="OFF")
        self.assertIn("8 saved patches (U003-U010)", s1); self.assertIn("Now: ON in 8", s1)
        self.assertEqual([w for w in self.gt.writes], [])
        files = [f for f in os.listdir(self.storage.backups) if f.startswith("before-edit-")]
        self.assertEqual(len(files), 1)
        with open(os.path.join(self.storage.backups, files[0])) as f:
            j = json.load(f)
        self.assertEqual([e["slot"] for e in j["old"]], ["U%03d" % i for i in range(3, 11)])
        self.assertTrue(all(e["value"] == "ON" for e in j["old"]))
        code = s1.split('confirm "')[1].split('"')[0]
        s2 = self.ok("gt_set_stored_parameter", slots="U003-U010", block="master", parameter="TEMPO HOLD", value="OFF", confirm=code)
        self.assertIn("Each was read back", s2)
        for s in range(12):
            want = 0 if 2 <= s <= 9 else 1
            self.assertEqual(self.hold(s), want, s)
            after = [self.gt.get(spec.user_area_base(a, s) + o, n) for a, o, n in spec.patch_layout(False)]
            diff = [(i, k) for i, (x, y) in enumerate(zip(before[s], after)) for k in range(len(x)) if x[k] != y[k]]
            self.assertEqual(len(diff), 1 if want == 0 else 0, s)
        # a code works once
        self.assertIn("isn't valid", self.bad("gt_set_stored_parameter", slots="U003-U010", block="master",
                                               parameter="TEMPO HOLD", value="OFF", confirm=code))

    def test_lists_and_selected_note(self):
        s1 = self.ok("gt_set_stored_parameter", slots="U001, U003,U005-U006", block="comp", parameter="LEVEL", value=40)
        self.assertIn("(U001, U003, U005-U006)", s1)
        code = s1.split('confirm "')[1].split('"')[0]
        s2 = self.ok("gt_set_stored_parameter", slots="U001, U003,U005-U006", block="comp", parameter="LEVEL", value=40, confirm=code)
        self.assertIn("patch selected now is one of them", s2)      # U001 is selected

    def test_refusals(self):
        def bad(**kw):
            a = dict(slots="U003", block="master", parameter="TEMPO HOLD", value="OFF"); a.update(kw)
            return self.bad("gt_set_stored_parameter", **a)
        bad(slots="U251"); bad(slots="U010-U003"); bad(slots="garbage"); bad(slots=True); bad(slots=", ,")
        bad(slots="x" * 5000); bad(block="assign1", parameter="SW", value="ON")
        bad(parameter="CHAIN ELEMENT1", value="CHORUS"); bad(block="common", parameter="NAME", value="X")
        bad(parameter="N/A(fixed value)"); bad(parameter="TEMPO HOLD", value="MAYBE"); bad(block="nope")
        bad(block="fx4"); bad(parameter="TEMPO HOLD", value="OFF", confirm="zz")
        bad(confirm=123); bad(confirm="0" * 40)
        self.assertEqual(self.gt.writes, [])
        # a save/restore code can't be used here, and the other way round
        s = self.ok("gt_save_patch", slot="U020")
        code = s.split('confirm "')[1].split('"')[0]
        self.assertIn("isn't valid", bad(confirm=code))
        s1 = self.ok("gt_set_stored_parameter", slots="U003", block="master", parameter="TEMPO HOLD", value="OFF")
        c1 = s1.split('confirm "')[1].split('"')[0]
        self.assertIn("isn't valid", self.bad("gt_save_patch", slot="U003", confirm=c1))
        self.assertIn("different request", bad(value="ON", confirm=c1))

    def test_changed_between_steps(self):
        s1 = self.ok("gt_set_stored_parameter", slots="U003-U004", block="master", parameter="TEMPO HOLD", value="OFF")
        code = s1.split('confirm "')[1].split('"')[0]
        self.gt.put(spec.user_area_base(1, 3) + self.mo + self.p.offset, [0])
        self.assertIn("changed after the confirm code", self.bad("gt_set_stored_parameter", slots="U003-U004", block="master",
                                                                 parameter="TEMPO HOLD", value="OFF", confirm=code))
        self.assertEqual(self.hold(2), 1)

    def test_expired_code(self):
        s1 = self.ok("gt_set_stored_parameter", slots="U003", block="master", parameter="TEMPO HOLD", value="OFF")
        code = s1.split('confirm "')[1].split('"')[0]
        self.now[0] += tools_mod.TOKEN_LIFETIME + 1
        self.bad("gt_set_stored_parameter", slots="U003", block="master", parameter="TEMPO HOLD", value="OFF", confirm=code)
        self.assertEqual(self.hold(2), 1)

    def test_fx_type_and_multibyte(self):
        s1 = self.ok("gt_set_stored_parameter", slots="U002", block="fx1", parameter="FX TYPE", value="SLOW GEAR")
        code = s1.split('confirm "')[1].split('"')[0]
        self.ok("gt_set_stored_parameter", slots="U002", block="fx1", parameter="FX TYPE", value="SLOW GEAR", confirm=code)
        o = spec.BLOCKS["fx1"][1]
        self.assertEqual(spec.FX_TYPES[self.gt.get(spec.user_area_base(1, 1) + o + 1, 1)[0]], "SLOW GEAR")
        s1 = self.ok("gt_set_stored_parameter", slots="U002", block="master_delay", parameter="TIME", value="QuarterNote")
        code = s1.split('confirm "')[1].split('"')[0]
        self.ok("gt_set_stored_parameter", slots="U002", block="master_delay", parameter="TIME", value="QuarterNote", confirm=code)
        p = spec.find_param("PatchMstDelay", "TIME")
        a = spec.user_area_base(1, 1) + spec.BLOCKS["master_delay"][1] + p.offset
        self.assertEqual(sysex.nibbles_decode(self.gt.get(a, 4)), 2010)


class TestSystem(Base):
    def test_sections_read_and_set(self):
        s = self.ok("gt_read_system")
        for k in spec.SYSTEM_SECTIONS:
            self.assertIn(k, s)
        s = self.ok("gt_read_system", section="midi")
        self.assertIn("USB IN THRU = OFF", s); self.assertIn("change this on the GT itself", s)
        base, table, _ = spec.SYSTEM_SECTIONS["pitch"]
        p = spec.find_param(table, "REFERENCE PITCH")
        lo = spec.show(p, p.min)
        hi = spec.show(p, p.max)
        s = self.ok("gt_set_system", section="pitch", parameter="REFERENCE PITCH", value=hi)
        self.assertIn("-> %s" % hi, s)
        self.assertEqual(spec.decode(p, self.gt.get(base + p.offset, p.bytes)), p.max)
        self.ok("gt_set_system", section="Pitch", parameter="reference pitch", value=lo)
        self.ok("gt_read_system", section="input3")
        self.ok("gt_read_system", section="inout")

    def test_refusals(self):
        for sec, name, value in (("midi", "USB IN THRU", "MIDI OUT"), ("midi", "RX CHANNEL", "Ch.2"),
                                 ("midi", "OMNI MODE", "ON"), ("common", "Patch Number", 5),
                                 ("input1", "NAME1", "A"), ("pitch", "REFERENCE PITCH", 99999),
                                 ("nope", "x", 1), ("pitch", "nope", 1), ("x" * 99, "x", 1)):
            self.bad("gt_set_system", section=sec, parameter=name, value=value)
        self.bad("gt_read_system", section="nope")
        self.bad("gt_read_system", section=5)
        self.assertEqual(self.gt.writes, [])


class TestHardwareCheckSystem(Base):
    def test_system_sections_reported(self):
        self.assertIn("System settings: all %d sections answered" % len(spec.SYSTEM_SECTIONS), self.ok("gt_hardware_check"))
        base = spec.SYSTEM_SECTIONS["pitch"][0]
        self.gt.silent_ranges = getattr(self.gt, "silent_ranges", []) + [(base, base + 0x10)]
        s = self.ok("gt_hardware_check")
        self.assertIn("did NOT answer (pitch)", s)


class TestStompboxAndLed(Base):
    def test_read_and_set(self):
        s = self.ok("gt_read_current_patch", block="led")
        self.assertIn("NUM1 ON", s); self.assertIn("DOWN on GT-1000CORE", s); self.assertNotIn("ON OFF STATE", s)
        self.ok("gt_set_parameter", block="led", parameter="NUM1 ON", value="RED")
        p = spec.find_param("PatchLed", "NUM1 ON")
        self.assertEqual(self.gt.get(spec.TEMP_BASE[1] + spec.BLOCKS["led"][1] + p.offset, 1)[0], p.labels.index("RED"))
        self.assertIn("STOMPBOX Comp", self.ok("gt_read_current_patch", block="stompbox"))
        self.ok("gt_set_parameter", block="stompbox", parameter="STOMPBOX Comp", value="CMP-3")
        self.assertIn("doesn't have an on/off", self.bad("gt_set_effect", block="led", on=True))
        self.bad("gt_set_parameter", block="led", parameter="ON OFF STATE", value=1)


if __name__ == "__main__":
    unittest.main()
