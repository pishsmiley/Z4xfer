# SPDX-License-Identifier: GPL-2.0-or-later
# Derived from the protocol knowledge in aksy, Copyright (C) 2005-2007 Walco van Loon.
"""Transport-agnostic Akai Z4 disk protocol (see PROTOCOL.md).

Everything marked INFERRED in the spec is handled tolerantly here: raw replies
are logged (logger "z4xfer", level DEBUG) and parsers try several layouts.
"""
import logging
import time

log = logging.getLogger("z4xfer")

AKAI_BUSY = b"AkaI"
CMD_SYSEX, CMD_PUT, CMD_GET = 0x10, 0x40, 0x41
SYSEX_READ_SIZE = 8192
Z4_ID = 0x5F
SEC_DISK = 0x20

ERROR_NAMES = {
    0x00: "unsupported", 0x01: "checksum error", 0x02: "unknown error", 0x03: "bad message",
    0x04: "parameter out of range", 0x05: "operation pending", 0x80: "system error",
    0x81: "no effect", 0x82: "fatal error", 0x83: "CPU memory full", 0x84: "wave memory full",
    0x100: "unknown item", 0x101: "item not found", 0x102: "item in use", 0x103: "bad handle",
    0x104: "bad name", 0x105: "max items reached", 0x120: "keygroup not found",
    0x180: "unknown disk error", 0x181: "no disks", 0x182: "disk invalid", 0x183: "load error",
    0x184: "create error", 0x185: "directory not empty", 0x186: "delete error",
    0x187: "disk is write-protected", 0x188: "disk not writable", 0x189: "disk full",
    0x18A: "disk operation aborted", 0x200: "file error", 0x201: "format unsupported",
    0x202: "bad wave file", 0x203: "file not found", 0x204: "file already exists",
}


class Z4Error(Exception):
    """Any protocol/device problem; message is meant for end users."""


class TransportTimeout(Z4Error):
    pass


class Z4DeviceError(Z4Error):
    def __init__(self, code, raw=b""):
        self.code = code
        self.raw = raw
        super().__init__("Sampler reported error 0x%03X (%s)" % (code, ERROR_NAMES.get(code, "unknown")))


class Z4NotFound(Z4Error):
    pass


class Z4Exists(Z4Error):
    pass


class Transport:
    """Interface: write(bytes) sends one bulk OUT; read returns one bulk IN
    packet (<= maxlen bytes) and raises TransportTimeout on timeout."""

    def write(self, data):
        raise NotImplementedError

    def read(self, maxlen, timeout=2.0):
        raise NotImplementedError

    def close(self):
        pass


class LoggingTransport(Transport):
    """Wraps a transport and logs every byte (hex) to a logger/file."""

    def __init__(self, inner, logger=None):
        self.inner = inner
        self.logger = logger or log

    def write(self, data):
        self.logger.debug("OUT %5d: %s", len(data), _hex(data))
        self.inner.write(data)

    def read(self, maxlen, timeout=2.0):
        try:
            d = self.inner.read(maxlen, timeout)
        except TransportTimeout:
            self.logger.debug("IN  timeout (maxlen=%d, %.1fs)", maxlen, timeout)
            raise
        self.logger.debug("IN  %5d: %s", len(d), _hex(d))
        return d

    def close(self):
        self.inner.close()


def _hex(data, limit=96):
    s = bytes(data[:limit]).hex(" ")
    if len(data) > limit:
        s += " ...(+%d bytes)" % (len(data) - limit)
    return s


# ---------------------------------------------------------------- encoding
def enc_word(v):
    if not 0 <= v <= 0x3FFF:
        raise Z4Error("value out of WORD range: %r" % v)
    return bytes((v & 0x7F, v >> 7))


def dec_word(b):
    return b[0] | (b[1] << 7)


def enc_dword(v):
    return bytes(((v >> (7 * i)) & 0x7F) for i in range(4))


def dec_dword(b):
    return sum((b[i] & 0x7F) << (7 * i) for i in range(4))


def enc_string(s):
    try:
        raw = s.encode("ascii") if isinstance(s, str) else bytes(s)
    except UnicodeEncodeError:
        raise Z4Error("name %r contains characters the sampler cannot take (ASCII only)" % s)
    if any(c == 0 or c > 0x7F for c in raw):
        raise Z4Error("name %r contains characters the sampler cannot take (ASCII only)" % s)
    return raw + b"\x00"


def check_name(name):
    if (not name or any(ord(c) < 0x20 or ord(c) > 0x7E for c in name) or "\\" in name or "/" in name
            or ":" in name or not name.strip(". ")):
        raise Z4Error("Invalid sampler file name %r (use plain ASCII, no \\ / :, not '.' or '..')" % name)


_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} | {"LPT%d" % i for i in range(1, 10)}


def safe_local_name(name):
    """Validate a sampler-supplied name before it is used as a PC file name.
    Raises Z4Error (never sanitises silently) for anything that could escape the
    target folder or is illegal on Windows."""
    if (not name or name != name.strip() or name.endswith(".") or not name.strip(". ")
            or any(ord(c) < 0x20 or ord(c) > 0x7E or c in '\\/:*?"<>|' for c in name)
            or name.split(".")[0].upper() in _WIN_RESERVED):
        raise Z4Error("Refusing sampler file name %r: not safe as a PC file name" % (name,))
    return name


def build_sysex(section, item, args=b"", device=Z4_ID):
    payload = bytes([0xF0, 0x47, device, 0x00, section, item]) + bytes(args) + b"\xF7"
    if any(c > 0x7F for c in payload[1:-1]):
        raise Z4Error("SysEx body is not 7-bit clean")
    return payload


def usb_wrap_sysex(payload):
    n = len(payload)
    return bytes([CMD_SYSEX, n & 0xFF, n >> 8]) + payload


class Reply:
    def __init__(self, kind, data, raw):
        self.kind, self.data, self.raw = kind, data, raw   # kind: 'R','D' (ok/done)


def parse_reply(buf):
    """Parse a complete SysEx reply. Returns Reply or raises Z4DeviceError/Z4Error."""
    if len(buf) < 7 or buf[0] != 0xF0 or buf[-1] != 0xF7:
        raise Z4Error("Malformed SysEx reply: %s" % _hex(buf))
    rid = buf[4]
    if rid == 0x45:     # 'E'
        if len(buf) >= 10:
            raise Z4DeviceError(buf[8] << 7 | buf[7], bytes(buf))
        raise Z4Error("Sampler error reply too short: %s" % _hex(buf))
    if rid == 0x52:     # 'R'
        data = bytes(buf[7:-1])
        # Real Z4 quirk (seen in a hardware log for 20 05): the reply body starts
        # with a second copy of the reply header. Strip it.
        hdr = bytes(buf[:7])
        if data[:7] == hdr:
            log.warning("Reply repeats its own header; stripping it")
            data = data[7:]
        return Reply("R", data, bytes(buf))
    if rid == 0x44:     # 'D'
        return Reply("D", bytes(buf[7:-1]), bytes(buf))
    log.warning("Unknown SysEx reply id 0x%02X; treating as data: %s", rid, _hex(buf))
    return Reply("?", bytes(buf[7:-1]), bytes(buf))


# ----------------------------------------------------------------- parsers
class Disk:
    def __init__(self, handle, disk_type, fmt, scsi_id, writable, name):
        self.handle, self.disk_type, self.format = handle, disk_type, fmt
        self.scsi_id, self.writable, self.name = scsi_id, writable, name

    def __repr__(self):
        return "Disk(%d,%r,fmt=%d,rw=%d)" % (self.handle, self.name, self.format, self.writable)


def parse_disklist(data):
    """DISK records: WORD handle, BYTE type, BYTE format, BYTE scsi, BYTE writable, STRING name."""
    disks, i = [], 0
    while i < len(data):
        if len(data) - i < 7:
            log.warning("Trailing bytes in disk list ignored: %s", _hex(data[i:]))
            break
        handle = dec_word(data[i:i + 2])
        t, fmt, scsi, wr = data[i + 2:i + 6]
        j = data.find(b"\x00", i + 6)
        if j < 0:
            log.warning("Unterminated disk name; stopping: %s", _hex(data[i:]))
            break
        name = data[i + 6:j].decode("ascii", "replace")
        disks.append(Disk(handle, t, fmt, scsi, wr, name))
        i = j + 1
    return disks


def _clean_name(raw):
    raw = bytes(raw).lstrip(bytes(range(0x01, 0x20)))   # tolerate typed-reply type bytes
    return raw.decode("ascii", "replace")


def parse_names(data):
    """STRINGARRAY: NUL-separated names."""
    return [n for n in (_clean_name(p) for p in bytes(data).split(b"\x00")) if n]


def parse_namesizes(data):
    """Try known layouts; the real one is unconfirmed (spec uncertainty 4).
    A: name NUL dword(4);  B: typed 08 name NUL 04 dword(4);  C: names only."""
    data = bytes(data)
    if not data:
        return []
    for label, typed in (("A", False), ("B", True)):
        out, i, ok = [], 0, True
        while i < len(data):
            if typed:
                if data[i] != 0x08:
                    ok = False
                    break
                i += 1
            j = data.find(b"\x00", i)
            if j < 0:
                ok = False
                break
            k = j + 1
            if typed:
                if k >= len(data) or data[k] != 0x04:
                    ok = False
                    break
                k += 1
            if k + 4 > len(data):
                ok = False
                break
            name = data[i:j]
            if not name or any(c < 0x20 or c > 0x7E for c in name):
                ok = False
                break
            out.append((name.decode("ascii"), dec_dword(data[k:k + 4])))
            i = k + 4
        if ok:
            return out
    log.warning("File list did not match any known layout; showing names only (sizes unknown). Raw: %s", _hex(data, 400))
    return [(n, None) for n in parse_names(data)]


class Entry:
    def __init__(self, name, is_dir, size=None):
        self.name, self.is_dir, self.size = name, is_dir, size

    def __repr__(self):
        return "Entry(%r,%s,%r)" % (self.name, "dir" if self.is_dir else "file", self.size)


# ------------------------------------------------------------------ client
class Z4:
    def __init__(self, transport, timeout=5.0, busy_limit=None, busy_timeout=120.0):
        self.t = transport
        self.timeout = timeout
        # aksy waits indefinitely while the sampler answers 'AkaI' (each read has its own
        # timeout), so the limit is wall-clock based; busy_limit (packet count) is optional.
        self.busy_limit = busy_limit
        self.busy_timeout = busy_timeout

    def _busy_check(self, state):
        """state: [count, start_time]; raises when busy for too long."""
        if state[1] is None:
            state[1] = time.monotonic()
        state[0] += 1
        if (self.busy_limit is not None and state[0] > self.busy_limit) or \
                time.monotonic() - state[1] > self.busy_timeout:
            raise Z4Error("Sampler stayed busy too long")

    # ---- low level
    def _read(self, maxlen, timeout=None):
        return self.t.read(maxlen, self.timeout if timeout is None else timeout)

    def sysex(self, section, item, args=b""):
        self.t.write(usb_wrap_sysex(build_sysex(section, item, args)))
        buf, busy = bytearray(), [0, None]
        while True:
            pkt = bytes(self._read(SYSEX_READ_SIZE))
            if pkt == AKAI_BUSY:
                self._busy_check(busy)
                time.sleep(0.005 if busy[0] > 3 else 0)
                continue
            if len(pkt) <= 2 and not buf:       # keep-alive F0 F7 / empty
                continue
            if not buf and len(pkt) >= 5 and pkt[0] == 0xF0 and pkt[-1] == 0xF7 and pkt[4] == 0x4F:
                continue                        # 'O' intermediate ack
            buf += pkt
            if buf[-1] != 0xF7:
                continue
            if len(buf) >= 7 and buf[4] == 0x52 and (buf[5], buf[6]) != (section, item):
                # aksy rejects an 'R' reply for another command; here it is a stale reply
                # (e.g. left over from an aborted transfer): drop it and keep waiting.
                log.warning("Discarding stale reply for %02X %02X (wanted %02X %02X)", buf[5], buf[6], section, item)
                buf = bytearray()
                continue
            break
        log.debug("sysex %02X %02X reply: %s", section, item, _hex(buf, 200))
        return parse_reply(buf)

    # ---- disks
    def list_disks(self):
        try:
            self.sysex(SEC_DISK, 0x01)           # update_disklist (may not be required)
        except Z4DeviceError as e:
            log.warning("update_disklist failed (%s); continuing", e)
        return parse_disklist(self.sysex(SEC_DISK, 0x05).data)

    def select_disk(self, handle):
        self.sysex(SEC_DISK, 0x02, enc_word(handle))

    def enter(self, path=""):
        """Open folder by absolute path ('' = root, 'A\\B' for subfolders)."""
        path = (path or "").replace("/", "\\").strip("\\")
        self.sysex(SEC_DISK, 0x13, enc_string(""))
        if path:
            self.sysex(SEC_DISK, 0x13, enc_string(path))

    def list_folder(self, path=""):
        self.enter(path)
        folders = parse_names(self.sysex(SEC_DISK, 0x12).data)
        files = parse_namesizes(self.sysex(SEC_DISK, 0x22).data)
        entries = [Entry(n, True) for n in folders]
        entries += [Entry(n, False, s) for n, s in files]
        return entries

    def mkdir(self, path, name):
        check_name(name)
        self.enter(path)
        self.sysex(SEC_DISK, 0x16, enc_string(name))

    def delete_file(self, path, name):
        """Item 0x29 deletes files AND folders (with contents), so the target is
        verified to be a plain file in the listing first."""
        check_name(name)
        e = self.exists(path, name)
        if e is None:
            raise Z4NotFound("%r not found on the sampler" % name)
        if e.is_dir:
            raise Z4Error("%r is a folder; refusing to delete it as a file" % name)
        self.enter(path)
        self.sysex(SEC_DISK, 0x29, enc_string(e.name))

    def delete_folder(self, path, name):
        """Only deletes empty folders (client-side check; real behaviour of item 0x17
        on a non-empty folder is unverified)."""
        check_name(name)
        e = self.exists(path, name)
        if e is None:
            raise Z4NotFound("%r not found on the sampler" % name)
        if not e.is_dir:
            raise Z4Error("%r is a file, not a folder" % name)
        sub = (path or "").replace("/", "\\").strip("\\")
        if self.list_folder((sub + "\\" if sub else "") + e.name):
            raise Z4DeviceError(0x185)
        self.enter(path)
        self.sysex(SEC_DISK, 0x17, enc_string(e.name))

    def exists(self, path, name):
        """Case-insensitive lookup; an exact-case match wins."""
        found = None
        for e in self.list_folder(path):
            if e.name == name:
                return e
            if e.name.lower() == name.lower() and found is None:
                found = e
        return found

    # ---- download (device -> host)
    def download(self, path, name, out, size_hint=None, progress=None, cancel=None):
        """Write file `name` of folder `path` into binary file object `out`.
        Never touches existing local files itself; the caller opens `out`."""
        check_name(name)
        self.enter(path)
        self.t.write(bytes([CMD_GET]) + name.encode("ascii") + b"\x00")
        first, done, blocksize, maxread = True, 0, 16384, 16384
        for _ in range(10_000_000):
            if cancel and cancel():
                raise Z4Error("Cancelled")
            hdr = self._read_exact_header(maxread)
            off = int.from_bytes(hdr[0:4], "big")
            nxt = int.from_bytes(hdr[4:8], "big")
            if first and off == 1:
                raise Z4NotFound("File %r not found on the sampler (reply %s)" % (name, hdr.hex(" ")))
            first = False
            if nxt == 0:
                break
            if off != done:
                # aksy fseek()s to the header offset before writing the block
                log.warning("Header offset %d differs from bytes received %d", off, done)
                if off > done:
                    raise Z4Error("Download has a gap: block at offset %d but only %d bytes received" % (off, done))
                try:
                    out.seek(off)
                except (AttributeError, OSError, ValueError):
                    raise Z4Error("Sampler re-sent data at offset %d and the output is not seekable" % off)
                done = off
            if nxt > 64 * 1024 * 1024:
                raise Z4Error("Implausible block size %d from sampler: %s" % (nxt, hdr.hex(" ")))
            data = self._read_block(nxt)
            out.write(data)
            done += len(data)
            if progress:
                progress(done, size_hint or done)
            self.t.write(b"\x00")
            maxread = 8
        else:
            raise Z4Error("Download did not terminate")
        if progress:
            progress(done, done)
        return done

    def _read_exact_header(self, maxread):
        busy = [0, None]
        while True:
            pkt = bytes(self._read(maxread))
            if pkt == AKAI_BUSY:
                self._busy_check(busy)
                continue
            if len(pkt) != 8:
                raise Z4Error("Unexpected %d-byte reply while waiting for a block header: %s" % (len(pkt), _hex(pkt)))
            return pkt

    def _read_block(self, n):
        buf, busy = bytearray(), [0, None]
        while len(buf) < n:
            pkt = bytes(self._read(n - len(buf)))
            if not buf and pkt == AKAI_BUSY:
                self._busy_check(busy)
                continue
            if not pkt:
                raise Z4Error("Empty read during data block")
            buf += pkt
        return bytes(buf)

    # ---- upload (host -> device)
    def upload(self, path, name, src, size, progress=None, overwrite=False, cancel=None):
        """Send `size` bytes from seekable binary file `src` as `name` into folder `path`.
        Refuses to replace an existing sampler file unless overwrite=True."""
        check_name(name)
        if size <= 0:
            raise Z4Error("Zero-length files cannot be uploaded")
        if size >= 1 << 32:
            raise Z4Error("File too large")
        ex = self.exists(path, name)
        if ex and (ex.is_dir or not overwrite):
            raise Z4Exists("%r already exists on the sampler" % name)
        self.enter(path)
        self.t.write(bytes([CMD_PUT]) + size.to_bytes(4, "big") + name.encode("ascii") + b"\x00")
        final, busy, sent_all = False, [0, None], False
        for _ in range(10_000_000):
            if cancel and cancel() and not final:
                raise Z4Error("Cancelled (the sampler may hold a partial file; delete it)")
            try:
                pkt = bytes(self._read(64, 1.5 if final else None))
            except TransportTimeout:
                if final:
                    log.warning("No final status after upload; assuming success (unverified)")
                    break
                raise
            if pkt == AKAI_BUSY:
                self._busy_check(busy)
                continue
            if len(pkt) == 1:
                if pkt[0] == 1:
                    raise Z4Error("Sampler rejected the upload (invalid file, disk full or write-protected?)")
                if final or sent_all:
                    final = True     # 00 = finished; a 5-byte status may still follow
                    continue
                log.warning("Early 1-byte 00 status ignored")
                continue
            if len(pkt) == 5:
                log.debug("5-byte status %s: done", pkt.hex(" "))
                break
            if len(pkt) == 8:
                off = int.from_bytes(pkt[0:4], "big")
                blk = int.from_bytes(pkt[4:8], "big")
                if off >= size:
                    sent_all = final = True
                    if progress:
                        progress(size, size)
                    continue
                if blk == 0:
                    raise Z4Error("Sampler asked for a zero-size block at offset %d: %s" % (off, pkt.hex(" ")))
                src.seek(off)
                chunk = src.read(min(blk, size - off))
                if not chunk:
                    raise Z4Error("Local file ended early at offset %d" % off)
                if progress:
                    progress(off, size)
                self.t.write(chunk)
                self.t.write(b"\x00")
                continue
            raise Z4Error("Unexpected %d-byte reply during upload: %s" % (len(pkt), _hex(pkt)))
        else:
            raise Z4Error("Upload did not terminate")
        if progress:
            progress(size, size)
        # The final 5-byte status is not decoded by aksy either: verify via the listing.
        e = self.exists(path, name)
        if e is None or e.is_dir:
            raise Z4Error("Upload of %r was not confirmed: file missing from the sampler listing" % name)
        if e.size is not None and e.size != size:
            log.warning("Uploaded %r: listing reports %d bytes, sent %d", name, e.size, size)
