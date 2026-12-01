# SPDX-License-Identifier: GPL-2.0-or-later
# Derived from aksy (Copyright (C) 2005-2007 Walco van Loon).
"""Two-pane tkinter GUI: PC folder | sampler. UNTESTED on real hardware.
Thin on purpose: all protocol logic lives in protocol.py, threading in worker.py."""
import logging
import os
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .cli import download_to_file
from .protocol import Z4Error, safe_local_name
from .worker import Worker

log = logging.getLogger("z4xfer")
try:
    from tkinterdnd2 import DND_FILES, DND_TEXT, TkinterDnD
except ImportError:          # drag and drop is optional; buttons always work
    TkinterDnD = None

INTERNAL = "z4xfer-internal"


class App:
    def __init__(self, sim=False, debug=False):
        self.root = TkinterDnD.Tk() if TkinterDnD else tk.Tk()
        self.root.title("z4xfer - Akai Z4 transfer (untested on real hardware)")
        self.sim, self.debug = sim, debug
        self.worker = Worker()
        self._pct = None
        self.z4 = self.transport = None
        self.pc_dir = os.path.expanduser("~")
        self.disk = None            # Disk or None (= showing disk list)
        self.rpath = []             # folder parts inside the disk
        self.entries = []           # sampler listing (protocol.Entry or Disk)
        self._build()
        self.root.after(100, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._quit)
        self.refresh_pc()

    # ---- layout
    def _build(self):
        r = self.root
        top = ttk.Frame(r)
        top.pack(fill="x", padx=6, pady=4)
        ttk.Button(top, text="Connect to Z4", command=self.connect).pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh_remote).pack(side="left", padx=4)
        self.status = tk.StringVar(value="Not connected." + ("" if TkinterDnD else
                                   " (Drag and drop unavailable: use the Copy buttons.)"))
        ttk.Label(top, textvariable=self.status).pack(side="left", padx=8)
        panes = ttk.Frame(r)
        panes.pack(fill="both", expand=True, padx=6)
        left, mid, right = ttk.Frame(panes), ttk.Frame(panes), ttk.Frame(panes)
        left.pack(side="left", fill="both", expand=True)
        mid.pack(side="left", padx=6)
        right.pack(side="left", fill="both", expand=True)
        self.pc_label = tk.StringVar()
        ttk.Label(left, textvariable=self.pc_label).pack(anchor="w")
        self.pc = self._tree(left, ("size",))
        bar = ttk.Frame(left)
        bar.pack(fill="x")
        ttk.Button(bar, text="Choose PC folder...", command=self.choose_pc).pack(side="left")
        self.rlabel = tk.StringVar(value="Sampler")
        ttk.Label(right, textvariable=self.rlabel).pack(anchor="w")
        self.rt = self._tree(right, ("size",))
        bar = ttk.Frame(right)
        bar.pack(fill="x")
        ttk.Button(bar, text="New folder", command=self.mkdir).pack(side="left")
        ttk.Button(bar, text="Delete", command=self.delete).pack(side="left", padx=4)
        ttk.Button(mid, text="Copy ->", command=self.copy_to_sampler).pack(pady=(40, 4))
        ttk.Button(mid, text="<- Copy", command=self.copy_to_pc).pack()
        self.pc.bind("<Double-1>", lambda e: self.pc_open())
        self.rt.bind("<Double-1>", lambda e: self.remote_open())
        self.progress = ttk.Progressbar(r, maximum=100)
        self.progress.pack(fill="x", padx=6, pady=4)
        ttk.Button(r, text="Cancel transfer", command=self.worker.cancel_flag.set).pack(pady=(0, 4))
        if TkinterDnD:
            self._setup_dnd()

    def _tree(self, parent, cols):
        f = ttk.Frame(parent)
        f.pack(fill="both", expand=True)
        t = ttk.Treeview(f, columns=cols, selectmode="extended")
        t.heading("#0", text="Name")
        t.heading("size", text="Size")
        t.column("size", width=90, anchor="e")
        sb = ttk.Scrollbar(f, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return t

    def _setup_dnd(self):
        try:
            self.rt.drop_target_register(DND_FILES)
            self.rt.dnd_bind("<<Drop>>", self._drop_on_sampler)
            self.pc.drop_target_register(DND_TEXT)
            self.pc.dnd_bind("<<Drop>>", self._drop_on_pc)
            self.pc.drag_source_register(1, DND_FILES)
            self.pc.dnd_bind("<<DragInitCmd>>", lambda e: ("copy", DND_FILES, self._pc_selected()))
            self.rt.drag_source_register(1, DND_TEXT)
            self.rt.dnd_bind("<<DragInitCmd>>", lambda e: ("copy", DND_TEXT, INTERNAL))
        except Exception as e:      # DnD must never break the app
            log.warning("drag and drop setup failed: %s", e)

    # ---- helpers
    def error(self, exc):
        log.error("GUI error: %r", exc)
        msg = str(exc) if isinstance(exc, Z4Error) else "%s: %s" % (type(exc).__name__, exc)
        messagebox.showerror("z4xfer", msg)
        self.status.set("Error: " + msg.splitlines()[0])

    def _poll(self):
        if self._pct is not None:
            self.progress.configure(value=self._pct)
        self.worker.poll()
        self.root.after(100, self._poll)

    def set_progress(self, done, total):     # worker thread: only store; Tk is touched in _poll
        self._pct = 100.0 * done / max(total, 1)

    def run(self, fn, done=None, status=None):
        if status:
            self.status.set(status)
        self.worker.submit(fn, lambda res, exc: self._finished(res, exc, done))

    def _finished(self, res, exc, done):
        self._pct = None
        self.progress.configure(value=0)
        if exc is not None:
            return self.error(exc)
        self.status.set("Ready.")
        if done:
            done(res)

    # ---- PC pane
    def refresh_pc(self):
        self.pc_label.set("PC: " + self.pc_dir)
        self.pc.delete(*self.pc.get_children())
        self.pc.insert("", "end", iid="..", text="[..]")
        try:
            names = sorted(os.listdir(self.pc_dir), key=lambda n: (not os.path.isdir(os.path.join(self.pc_dir, n)), n.lower()))
        except OSError as e:
            return self.error(e)
        for n in names:
            p = os.path.join(self.pc_dir, n)
            isd = os.path.isdir(p)
            try:
                size = "" if isd else str(os.path.getsize(p))
            except OSError:
                size = "?"
            self.pc.insert("", "end", iid=n, text=("[%s]" % n) if isd else n, values=(size,))

    def choose_pc(self):
        d = filedialog.askdirectory(initialdir=self.pc_dir)
        if d:
            self.pc_dir = d
            self.refresh_pc()

    def pc_open(self):
        sel = self.pc.selection()
        if not sel:
            return
        p = os.path.normpath(os.path.join(self.pc_dir, sel[0]))
        if os.path.isdir(p):
            self.pc_dir = p
            self.refresh_pc()

    def _pc_selected(self):
        return " ".join("{%s}" % os.path.join(self.pc_dir, s) for s in self.pc.selection() if s != "..")

    # ---- sampler pane
    def connect(self):
        def job():
            from .cli import connect
            if self.transport:
                self.transport.close()
            self.z4, self.transport = connect(self.sim, self.debug)
            return self.z4.list_disks()
        self.run(job, self._show_disks, "Connecting...")

    def _show_disks(self, disks):
        self.disk, self.rpath, self.entries = None, [], disks
        self.rlabel.set("Sampler: disks")
        self.rt.delete(*self.rt.get_children())
        for i, d in enumerate(disks):
            self.rt.insert("", "end", iid=str(i), text="[%s]" % d.name, values=("",))
        self.status.set("Connected. %d disk(s)." % len(disks))

    def _show_folder(self, entries):
        self.entries = entries
        self.rlabel.set("Sampler: %s:\\%s" % (self.disk.name, "\\".join(self.rpath)))
        self.rt.delete(*self.rt.get_children())
        self.rt.insert("", "end", iid="up", text="[..]")
        for i, e in enumerate(entries):
            self.rt.insert("", "end", iid=str(i), text=("[%s]" % e.name) if e.is_dir else e.name,
                           values=("" if e.is_dir or e.size is None else e.size,))

    def refresh_remote(self):
        if not self.z4:
            return self.connect()
        if self.disk is None:
            return self.connect()
        path = "\\".join(self.rpath)
        self.run(lambda: self.z4.list_folder(path), self._show_folder, "Reading folder...")

    def remote_open(self):
        sel = self.rt.selection()
        if not sel or not self.z4:
            return
        if self.disk is None:
            d = self.entries[int(sel[0])]
            def opened(entries):
                # only now (after the sampler accepted the disk) switch view state
                self.disk, self.rpath = d, []
                self._show_folder(entries)
            return self.run(lambda: (self.z4.select_disk(d.handle), self.z4.list_folder(""))[1],
                            opened, "Opening disk...")
        if sel[0] == "up":
            if self.rpath:
                self.rpath.pop()
                return self.refresh_remote()
            return self.connect()
        e = self.entries[int(sel[0])]
        if e.is_dir:
            self.rpath.append(e.name)
            self.refresh_remote()

    def _remote_selected(self):
        if self.disk is None:
            return []
        return [self.entries[int(i)] for i in self.rt.selection() if i != "up"]

    def _select_disk_then(self, fn):
        h, path = self.disk.handle, "\\".join(self.rpath)
        def job():
            self.z4.select_disk(h)
            return fn(path)
        return job

    # ---- transfers
    def _drop_on_sampler(self, event):
        files = [f for f in self.root.tk.splitlist(event.data) if os.path.isfile(f)]
        self.upload(files)

    def _drop_on_pc(self, event):
        if event.data == INTERNAL:
            self.copy_to_pc()

    def copy_to_sampler(self):
        sel = self.pc.selection()
        self.upload([os.path.join(self.pc_dir, s) for s in sel if s != ".." and os.path.isfile(os.path.join(self.pc_dir, s))])

    def upload(self, files):
        if not self.z4 or self.disk is None:
            return messagebox.showinfo("z4xfer", "Connect and open a sampler disk/folder first.")
        if not files:
            return messagebox.showinfo("z4xfer", "Select one or more files (not folders) on the PC first.")
        existing = {e.name.lower() for e in self.entries if not isinstance(e, type(self.disk))}
        todo = []
        for f in files:
            name = os.path.basename(f)
            ow = False
            if name.lower() in existing:
                if not messagebox.askyesno("Overwrite?", "%s already exists on the sampler. Overwrite it?" % name):
                    continue
                ow = True
            todo.append((f, name, ow))

        def each(path):
            for f, name, ow in todo:
                with open(f, "rb") as fh:
                    self.z4.upload(path, name, fh, os.path.getsize(f), self.set_progress, ow, self.worker.cancel_flag.is_set)
            return len(todo)
        if todo:
            self.run(self._select_disk_then(each), lambda n: (self.refresh_remote(), self.status.set("Uploaded %d file(s)." % n)),
                     "Uploading...")

    def copy_to_pc(self):
        items = [e for e in self._remote_selected() if not e.is_dir]
        if not items:
            return messagebox.showinfo("z4xfer", "Select one or more sampler files first.")
        todo = []
        for e in items:
            try:
                safe_local_name(e.name)      # sampler-supplied: never trust as a path
            except Z4Error as exc:
                self.error(exc)
                continue
            dest = os.path.join(self.pc_dir, e.name)
            if os.path.exists(dest) and not messagebox.askyesno("Overwrite?", "%s exists on the PC. Overwrite it?" % dest):
                continue
            todo.append((e, dest))

        def each(path):
            for e, dest in todo:
                download_to_file(self.z4, path, e.name, dest, e.size, self.set_progress, self.worker.cancel_flag.is_set)
            return len(todo)
        if todo:
            self.run(self._select_disk_then(each), lambda n: (self.refresh_pc(), self.status.set("Downloaded %d file(s)." % n)),
                     "Downloading...")

    def mkdir(self):
        if self.disk is None:
            return
        name = simpledialog.askstring("New folder", "Folder name:")
        if name:
            self.run(self._select_disk_then(lambda p: self.z4.mkdir(p, name)), lambda _: self.refresh_remote(), "Creating folder...")

    def delete(self):
        items = self._remote_selected()
        names = "\n".join(e.name for e in items[:10]) + ("\n..." if len(items) > 10 else "")
        if not items or not messagebox.askyesno("Delete", "Delete %d item(s) from the sampler? This cannot be undone.\n\n%s" % (len(items), names)):
            return

        def each(path):
            for e in items:
                (self.z4.delete_folder if e.is_dir else self.z4.delete_file)(path, e.name)
        self.run(self._select_disk_then(each), lambda _: self.refresh_remote(), "Deleting...")

    def _quit(self):
        # close USB from the worker thread, after the running job, never concurrently
        self.worker.cancel_flag.set()
        t = self.transport
        if t:
            self.worker.submit(t.close)
        self.worker.stop()
        self.worker.thread.join(5.0)
        self.root.destroy()


def main(sim=False, debug=False):
    App(sim, debug).root.mainloop()
    return 0
