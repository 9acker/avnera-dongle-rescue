"""End-to-end tests of the guided rescue and the manual repair against the simulator."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest import mock

from avnera_rescue import cli
from avnera_rescue.backup import Backup, make_backup
from avnera_rescue.diagnose import diagnose
from avnera_rescue.errors import SafetyError, UserAbort
from avnera_rescue.ffimage import parse_ff
from avnera_rescue.protocol import Timing
from avnera_rescue.repair import Repairer, build_plan
from avnera_rescue.session import Session
from avnera_rescue.simulator import SimConnector, SimDongle, build_flash
from avnera_rescue.transport import BOOTLOADER, FIRMWARE
from avnera_rescue.ui import ScriptedUI
from avnera_rescue.wizard import Wizard

from tests.synth import make_ff


class Stop(Exception):
    pass


class RescueTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        for d in ("272110253", "272110259"):
            (self.tmp / "gg" / d).mkdir(parents=True)
        self.ff = make_ff(self.tmp / "gg" / "272110253" / "fw.ff")
        make_ff(self.tmp / "gg" / "272110259" / "other.ff", version="V1.06,host,other", pid=0x12B3, seed=5)
        self.img = parse_ff(self.ff)

    def tearDown(self):
        self._td.cleanup()

    def sim(self, damage="known", **kw):
        return SimDongle(build_flash(self.img, damage=damage), **kw)

    def wizard(self, sim, ui, workdir="work"):
        s = Session(SimConnector(sim), ui, Timing().scaled(0), lambda _: None)
        return Wizard(s, ui, [str(self.tmp / "gg")], self.tmp / workdir, include_default_paths=False)

    def expected(self, before: bytes) -> bytes:
        """Image content where defined (outside device data), everything else as before."""
        out = bytearray(before)
        for a, v in self.img.data.items():
            if not any(x <= a < y for x, y in self.img.device_specific_ranges()):
                out[a] = v
        return bytes(out)

    def assert_repaired(self, sim, before):
        self.assertEqual(bytes(sim.flash), self.expected(before))
        self.assertEqual(sim.mode, FIRMWARE)
        self.assertEqual(bytes(sim.flash[0x4000:0x5006]), before[0x4000:0x5006])  # pairing kept

    def test_guided_rescue(self):
        sim, ui = self.sim(), ScriptedUI()
        before = bytes(sim.flash)
        self.assertTrue(self.wizard(sim, ui).run())
        self.assert_repaired(sim, before)
        self.assertEqual(len(ui.criticals), 1)
        self.assertEqual(sim.stats["erase"], 1)

    def test_hang_after_erase(self):
        sim, ui = self.sim(hang_on_erase=True), ScriptedUI()
        before = bytes(sim.flash)
        self.assertTrue(self.wizard(sim, ui).run())
        self.assert_repaired(sim, before)
        self.assertEqual(sim.stats["erase"], 1, "an erase that hung must not be repeated silently")
        self.assertGreaterEqual(ui.replugs, 2)

    def test_random_hangs(self):
        sim, ui = self.sim(damage="random-sector", hang_rate=0.0005, seed=4), ScriptedUI()
        before = bytes(sim.flash)
        self.assertTrue(self.wizard(sim, ui).run())
        self.assert_repaired(sim, before)
        self.assertGreater(sim.stats["hangs"], 3)

    def test_erased_sector_programmed_without_erase(self):
        sim, ui = self.sim(damage="erased-sector", seed=2), ScriptedUI()
        before = bytes(sim.flash)
        self.assertTrue(self.wizard(sim, ui).run())
        self.assert_repaired(sim, before)

    def test_abort_at_critical_writes_nothing(self):
        sim, ui = self.sim(), ScriptedUI(critical_ok=False)
        before = bytes(sim.flash)
        with self.assertRaises(UserAbort):
            self.wizard(sim, ui).run()
        self.assertEqual(bytes(sim.flash), before)
        self.assertEqual(sim.stats["erase"] + sim.stats["program"], 0)

    def test_wrong_build_refused(self):
        sim, ui = self.sim(damage="foreign"), ScriptedUI()
        before = bytes(sim.flash)
        with self.assertRaises(Exception):
            self.wizard(sim, ui).run()
        self.assertEqual(bytes(sim.flash), before)
        self.assertEqual(ui.criticals, [])

    def test_healthy_flash_untouched(self):
        sim = self.sim(damage="none")
        sim.flash[0:8] = bytes(8)    # header only -> bootloader, but rest fine...
        sim.power_on()
        ui = ScriptedUI()
        self.assertTrue(self.wizard(sim, ui).run())  # header damage alone is repaired
        sim2 = self.sim(damage="none")
        sim2.mode = BOOTLOADER       # force bootloader although flash is fine
        ui2 = ScriptedUI()
        with self.assertRaises(UserAbort):
            self.wizard(sim2, ui2, "w2").run()
        self.assertEqual(sim2.stats["erase"] + sim2.stats["program"], 0)

    def test_resume_after_interruption(self):
        sim = self.sim()
        before = bytes(sim.flash)
        ui = ScriptedUI()
        calls = {"n": 0}

        def progress(label, done, total):
            if label.startswith("sector"):
                calls["n"] += 1
                if calls["n"] == 200:
                    raise Stop()
        ui.progress = progress
        with self.assertRaises(Stop):
            self.wizard(sim, ui).run()
        state = json.loads(next((self.tmp / "work").glob("backup-*/repair-state.json")).read_text())
        self.assertEqual(state["sectors"][0]["status"], "erased")
        sim.replug()                                  # user unplugs, starts the tool again
        self.assertEqual(sim.mode, BOOTLOADER, "header must be written last: no half-booting firmware")
        ui2 = ScriptedUI()
        self.assertTrue(self.wizard(sim, ui2).run())
        self.assert_repaired(sim, before)
        self.assertEqual(sim.stats["erase"], 1, "resume must not erase again")
        self.assertTrue(any("Resuming repair" in m for m in ui2.log))

    def test_incomplete_erase_offers_reerase(self):
        sim = self.sim()
        before = bytes(sim.flash)
        real_trigger = sim._trigger
        state = {"first": True}

        def flaky(op):
            if op == 0x03 and sim.mem[0xC425] == 0x20 and state["first"]:
                state["first"] = False
                sim.flash[0x0800:0x1000] = b"\xff" * 0x800   # only half of the sector erased
                sim.hung = True
                return
            real_trigger(op)
        sim._trigger = flaky
        ui = ScriptedUI()
        self.assertTrue(self.wizard(sim, ui).run())
        self.assert_repaired(sim, before)
        self.assertEqual(len(ui.criticals), 2, "second erase needs its own confirmation")
        self.assertIn("not completely erased", ui.criticals[1])

    def test_other_dongle_refused(self):
        sim = self.sim()
        ui = ScriptedUI()
        s = Session(SimConnector(sim), ui, Timing().scaled(0), lambda _: None)
        s.open(BOOTLOADER)
        b = make_backup(s, self.tmp / "b", 0x6000, ui)
        d = diagnose(b.data, self.img)
        plan = build_plan(d, b)
        other = self.sim()
        other.flash[0x4004:0x4010] = bytes(range(12))   # different pairing data
        s2 = Session(SimConnector(other), ui, Timing().scaled(0), lambda _: None)
        s2.open(BOOTLOADER)
        with self.assertRaises(SafetyError):
            Repairer(s2, ui, plan, b, self.tmp / "b" / "state.json").run()
        self.assertEqual(other.stats["erase"] + other.stats["program"], 0)

    def test_backup_settles_flaky_reads(self):
        sim = self.sim()
        ui = ScriptedUI()
        s = Session(SimConnector(sim), ui, Timing().scaled(0), lambda _: None)
        s.open(BOOTLOADER)
        (self.tmp / "b").mkdir()
        good = bytes(sim.flash[:0x2000])
        bad = bytearray(good)
        bad[0x100] ^= 0xFF
        (self.tmp / "b" / "pass1.bin").write_bytes(bytes(bad))   # pass 1 "read" a wrong byte
        b = make_backup(s, self.tmp / "b", 0x2000, ui)
        self.assertEqual(b.data, good)
        self.assertEqual(b.meta["settled_blocks"], 1)
        self.assertEqual(Backup.load(self.tmp / "b").data, good)


class CliTest(unittest.TestCase):
    def test_cli_rescue_with_simulator(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            ff = make_ff(td / "fw.ff")
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out):
                self.assertEqual(cli.main(["sim-create", "--image", str(ff), "-o", str(td / "f.bin")]), 0)
                self.assertEqual(cli.main(["--simulate", str(td / "f.bin"), "detect"]), 0)
                with mock.patch("builtins.input", side_effect=["REPAIR"]):
                    rc = cli.main(["--simulate", str(td / "f.bin"), "rescue", "--image", str(ff),
                                   "--workdir", str(td / "w"), "-y"])
            self.assertEqual(rc, 0, out.getvalue()[-2000:])
            text = out.getvalue()
            self.assertIn("zeroed", text)
            self.assertIn("SUCCESS", text)
            flash = (td / "f.bin").read_bytes()
            self.assertEqual(flash[:8], parse_ff(ff).header)

    def test_cli_manual_path(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            ff = make_ff(td / "fw.ff")
            sim = str(td / "f.bin")
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out):
                cli.main(["sim-create", "--image", str(ff), "-o", sim])
                self.assertEqual(cli.main(["--simulate", sim, "info"]), 0)
                self.assertEqual(cli.main(["--simulate", sim, "read", "0", "16"]), 0)
                self.assertEqual(cli.main(["--simulate", sim, "identify", "--image", str(ff)]), 0)
                self.assertEqual(cli.main(["--simulate", sim, "backup", "-o", str(td / "b"),
                                           "--image", str(ff)]), 0)
                self.assertEqual(cli.main(["diagnose", "--backup", str(td / "b"), "--image", str(ff)]), 0)
                self.assertEqual(cli.main(["plan", "--backup", str(td / "b"), "--image", str(ff)]), 0)
                with mock.patch("builtins.input", side_effect=["nope"]):
                    self.assertEqual(cli.main(["--simulate", sim, "repair", "--backup", str(td / "b"),
                                               "--image", str(ff), "-y"]), 4)
                with mock.patch("builtins.input", side_effect=["REPAIR"]):
                    self.assertEqual(cli.main(["--simulate", sim, "repair", "--backup", str(td / "b"),
                                               "--image", str(ff), "-y"]), 0)
                self.assertEqual(cli.main(["--simulate", sim, "--experimental", "verify", "--image", str(ff)]), 0)
            self.assertIn("OK: flash", out.getvalue())

    def test_build_fixed(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            ff = make_ff(td / "fw.ff")
            img = parse_ff(ff)
            dump = build_flash(img, damage="known")
            (td / "d.bin").write_bytes(dump)
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out):
                self.assertEqual(cli.main(["build-fixed", "--dump", str(td / "d.bin"), "--image", str(ff),
                                           "-o", str(td / "fixed.bin")]), 0)
            fixed = (td / "fixed.bin").read_bytes()
            self.assertEqual(diagnose(fixed, img).verdict, "healthy")
            self.assertEqual(fixed[0x1000:], dump[0x1000:])


if __name__ == "__main__":
    unittest.main()
