# SPDX-License-Identifier: GPL-2.0-or-later
"""A fake Z4 implementing the replies described in PROTOCOL.md, as a Transport."""
from collections import deque

from .protocol import (AKAI_BUSY, Transport, TransportTimeout, dec_word, enc_word, enc_dword)


class Folder:
    def __init__(self):
        self.files = {}      # name -> bytes
        self.folders = {}    # name -> Folder


class SimDisk:
    def __init__(self, handle, name, writable=1, fmt=5):
        self.handle, self.name, self.writable, self.fmt = handle, name, writable, fmt
        self.root = Folder()


class SimulatedZ4(Transport):
    def __init__(self, block=16384, busy=0, ack_first=False, chunk=None, put_final="both", reject_overwrite=False):
        self.disks = []
        self.block, self.busy, self.ack_first, self.chunk = block, busy, ack_first, chunk
        self.put_final, self.reject_overwrite = put_final, reject_overwrite
        self.cur = None
        self.path = []
        self.q = deque()
        self.inited = False
        self.put = None
        self.get = None
        self.log = []          # every received OUT packet (for assertions)

    # --- setup helpers
    def add_disk(self, name, writable=1):
        d = SimDisk(len(self.disks) + 1, name, writable)
        self.disks.append(d)
        return d

    def _folder(self, parts=None):
        f = self.cur.root
        for p in (self.path if parts is None else parts):
            f = f.folders[p]
        return f

    # --- Transport
    def read(self, maxlen, timeout=2.0):
        if not self.q:
            raise TransportTimeout("sim: nothing to read")
        pkt = self.q.popleft()
        if len(pkt) > maxlen:
            self.q.appendleft(pkt[maxlen:])
            pkt = pkt[:maxlen]
        return pkt

    def _push(self, pkt):
        for _ in range(self.busy):
            self.q.append(AKAI_BUSY)
        self.q.append(pkt)

    def write(self, data):
        data = bytes(data)
        self.log.append(data)
        if self.put and self.put["state"] in ("data", "marker"):
            return self._put_write(data)
        if data == b"\x03\x01":
            self.inited = True
        elif data[0] == 0x10:
            n = data[1] | data[2] << 8
            assert n == len(data) - 3, "bad sysex length"
            self._sysex(data[3:])
        elif data[0] == 0x41:
            self._start_get(data[1:].rstrip(b"\x00").decode("ascii"))
        elif data[0] == 0x40:
            self._start_put(data)
        elif data == b"\x00" and self.get:
            self._get_next()
        else:
            raise AssertionError("sim: unexpected OUT %r" % data[:16])

    # --- sysex
    def _reply(self, sec, item, kind, data=b""):
        if self.ack_first:
            self.q.append(bytes([0xF0, 0x47, 0x5F, 0, 0x4F, sec, item, 0xF7]))
        self._push(bytes([0xF0, 0x47, 0x5F, 0, kind, sec, item]) + data + b"\xF7")

    def _err(self, sec, item, code):
        self._reply(sec, item, 0x45, bytes([code & 0x7F, code >> 7]))

    @staticmethod
    def _str(args):
        assert args[-1] == 0
        return args[:-1].decode("ascii")

    def _sysex(self, p):
        assert p[0] == 0xF0 and p[-1] == 0xF7 and p[1:4] == b"\x47\x5f\x00", p
        sec, item, args = p[4], p[5], p[6:-1]
        assert sec == 0x20, "sim only knows section 0x20"
        try:
            self._disk_cmd(item, args)
        except KeyError:
            self._err(sec, item, 0x101)

    def _disk_cmd(self, item, a):
        S = 0x20
        if item == 0x01:
            return self._reply(S, item, 0x44)
        if item == 0x05:
            data = b""
            for d in self.disks:
                data += enc_word(d.handle) + bytes([1, d.fmt, 0, d.writable]) + d.name.encode() + b"\x00"
            return self._reply(S, item, 0x52, data)
        if item == 0x02:
            h = dec_word(a)
            m = [d for d in self.disks if d.handle == h]
            if not m:
                return self._err(S, item, 0x103)
            self.cur, self.path = m[0], []
            return self._reply(S, item, 0x44)
        if self.cur is None:
            return self._err(S, item, 0x182)
        if item == 0x13:
            name = self._str(a)
            parts = [x for x in name.split("\\") if x]
            if not parts:
                self.path = []
            else:
                self._folder(parts)      # KeyError if missing
                self.path = parts
            return self._reply(S, item, 0x44)
        f = self._folder()
        if item == 0x12:
            return self._reply(S, item, 0x52, b"".join(n.encode() + b"\x00" for n in sorted(f.folders)))
        if item == 0x22:
            return self._reply(S, item, 0x52, b"".join(
                n.encode() + b"\x00" + enc_dword(len(v)) for n, v in sorted(f.files.items())))
        if item == 0x16:
            n = self._str(a)
            if n in f.folders or n in f.files:
                return self._err(S, item, 0x204)
            if not self.cur.writable:
                return self._err(S, item, 0x187)
            f.folders[n] = Folder()
            return self._reply(S, item, 0x44)
        if item == 0x17:
            n = self._str(a)
            if f.folders[n].files or f.folders[n].folders:
                return self._err(S, item, 0x185)
            del f.folders[n]
            return self._reply(S, item, 0x44)
        if item == 0x29:
            n = self._str(a)
            if not self.cur.writable:
                return self._err(S, item, 0x187)
            if n in f.files:
                del f.files[n]
            else:
                del f.folders[n]
            return self._reply(S, item, 0x44)
        self._err(S, item, 0x00)

    # --- disk get
    def _start_get(self, name):
        f = self._folder()
        if name not in f.files:
            self._push((1).to_bytes(4, "big") + (0).to_bytes(4, "big"))
            return
        self.get = {"data": f.files[name], "off": 0}
        self._push(b"\x00" * 4 + min(self.block, len(self.get["data"])).to_bytes(4, "big"))
        self._get_data()

    def _get_data(self):
        g = self.get
        n = min(self.block, len(g["data"]) - g["off"])
        blk = g["data"][g["off"]:g["off"] + n]
        step = self.chunk or max(n, 1)
        for i in range(0, n, step):
            self.q.append(blk[i:i + step])

    def _get_next(self):
        g = self.get
        g["off"] += min(self.block, len(g["data"]) - g["off"])
        rest = len(g["data"]) - g["off"]
        self._push(g["off"].to_bytes(4, "big") + min(self.block, rest).to_bytes(4, "big"))
        if rest:
            self._get_data()
        else:
            self.get = None

    # --- disk put
    def _start_put(self, d):
        size = int.from_bytes(d[1:5], "big")
        name = d[5:].rstrip(b"\x00").decode("ascii")
        f = self._folder()
        if not self.cur.writable or (self.reject_overwrite and name in f.files):
            return self._push(b"\x01")
        self.put = {"size": size, "name": name, "buf": bytearray(), "state": "data", "blk": 0, "got": 0}
        self._put_header()

    def _put_header(self):
        p = self.put
        off = len(p["buf"])
        blk = min(self.block // 2, p["size"] - off)   # device picks its own (smaller) block size
        p["blk"], p["got"], p["state"] = blk, 0, "data"
        self._push(off.to_bytes(4, "big") + blk.to_bytes(4, "big"))

    def _put_write(self, data):
        p = self.put
        if p["state"] == "data":
            p["buf"] += data
            p["got"] += len(data)
            assert p["got"] <= p["blk"], "host sent more than requested block"
            if p["got"] == p["blk"]:
                p["state"] = "marker"
            return
        assert data == b"\x00", "expected continue marker"
        if len(p["buf"]) >= p["size"]:
            self._finish_put()
        else:
            self._put_header()

    def _finish_put(self):
        p, self.put = self.put, None
        self._folder().files[p["name"]] = bytes(p["buf"])
        self._push(p["size"].to_bytes(4, "big") + b"\x00" * 4)
        if self.put_final in ("both", "byte"):
            self.q.append(b"\x00")
        if self.put_final in ("both", "five"):
            self.q.append(b"\x00" * 5)
