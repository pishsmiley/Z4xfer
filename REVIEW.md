# Independent review of z4xfer (against aksy-master, not PROTOCOL.md)

## 1. USB layer vs aksyxusb.c: matches
- Init `03 01` on EP 0x02; EPs 0x02/0x82; sysex wrapper `10 lenLO lenHI <F0..F7>`: match.
- Sysex framing `F0 47 5F 00 sec item args F7` (userref byte 0): matches Z48 `Command`/`Request`.
- Reply: id at byte 4 (O/D/R/E), cmd ids at 5-6, data from 7; error code = b8<<7|b7: match `sysex.Reply._parse`.
- GET `41 name\0`; header = 4B BE offset + 4B BE block size (`GET_BYTES_TRANSFERRED` = bytes 0..3, `GET_BLOCK_SIZE` = bytes 4..7); not-found = offset 1; 1-byte `00` continue after each block; first read 16384, then 8: match.
- PUT `40 size(4 BE) name\0`; 64-byte status reads; 1-byte 01 = invalid file, 00 = finished, 5 bytes = end, 8-byte = (offset, blocksize): match.
- `AkaI` busy and 'O' ack skipping: match.
- Python differences: C aborts on any read timeout (2 s each); Python 5 s. C does not skip 2-byte keep-alives in sysex (Python does; harmless).

## 2. SysEx items: match data/z48/disktools
Section 0x20: items 01 update_disklist, 02 select_disk(WORD), 05 get_disklist, 13 open_folder(STRING; "" = root), 12 folder names, 22 file names+sizes, 16 create_folder, 17 del_folder, 29 delete. All correct.
- WORD = 2x7-bit little-endian, DWORD = 4x7-bit little-endian, STRING = bytes+NUL untyped: match.
- DISK = WORD, BYTE type, BYTE format, BYTE scsi, BYTE writable, STRING (aksy model.py confirms the field order).
- NAMESIZEARRAY = name NUL dword(4): this is layout "A", tried first, so correct. Layout "B" (typed 08/04) is not what aksy decodes; it is harmless extra tolerance.
- Subfolder path = `A\B` after `open_folder('')`: same as aksy `Folder.set_current`.
- aksy/z48/disktools.py (corrupt, mixed S56K 0x10xx / 0x5E ids) was NOT used. Correct.

## 3. Simulator: circular
`simulator.py` is written from the same assumptions as protocol.py, so passing tests prove self-consistency, not hardware behaviour. Cases where tests pass but hardware could differ:
1. The 5-byte final PUT status is ignored by the code and by aksy. A real error code there would read as success. Now mitigated by verifying the file in the listing after upload.
2. The sim always sends the 1-byte `00` and 5-byte status in a fixed order. Real order and count are unknown.
3. Real handling of 0x17 on a non-empty folder is unknown (sim returns 0x185). Real 0x29 deletes folders recursively (documented), but the sim does so silently too.
4. Header offset semantics: the sim always sends offset = bytes so far.
5. The sim never sends a stale reply, a keep-alive, an `AkaI` mid-block, or an unsolicited ack mid-transfer.
6. Block sizes: the sim uses 16384 for GET and 8192 for PUT. Real PUT block sizes are unknown (C reallocs to whatever the device asks).
7. Whether a disk needs `update_disklist` first, whether empty folders return empty data or an error, and whether the listing size equals the byte size are all unverified.
8. Name rules: the real sampler may allow `:` or non-ASCII, or limit length to 16 chars. Not enforced client-side.
9. USB-level behaviour (libusb overflow on short max-length reads, ZLPs, kernel driver detach, Windows WinUSB) is not simulated.

## 4. Bugs found and fixed (all with tests in tests/test_protocol.py: class ReviewFixes, CliSafety)
1. **Path traversal / file clobber when saving to PC (GUI)**: sampler-supplied `e.name` was joined to the PC folder, and `open(dest+".part","wb")` ran BEFORE `check_name`, so a name like `..\..\x` truncated/deleted another file. Now `safe_local_name()` (rejects separators, `..`, `:`, Windows-illegal chars and reserved names, trailing dot/space, control/non-ASCII) is applied first. Downloads go through `cli.download_to_file()`, which uses a unique `mkstemp` `.part` file, so a user's own `x.wav.part` is never touched or removed. The CLI uses the same path.
2. **`check_name` accepted `.` and `..`**: `delete_file(path, "..")` would send 0x29 for the parent folder (recursive delete). Now rejected.
3. **`delete_file` could delete a folder recursively** (0x29 deletes folders and contents; CLI `rm` without `--folder` on a folder). It now looks the name up first and refuses folders and missing names, using the exact sampler-reported name.
4. **`delete_folder` relied on the device to refuse non-empty folders**: it now checks emptiness itself (error 0x185) and checks that the target is a folder.
5. **Upload could replace a folder** with `overwrite=True`: now always refused.
6. **Silent upload failure**: the 5-byte final status is undecoded, and a timeout there was "assumed success". Upload now confirms the file in the listing (missing = error; size mismatch = warning only, since listing size semantics are unverified).
7. **Busy limit was a packet count (600) with no sleep in the GET/PUT loops**: a slow disk could be misreported as "stayed busy" within a fraction of a second, whereas aksy waits indefinitely. It is now wall-clock based (`busy_timeout=120 s`; `busy_limit` kept as an optional count).
8. **Download ignored header offsets** (aksy fseeks to them): a gap or re-sent block silently corrupted the file. Now a gap is an error and a rewind seeks (the output must be seekable).
9. **Stale 'R' replies** (e.g. left over after a cancelled transfer) could be taken as the answer to the next command. aksy checks the command id; the code now discards mismatched 'R' replies.
10. **GUI thread safety**: `root.after()` was called from the worker thread (not safe in Tk). Progress is now stored and applied by the 100 ms `_poll` in the UI thread. `_quit` closed USB from the UI thread while a job might still be using it. It now cancels, runs the close on the worker, and joins (5 s).
11. The GUI delete confirmation now lists the names.

## 5. Tests / compile
Baseline: 26 tests OK. After changes: 37 tests OK (`python3 -I -m unittest`). All files `py_compile` clean. gui.py could only be compiled: tkinter is not installed here, so the GUI changes are unexecuted.

## Remaining risks (ranked)
1. Everything is untested on hardware. The 5-byte PUT status, the PUT block size and ordering, and the empty-folder reply are guesses shared with aksy's TODOs.
2. Cancel/timeout mid-transfer leaves the sampler mid-protocol (GET waiting for the `00`, PUT with a partial file). There is no abort (the `0xFF` Z48_ABORT is defined in aksyxusb.h but unused by aksy and not implemented here), and no drain. The next command may fail or desync; reconnect is the only recovery. A partial PUT file stays on the sampler.
3. PUT overwrite semantics on the device are unknown (replace vs error 0x204); no delete-then-put is attempted.
4. A rejected-by-pyusb write (e.g. a >5 s block write) or a short/odd packet during header reads raises an error, with no retry.
5. Sampler-supplied folder names are used unvalidated as sampler paths when navigating (backslash-joined); harmless on the device side but not sanitised.
6. TOCTOU on PC overwrite check (exists check, then `os.replace`) and on the sampler exists/put check.
7. Names are limited to printable ASCII without `\ / :`. The real Z4 limit (probably 16 chars for items) is not enforced.
8. Windows: libusb/WinUSB driver binding is user-managed (Zadig); `claim_interface` on Linux may need the kernel driver detached.
