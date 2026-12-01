# SPDX-License-Identifier: GPL-2.0-or-later
import io
import os
import unittest

from z4xfer import protocol as P
from z4xfer.simulator import SimulatedZ4


def make(**kw):
    sim = SimulatedZ4(**kw)
    d = sim.add_disk("HD0")
    sim.add_disk("ROM", writable=0)
    return sim, d, P.Z4(sim)


def blob(n):
    return bytes((i * 7 + i // 251) & 0xFF for i in range(n))


class Encoding(unittest.TestCase):
    def test_types(self):
        self.assertEqual(P.enc_word(300), bytes([300 & 0x7F, 300 >> 7]))
        self.assertEqual(P.dec_word(P.enc_word(16383)), 16383)
        self.assertEqual(P.dec_dword(P.enc_dword(2 ** 28 - 1)), 2 ** 28 - 1)
        self.assertEqual(P.enc_string("A"), b"A\x00")
        with self.assertRaises(P.Z4Error):
            P.enc_word(16384)
        with self.assertRaises(P.Z4Error):
            P.enc_string("caf\u00e9")

    def test_sysex_frame(self):
        self.assertEqual(P.build_sysex(0x20, 5), bytes.fromhex("f0475f00200 5f7".replace(" ", "")))
        w = P.usb_wrap_sysex(P.build_sysex(0x20, 5))
        self.assertEqual(w, bytes.fromhex("10 07 00 f0 47 5f 00 20 05 f7"))

    def test_error_reply(self):
        with self.assertRaises(P.Z4DeviceError) as c:
            P.parse_reply(bytes([0xF0, 0x47, 0x5F, 0, 0x45, 0x20, 5, 0x03, 0x03, 0xF7]))
        self.assertEqual(c.exception.code, 0x183)

    def test_namesize_layouts(self):
        a = b"X.wav\x00" + P.enc_dword(1234) + b"Y\x00" + P.enc_dword(5)
        self.assertEqual(P.parse_namesizes(a), [("X.wav", 1234), ("Y", 5)])
        b = b"\x08X\x00\x04" + P.enc_dword(99)
        self.assertEqual(P.parse_namesizes(b), [("X", 99)])
        self.assertEqual(P.parse_namesizes(b"A\x00B\x00"), [("A", None), ("B", None)])
        self.assertEqual(P.parse_namesizes(b""), [])

    def test_check_name(self):
        for bad in ("", "a\\b", "a/b", "x:y", "caf\u00e9"):
            with self.assertRaises(P.Z4Error):
                P.check_name(bad)


class Browsing(unittest.TestCase):
    def test_disks_and_listing(self):
        for kw in ({}, {"busy": 3}, {"ack_first": True}):
            sim, d, z = make(**kw)
            self.assertTrue(sim.inited is False)
            disks = z.list_disks()
            self.assertEqual([(x.name, x.writable) for x in disks], [("HD0", 1), ("ROM", 0)])
            d.root.files["A.wav"] = b"abc"
            d.root.folders["SUB"] = type(d.root)()
            z.select_disk(disks[0].handle)
            ents = z.list_folder("")
            self.assertEqual([(e.name, e.is_dir, e.size) for e in ents], [("SUB", True, None), ("A.wav", False, 3)])

    def test_bad_disk_and_folder(self):
        sim, d, z = make()
        with self.assertRaises(P.Z4DeviceError) as c:
            z.select_disk(99)
        self.assertEqual(c.exception.code, 0x103)
        z.select_disk(1)
        with self.assertRaises(P.Z4DeviceError):
            z.list_folder("NOPE")

    def test_mkdir_nested_delete(self):
        sim, d, z = make()
        z.select_disk(1)
        z.mkdir("", "A")
        z.mkdir("A", "B")
        z.mkdir("A/B", "C")   # forward slashes accepted, sent as backslashes
        self.assertIn("C", d.root.folders["A"].folders["B"].folders)
        with self.assertRaises(P.Z4DeviceError) as c:
            z.delete_folder("", "A")
        self.assertEqual(c.exception.code, 0x185)
        d.root.files["f"] = b"1"
        z.delete_file("", "f")
        self.assertNotIn("f", d.root.files)

    def test_readonly_disk(self):
        sim, d, z = make()
        z.select_disk(2)
        with self.assertRaises(P.Z4DeviceError) as c:
            z.mkdir("", "X")
        self.assertEqual(c.exception.code, 0x187)

    def test_busy_limit(self):
        sim, d, z = make(busy=5)
        z.busy_limit = 2
        with self.assertRaises(P.Z4Error):
            z.list_disks()


class Transfers(unittest.TestCase):
    def roundtrip(self, n, **kw):
        sim, d, z = make(**kw)
        z.select_disk(1)
        z.mkdir("", "F")
        data = blob(n)
        prog = []
        z.upload("F", "BIG.wav", io.BytesIO(data), n, lambda a, b: prog.append((a, b)))
        self.assertEqual(d.root.folders["F"].files["BIG.wav"], data)
        self.assertEqual(prog[-1], (n, n))
        out = io.BytesIO()
        got = z.download("F", "BIG.wav", out, n, lambda a, b: prog.append((a, b)))
        self.assertEqual(got, n)
        self.assertEqual(out.getvalue(), data)
        return sim

    def test_small_and_multiblock(self):
        for n in (1, 7, 4095, 4096, 16384, 16385, 65535, 65536, 65537, 300_001):
            self.roundtrip(n)

    def test_variants(self):
        self.roundtrip(150_000, busy=2)
        self.roundtrip(150_000, chunk=512)
        self.roundtrip(150_000, block=4096)
        self.roundtrip(70_000, ack_first=True)
        for pf in ("both", "byte", "five"):
            self.roundtrip(70_000, put_final=pf)

    def test_upload_final_timeout_tolerated(self):
        sim, d, z = make(put_final="none")
        z.select_disk(1)
        z.upload("", "T", io.BytesIO(b"xyz"), 3)
        self.assertEqual(d.root.files["T"], b"xyz")

    def test_multiblock_actually_multiple(self):
        sim = self.roundtrip(200_000, block=16384)
        data_writes = [w for w in sim.log if len(w) > 1000]
        self.assertGreater(len(data_writes), 5)

    def test_not_found(self):
        sim, d, z = make()
        z.select_disk(1)
        with self.assertRaises(P.Z4NotFound):
            z.download("", "nothing", io.BytesIO())

    def test_empty_file_download(self):
        sim, d, z = make()
        d.root.files["E"] = b""
        z.select_disk(1)
        out = io.BytesIO()
        self.assertEqual(z.download("", "E", out), 0)

    def test_no_overwrite_without_flag(self):
        sim, d, z = make()
        d.root.files["A"] = b"old"
        z.select_disk(1)
        with self.assertRaises(P.Z4Exists):
            z.upload("", "A", io.BytesIO(b"new"), 3)
        self.assertEqual(d.root.files["A"], b"old")
        z.upload("", "A", io.BytesIO(b"new"), 3, overwrite=True)
        self.assertEqual(d.root.files["A"], b"new")

    def test_upload_rejected_and_empty(self):
        sim, d, z = make()
        z.select_disk(2)
        with self.assertRaises(P.Z4Error):
            z.upload("", "A", io.BytesIO(b"abc"), 3)
        z.select_disk(1)
        with self.assertRaises(P.Z4Error):
            z.upload("", "A", io.BytesIO(b""), 0)

    def test_cancel(self):
        sim, d, z = make()
        z.select_disk(1)
        with self.assertRaises(P.Z4Error):
            z.upload("", "A", io.BytesIO(blob(100000)), 100000, cancel=lambda: True)

    def test_logging_transport(self):
        import logging
        recs = []
        h = logging.Handler()
        h.emit = recs.append
        P.log.addHandler(h)
        P.log.setLevel(logging.DEBUG)
        try:
            sim = SimulatedZ4()
            sim.add_disk("D")
            P.Z4(P.LoggingTransport(sim)).list_disks()
        finally:
            P.log.removeHandler(h)
        txt = "\n".join(r.getMessage() for r in recs)
        self.assertIn("OUT", txt)
        self.assertIn("f0 47 5f 00 20 05 f7", txt)
        self.assertIn("IN", txt)


if __name__ == "__main__":
    unittest.main()


class ReviewFixes(unittest.TestCase):
    """Regression tests added during the independent review."""

    def test_dot_names_rejected(self):
        for bad in (".", "..", "...", " . "):
            with self.assertRaises(P.Z4Error):
                P.check_name(bad)
        sim, d, z = make()
        z.select_disk(1)
        with self.assertRaises(P.Z4Error):
            z.delete_file("", "..")
        self.assertFalse([w for w in sim.log if w[0] == 0x10 and w[4:6] == b"\x20\x29"])

    def test_safe_local_name(self):
        for bad in ("", "..", ".", "a/b", "a\\b", "C:x", "..\\..\\x", "x ", "x.", "CON", "nul.wav",
                    "a*b", "a\x01b", "café", "a|b"):
            with self.assertRaises(P.Z4Error, msg=repr(bad)):
                P.safe_local_name(bad)
        self.assertEqual(P.safe_local_name("Kick 01.wav"), "Kick 01.wav")

    def test_delete_file_refuses_folder_and_missing(self):
        sim, d, z = make()
        d.root.folders["KEEP"] = type(d.root)()
        d.root.folders["KEEP"].files["x"] = b"1"
        z.select_disk(1)
        with self.assertRaises(P.Z4Error):
            z.delete_file("", "KEEP")           # 0x29 would remove the folder recursively
        with self.assertRaises(P.Z4NotFound):
            z.delete_file("", "nothing")
        self.assertIn("x", d.root.folders["KEEP"].files)

    def test_delete_folder_checks_empty_client_side(self):
        sim, d, z = make()
        sub = type(d.root)()
        sub.files["x"] = b"1"
        d.root.folders["F"] = sub
        d.root.files["file"] = b"1"
        z.select_disk(1)
        with self.assertRaises(P.Z4DeviceError) as c:
            z.delete_folder("", "F")
        self.assertEqual(c.exception.code, 0x185)
        self.assertFalse([w for w in sim.log if w[0] == 0x10 and w[4:6] == b"\x20\x17"])
        with self.assertRaises(P.Z4Error):
            z.delete_folder("", "file")
        del sub.files["x"]
        z.delete_folder("", "F")
        self.assertNotIn("F", d.root.folders)

    def test_upload_never_replaces_a_folder(self):
        sim, d, z = make()
        d.root.folders["A"] = type(d.root)()
        z.select_disk(1)
        with self.assertRaises(P.Z4Exists):
            z.upload("", "A", io.BytesIO(b"abc"), 3, overwrite=True)

    def test_upload_verified_against_listing(self):
        class Lossy(SimulatedZ4):
            def _finish_put(self):
                self.put = None
                self._push((3).to_bytes(4, "big") + b"\x00" * 4)
                self.q.append(b"\x00" * 5)
        sim = Lossy()
        sim.add_disk("D")
        z = P.Z4(sim)
        z.select_disk(1)
        with self.assertRaises(P.Z4Error):
            z.upload("", "A", io.BytesIO(b"abc"), 3)

    def test_long_busy_is_tolerated_by_default(self):
        sim, d, z = make(busy=200)
        self.assertEqual(len(z.list_disks()), 2)
        sim, d, z = make(busy=5)
        z.busy_timeout = -1
        with self.assertRaises(P.Z4Error):
            z.list_disks()

    def test_stale_reply_is_discarded(self):
        sim, d, z = make()
        sim.q.append(bytes([0xF0, 0x47, 0x5F, 0, 0x52, 0x20, 0x12]) + b"STALE\x00\xF7")
        names = [x.name for x in z.list_disks()]
        self.assertEqual(names, ["HD0", "ROM"])

    def _scripted(self, replies, name_ok=True):
        class T(P.Transport):
            def __init__(s):
                s.q = list(replies)
                s.w = []

            def write(s, data):
                s.w.append(bytes(data))

            def read(s, maxlen, timeout=2.0):
                if not s.q:
                    raise P.TransportTimeout("t")
                return s.q.pop(0)
        return T()

    def test_download_offset_gap_and_rewind(self):
        h = lambda off, n: off.to_bytes(4, "big") + n.to_bytes(4, "big")
        # gap: second block claims offset 8 after only 4 bytes
        z = P.Z4(self._scripted([b"\xF0\x47\x5F\x00\x44\x20\x13\xF7", h(0, 4), b"abcd", h(8, 4), b"efgh", h(12, 0)]))
        with self.assertRaisesRegex(P.Z4Error, "gap"):
            z.download("", "f", io.BytesIO())
        # rewind: device re-sends block at offset 0 -> overwritten, not appended
        z = P.Z4(self._scripted([b"\xF0\x47\x5F\x00\x44\x20\x13\xF7", h(0, 4), b"abcd", h(0, 4), b"wxyz", h(4, 0)]))
        out = io.BytesIO()
        z.download("", "f", out)
        self.assertEqual(out.getvalue(), b"wxyz")


class CliSafety(unittest.TestCase):
    def test_download_to_file_cleans_up_and_keeps_neighbours(self):
        import tempfile
        from z4xfer import cli
        z4, t = cli.connect(sim=True)
        t.disks[0].root.files["A.wav"] = b"abc"
        z4.select_disk(1)
        with tempfile.TemporaryDirectory() as d:
            keep = os.path.join(d, "A.wav.part")
            with open(keep, "wb") as f:
                f.write(b"mine")
            with self.assertRaises(P.Z4NotFound):
                cli.download_to_file(z4, "", "missing.wav", os.path.join(d, "missing.wav"))
            cli.download_to_file(z4, "", "A.wav", os.path.join(d, "A.wav"))
            self.assertEqual(sorted(os.listdir(d)), ["A.wav", "A.wav.part"])
            self.assertEqual(open(keep, "rb").read(), b"mine")

    def test_cli_get_rejects_dotdot(self):
        from z4xfer import cli
        z4, t = cli.connect(sim=True)
        a = cli.build_parser().parse_args(["get", "DEMO:/..", "--yes"])
        with self.assertRaises(P.Z4Error):
            cli.run(a, z4, io.StringIO())


class RealHardwareLogTests(unittest.TestCase):
    """Bytes captured from a real Z4 (user's debug log, 2026-11-30)."""

    REPLY = bytes.fromhex(
        "f0475f0052" "2005" "f0475f0052" "2005"
        "000203020001" "5a342055534200"
        "010201020101" "4e4f204e414d4500"
        "020201020201" "3200"
        "030201020301" "3300"
        "040201020401" "3400" "f7")

    def test_disklist_with_repeated_header(self):
        from z4xfer import protocol as p
        disks = p.parse_disklist(p.parse_reply(self.REPLY).data)
        self.assertEqual([d.name for d in disks],
                         ["Z4 USB", "NO NAME", "2", "3", "4"])
        self.assertEqual([d.scsi_id for d in disks], [0, 1, 2, 3, 4])
        self.assertTrue(all(d.handle < 0x1000 for d in disks))
        self.assertEqual(disks[0].handle, 256)
