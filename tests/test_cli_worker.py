# SPDX-License-Identifier: GPL-2.0-or-later
import io
import os
import py_compile
import tempfile
import time
import unittest

from z4xfer import cli
from z4xfer.worker import Worker

PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "z4xfer")


class Cli(unittest.TestCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        rc = cli.main(["--sim"] + list(argv), out)
        return rc, out.getvalue()

    def test_parse_remote(self):
        self.assertEqual(cli.parse_remote("D:/a/b/c.wav"), ("D", "a\\b\\c.wav"))
        self.assertEqual(cli.parse_remote("#2:"), ("#2", ""))

    def test_ls_and_get(self):
        rc, out = self.run_cli("ls")
        self.assertEqual(rc, 0)
        self.assertIn("DEMO", out)
        rc, out = self.run_cli("ls", "demo:/")
        self.assertIn("HELLO.wav", out)
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "h.wav")
            rc, _ = self.run_cli("get", "DEMO:/HELLO.wav", dest)
            self.assertEqual(rc, 0)
            self.assertEqual(open(dest, "rb").read(), bytes(range(256)) * 300)
            open(dest, "wb").write(b"keep")
            rc, _ = self.run_cli("get", "DEMO:/HELLO.wav", dest)   # no tty, no --yes
            self.assertEqual(rc, 1)
            self.assertEqual(open(dest, "rb").read(), b"keep")
            rc, _ = self.run_cli("get", "DEMO:/HELLO.wav", dest, "--yes")
            self.assertEqual(rc, 0)

    def test_put_mkdir_rm_in_one_session(self):
        # each cli call builds a fresh simulator, so drive run() directly
        z4, t = cli.connect(sim=True)
        p = cli.build_parser()
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "x.wav")
            open(src, "wb").write(os.urandom(100_000))
            o = io.StringIO()
            self.assertEqual(cli.run(p.parse_args(["mkdir", "DEMO:/NEW"]), z4, o), 0)
            self.assertEqual(cli.run(p.parse_args(["put", src, "DEMO:/NEW"]), z4, o), 0)
            self.assertEqual(t.disks[0].root.folders["NEW"].files["x.wav"], open(src, "rb").read())
            with self.assertRaises(cli.Z4Error):      # exists, not confirmed
                cli.run(p.parse_args(["put", src, "DEMO:/NEW"]), z4, o)
            self.assertEqual(cli.run(p.parse_args(["put", src, "DEMO:/NEW", "--yes"]), z4, o), 0)
            with self.assertRaises(cli.Z4Error):
                cli.run(p.parse_args(["rm", "DEMO:/NEW/x.wav"]), z4, o)
            self.assertEqual(cli.run(p.parse_args(["rm", "DEMO:/NEW/x.wav", "--yes"]), z4, o), 0)
            self.assertEqual(t.disks[0].root.folders["NEW"].files, {})

    def test_error_message(self):
        rc, _ = self.run_cli("ls", "NOSUCH:/")
        self.assertEqual(rc, 1)


class WorkerTest(unittest.TestCase):
    def test_runs_serially_and_reports(self):
        w = Worker()
        got = []
        w.submit(lambda: 1, lambda r, e: got.append((r, e)))
        w.submit(lambda: 1 / 0, lambda r, e: got.append((r, type(e))))
        for _ in range(100):
            w.poll()
            if len(got) == 2:
                break
            time.sleep(0.01)
        w.stop()
        self.assertEqual(got, [(1, None), (None, ZeroDivisionError)])


class Compile(unittest.TestCase):
    def test_all_modules_compile(self):
        with tempfile.TemporaryDirectory() as tmp:
            for n in os.listdir(PKG):
                if n.endswith(".py"):
                    py_compile.compile(os.path.join(PKG, n), cfile=os.path.join(tmp, n + "c"), doraise=True)


if __name__ == "__main__":
    unittest.main()
