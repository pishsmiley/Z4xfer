# SPDX-License-Identifier: GPL-2.0-or-later
# Derived from aksy (Copyright (C) 2005-2007 Walco van Loon).
"""Command line: python -m z4xfer [--debug [FILE]] ls|get|put|rm|mkdir ...  (no command = GUI)

Sampler paths look like  DiskName:/folder/sub/file.wav   or  #3:/folder  (#handle).
"""
import argparse
import logging
import os
import sys
import tempfile

from .protocol import Z4, Z4Error, LoggingTransport, check_name, safe_local_name

log = logging.getLogger("z4xfer")


def setup_debug(path):
    h = logging.FileHandler(path, mode="w", encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.DEBUG)
    log.debug("z4xfer debug log started")
    return h


def connect(sim=False, debug=False):
    """Returns (Z4 client, closeable transport)."""
    if sim:
        from .simulator import SimulatedZ4
        t = SimulatedZ4()
        d = t.add_disk("DEMO")
        d.root.files["HELLO.wav"] = bytes(range(256)) * 300
        d.root.folders["SAMPLES"] = type(d.root)()
    else:
        from .usb_transport import UsbTransport
        t = UsbTransport().open()
    if debug:
        t = LoggingTransport(t)
    return Z4(t), t


def parse_remote(s):
    """'Disk:/a/b/c' -> (disk, 'a\\b\\c'). Disk may be '#handle'."""
    if ":" not in s:
        raise Z4Error("Sampler path must look like DISK:/folder/file (got %r)" % s)
    disk, rest = s.split(":", 1)
    parts = [p for p in rest.replace("\\", "/").split("/") if p]
    return disk, "\\".join(parts)


def select(z4, disk):
    disks = z4.list_disks()
    if disk.startswith("#"):
        try:
            h = int(disk[1:])
        except ValueError:
            raise Z4Error("Bad disk handle %r" % disk)
        m = [d for d in disks if d.handle == h]
    else:
        m = [d for d in disks if d.name.lower() == disk.lower()]
    if not m:
        raise Z4Error("No disk %r. Available: %s" % (disk, ", ".join(d.name for d in disks) or "(none)"))
    if len(m) > 1:
        raise Z4Error("Disk name %r is ambiguous; use #handle" % disk)
    z4.select_disk(m[0].handle)
    return m[0]


def confirm(question, yes):
    if yes:
        return True
    if not sys.stdin.isatty():
        return False
    return input(question + " [y/N] ").strip().lower() in ("y", "yes")


def _progress(done, total):
    pct = 100 * done // max(total, 1)
    sys.stderr.write("\r%3d%%  %d / %d bytes" % (pct, done, total))
    sys.stderr.flush()


def download_to_file(z4, folder, name, dest, size_hint=None, progress=None, cancel=None):
    """Download into a unique temp file next to `dest`, then move it into place.
    The caller has already decided about overwriting `dest`. Never leaves partial files."""
    fd, tmp = tempfile.mkstemp(prefix=".z4xfer-", suffix=".part", dir=os.path.dirname(os.path.abspath(dest)))
    try:
        with os.fdopen(fd, "wb") as f:
            z4.download(folder, name, f, size_hint, progress, cancel)
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def run(args, z4, out=sys.stdout):
    cmd = args.cmd
    if cmd == "ls":
        if not args.path:
            for d in z4.list_disks():
                print("#%d  %s  %s" % (d.handle, d.name, "" if d.writable else "(read-only)"), file=out)
            return 0
        disk, path = parse_remote(args.path)
        select(z4, disk)
        for e in z4.list_folder(path):
            print("%-4s %10s  %s" % ("DIR" if e.is_dir else "", "" if e.size is None else e.size, e.name), file=out)
        return 0
    if cmd == "get":
        disk, path = parse_remote(args.remote)
        select(z4, disk)
        folder, _, name = path.rpartition("\\")
        check_name(name)
        dest = args.dest or safe_local_name(name)
        if os.path.isdir(dest):
            dest = os.path.join(dest, safe_local_name(name))
        if os.path.exists(dest) and not confirm("%s exists. Overwrite?" % dest, args.yes):
            raise Z4Error("Not overwriting existing %s (use --yes to allow)" % dest)
        e = z4.exists(folder, name)
        download_to_file(z4, folder, name, dest, e.size if e else None, _progress)
        print("\nSaved %s" % dest, file=out)
        return 0
    if cmd == "put":
        disk, folder = parse_remote(args.remote)
        select(z4, disk)
        name = args.name or os.path.basename(args.local)
        check_name(name)
        size = os.path.getsize(args.local)
        ex = z4.exists(folder, name)
        if ex and not confirm("%s already exists on the sampler. Overwrite?" % name, args.yes):
            raise Z4Error("Not overwriting existing sampler file %s (use --yes to allow)" % name)
        with open(args.local, "rb") as f:
            z4.upload(folder, name, f, size, _progress, overwrite=bool(ex))
        print("\nUploaded %s (%d bytes)" % (name, size), file=out)
        return 0
    if cmd == "rm":
        disk, path = parse_remote(args.remote)
        select(z4, disk)
        folder, _, name = path.rpartition("\\")
        if not confirm("Delete %s from the sampler?" % args.remote, args.yes):
            raise Z4Error("Not deleted (use --yes to confirm)")
        (z4.delete_folder if args.folder else z4.delete_file)(folder, name)
        print("Deleted %s" % args.remote, file=out)
        return 0
    if cmd == "mkdir":
        disk, path = parse_remote(args.remote)
        select(z4, disk)
        folder, _, name = path.rpartition("\\")
        z4.mkdir(folder, name)
        print("Created %s" % args.remote, file=out)
        return 0
    raise Z4Error("unknown command")


def build_parser():
    p = argparse.ArgumentParser(prog="z4xfer", description="Akai Z4 disk browser/transfer (UNTESTED on real hardware)")
    p.add_argument("--debug", nargs="?", const="z4xfer-debug.log", metavar="FILE",
                   help="log all USB bytes to FILE (default z4xfer-debug.log)")
    p.add_argument("--sim", action="store_true", help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("ls", help="list disks, or a folder")
    s.add_argument("path", nargs="?")
    s = sub.add_parser("get", help="copy a sampler file to the PC")
    s.add_argument("remote")
    s.add_argument("dest", nargs="?")
    s.add_argument("--yes", action="store_true", help="allow overwriting a PC file")
    s = sub.add_parser("put", help="copy a PC file to the sampler folder")
    s.add_argument("local")
    s.add_argument("remote", help="DISK:/folder")
    s.add_argument("--name", help="name on the sampler")
    s.add_argument("--yes", action="store_true", help="allow overwriting a sampler file")
    s = sub.add_parser("rm", help="delete a sampler file (or empty folder with --folder)")
    s.add_argument("remote")
    s.add_argument("--folder", action="store_true")
    s.add_argument("--yes", action="store_true")
    s = sub.add_parser("mkdir", help="create a sampler folder")
    s.add_argument("remote")
    return p


def main(argv=None, out=sys.stdout):
    args = build_parser().parse_args(argv)
    if args.debug:
        setup_debug(args.debug)
        print("Logging USB traffic to %s" % args.debug, file=sys.stderr)
    if not args.cmd:
        from .gui import main as gui_main
        return gui_main(sim=args.sim, debug=bool(args.debug))
    t = None
    try:
        z4, t = connect(args.sim, bool(args.debug))
        return run(args, z4, out)
    except (Z4Error, OSError) as e:
        print("\nError: %s" % e, file=sys.stderr)
        if args.debug:
            log.exception("failed")
        return 1
    finally:
        if t:
            t.close()
