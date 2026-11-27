import tempfile
import unittest
from pathlib import Path

from avnera_rescue import devices
from avnera_rescue.diagnose import (HEALTHY, INCOMPLETE, NOT_REPAIRABLE, REPAIRABLE, WRONG_IMAGE, diagnose,
                                    format_report)
from avnera_rescue.errors import DeviceHung, SafetyError
from avnera_rescue.ffimage import FFFormatError, parse_ff
from avnera_rescue.protocol import AvneraLink, Timing
from avnera_rescue.simulator import SimDongle, SimTransport, build_flash
from avnera_rescue.spi import OPCODES_BOOT, SpiFlash

from tests.synth import HEADER, layout, make_ff, write_ff


def no_sleep(_):
    pass


class Tmp(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.ff = make_ff(self.tmp / "fw.ff")
        self.img = parse_ff(self.ff)

    def tearDown(self):
        self._td.cleanup()


class FFImageTest(Tmp):
    def test_parse(self):
        img = self.img
        self.assertEqual(img.header, HEADER)
        self.assertEqual(img.version_string.strip(), "V9.99,host,2030-01-01:00:00:00,test")
        self.assertEqual(img.usb_ids(), [(0x1038, 0x12AD)])
        self.assertEqual(img.firmware_end, 0x4000)
        self.assertEqual(img.device_specific_ranges(), [(0x4000, 0x5000), (0x5000, 0x5006)])
        self.assertTrue(all(s.header_ok for s in img.sections[1:]))
        self.assertIs(devices.by_usb_ids(img.usb_ids()).key, "arctis_7_2018_tx")

    def test_bad_checksum_detected(self):
        secs = layout()
        name, addr, data = secs[1]
        secs[1] = (name, addr, data[:3] + bytes([data[3] ^ 1]) + data[4:])
        img = parse_ff(write_ff(self.tmp / "bad.ff", secs))
        self.assertFalse(img.section("appRun").header_ok)

    def test_garbage_rejected(self):
        p = self.tmp / "x.ff"
        p.write_text("hello\n")
        with self.assertRaises(FFFormatError):
            parse_ff(p)


class DiagnoseTest(Tmp):
    def test_known_damage_repairable(self):
        d = diagnose(build_flash(self.img, damage="known"), self.img)
        self.assertEqual(d.header, "zeroed")
        self.assertEqual(d.verdict, REPAIRABLE)
        self.assertEqual([s.addr for s in d.damaged], [0])
        self.assertTrue(d.damaged[0].cleared_only)
        self.assertIn("REPAIRABLE", format_report(d))

    def test_healthy(self):
        self.assertEqual(diagnose(build_flash(self.img, damage="none"), self.img).verdict, HEALTHY)

    def test_foreign_build(self):
        d = diagnose(build_flash(self.img, damage="foreign"), self.img)
        self.assertEqual(d.version, "mismatch")
        self.assertEqual(d.verdict, WRONG_IMAGE)

    def test_other_image_is_wrong(self):
        other = parse_ff(make_ff(self.tmp / "o.ff", version="V1.00,host,other", seed=99))
        self.assertEqual(diagnose(build_flash(self.img), other).verdict, WRONG_IMAGE)

    def test_incomplete(self):
        self.assertEqual(diagnose(build_flash(self.img)[:0x3000], self.img).verdict, INCOMPLETE)

    def test_erased_sector(self):
        d = diagnose(build_flash(self.img, damage="erased-sector", seed=3), self.img)
        self.assertEqual(d.verdict, REPAIRABLE)
        self.assertTrue(any(s.erased and s.reachable for s in d.damaged))

    def test_mixed_sector_needing_erase_is_refused(self):
        # device data in the same sector as firmware (no separate sector)
        secs = layout(fw_end=0x4000, mac_at=0x3800, user_at=None)
        name, addr, data = secs[-2]          # MasterConfig: shorten so it ends before 0x3800
        secs[-2] = (name, addr, data[:0x3800 - addr])
        mac = secs[-1]
        secs[-1] = (mac[0], mac[1], mac[2][:0x100])
        img = parse_ff(write_ff(self.tmp / "mixed.ff", secs))
        flash = bytearray(build_flash(img, damage="none"))
        a = next(a for a in range(0x3100, 0x3800) if img.data[a] != 0)
        flash[a] = 0                      # cleared bits: only an erase could bring them back
        d = diagnose(bytes(flash), img)
        self.assertEqual(d.verdict, NOT_REPAIRABLE)
        # the same sector with *set* bits is fine: programming alone reaches the target
        flash = bytearray(build_flash(img, damage="none"))
        a = next(a for a in range(0x3100, 0x3800) if img.data[a] != 0xFF)
        flash[a] = 0xFF
        self.assertEqual(diagnose(bytes(flash), img).verdict, REPAIRABLE)


class SpiSimTest(Tmp):
    def setUp(self):
        super().setUp()
        self.sim = SimDongle(build_flash(self.img))
        self.link = AvneraLink(SimTransport(self.sim), Timing().scaled(0), no_sleep)
        self.spi = SpiFlash(self.link)

    def test_read(self):
        self.assertEqual(self.spi.read(0x28, 64), bytes(self.sim.flash[0x28:0x68]))
        self.assertEqual(self.spi.read(0, 8), bytes(8))

    def test_program_is_and(self):
        a = 0x6000
        self.spi.program_block(a, bytes.fromhex("f0 0f ff 00 12 34 56 78"))
        self.spi.program_block(a, bytes.fromhex("0f ff ff ff ff ff ff ff"))
        self.assertEqual(self.spi.read(a, 8), bytes.fromhex("00 0f ff 00 12 34 56 78"))

    def test_erase_and_opcode_restored(self):
        self.spi.erase_sector(0)
        self.assertEqual(self.spi.read(0, 16), b"\xff" * 16)
        self.assertEqual(self.spi.opcodes(), OPCODES_BOOT)
        self.assertEqual(bytes(self.sim.flash[0x4000:0x4010]), bytes(build_flash(self.img)[0x4000:0x4010]))

    def test_limits(self):
        with self.assertRaises(ValueError):
            self.spi.read_block(0, 16)
        with self.assertRaises(SafetyError):
            self.link.write(0xF0E2, b"\x0a")      # pin mux is never written
        with self.assertRaises(SafetyError):
            self.spi.program_block(3, bytes(8))
        with self.assertRaises(SafetyError):
            self.spi.erase_sector(0x123)

    def test_unknown_opcode_table_refused(self):
        self.sim.mem[0xC422:0xC428] = bytes.fromhex("06 05 0b 02 d8 01")
        with self.assertRaises(SafetyError):
            self.spi.erase_sector(0)

    def test_hang_is_detected(self):
        self.sim.hung = True
        with self.assertRaises(DeviceHung):
            self.spi.read_block(0)

    def test_firmware_mode_never_writes(self):
        spi = SpiFlash(self.link, firmware_mode=True)
        with self.assertRaises(SafetyError):
            spi.program_block(0x6000, bytes(8))
        with self.assertRaises(SafetyError):
            spi.erase_sector(0x6000)

    def test_c425_survives_soft_reset(self):
        self.sim.mem[0xC425] = 0x20
        self.sim.soft_reset()
        self.assertEqual(self.sim.mem[0xC425], 0x20)
        self.sim.replug()
        self.assertEqual(self.sim.mem[0xC425], 0x02)


if __name__ == "__main__":
    unittest.main()
