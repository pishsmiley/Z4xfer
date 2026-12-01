# Akai Z4/Z8 USB disk protocol: clean-room spec derived from aksy
Tags: CONFIRMED (file:line) = read in source; INFERRED = deduced. Paths relative to aksy-master/src.
Abbrev: X = aksyx/aksyxusb.c, H = aksyx/aksyxusb.h, T = aksy/devices/akai/sysex_types.py,
S = aksy/devices/akai/sysex.py, D = ../data/z48/disktools, M = aksy/devices/akai/model.py.

## 1. USB layer
- VID 0x09e8, Z4/Z8 PID 0x005f; EP_OUT 0x02, EP_IN 0x82. CONFIRMED H:4-10.
- Open: set configuration 1, claim interface 0 (X:87-93). Then bulk write `03 01` (2 bytes, 1000 ms timeout)
  as init, "snooped from ak.Sys" (X:107-108). CONFIRMED. No reply read after init (X:108). CONFIRMED.
- Release interface + close on exit (X:193-195).
- Framing: every command is a bulk OUT; first byte is the USB-command id (H:15-19):
  0x10 exec sysex, 0x41 disk get, 0x40 disk put, 0x20/0x21 memory put/get-sample (ignore).
- Status packets on IN: 4 bytes `41 6b 61 49` ("AkaI") = sampler busy, just re-read (H:74, X:496, X:677). CONFIRMED.

### 1a. SysEx exec (cmd 0x10)
OUT: `10 <len_lo> <len_hi> <sysex bytes F0..F7>`; len = sysex length incl. F0/F7, 16-bit LE. CONFIRMED X:390-402.
Reply loop (X:481-513): bulk read; discard packets that are "AkaI" or are a SysEx whose reply-id byte is 0x4f ('O' ok/ack);
append others; stop when the last byte of a packet == 0xF7; grow buffer if full (initial 8192, X:200). Reads
need to accept >=64 bytes (use 8192+ read size; libusb splits at 512 max-packet for HS). CONFIRMED.
Timeout per read; on timeout -> error (X:491, aksyx.c:218). Python uses USB_TIMEOUT (value not checked).

### 1b. Disk GET (device -> host), cmd 0x41  (X:634-752, 754-808)
1. OUT: `41 <filename ASCII> 00` (name relative to the currently open folder; NUL included). CONFIRMED X:798-803.
   Note LOC_DISK=0, LOC_MEMORY=1 (enum, H:91-92); get branches `location == LOC_MEMORY` (X:765).
2. Loop, IN read with buffer sized `blocksize` (initial 16384 = 4096*4, X:638), state flag read_transfer_status=1 initially:
   - A read returning exactly 8 bytes (header): bytes[0..3] = big-endian "bytes_transferred/actual offset",
     bytes[4..7] = big-endian next block size (H:69-70). CONFIRMED.
     * if bytes[0..3]==1 -> file not found (X:701-704). (Note: value 1 as BE int of first 4 bytes.) CONFIRMED.
     * next block size == 0 -> transfer complete (X:708-712).
     * else set blocksize = next size, expect data block next.
   - A read returning full `blocksize` bytes while expecting data: write to file (at offset `actually_transferred`
     if >0, X:675-681), then OUT a single `00` byte (ack/continue), set blocksize=8 (expect header).
   - 4-byte read: "AkaI" -> retry; else treated as S56K 4-byte block size (not Z4; ignore).
   - anything else -> error.
   So sequence: OUT 41 name00; IN 8-byte header; IN data(blocksize); OUT 00; IN 8-byte header; ... until blocksize==0.
   Corner: final data block shorter than blocksize? Code requires rc==blocksize exactly (X:672) so the
   header must announce the exact size of each block incl. the last. INFERRED (header gives exact size).
3. Empty/unknown file: header with first word 1. Unexpected read size -> abort.

### 1c. Disk PUT (host -> device), cmd 0x40  (X:810-1000)
1. OUT: `40 <size BE 4 bytes> <dest name ASCII> 00`. Size = file size (0-length refused locally). CONFIRMED X:888-905.
   (command byte[0]=CMD_DISK_PUT for Z, X:884-886.)
2. Loop, IN read (64-byte buffer, X:935):
   - 1 byte reply: 0x01 = invalid file error -> abort; 0x00 = transfer finished (for Z: keep reading, X:947-954; Z reply
     arrives after final block, then loop ends because next read gives 5-byte reply or bytes_read==0 -- see uncertainty).
   - "AkaI" -> re-read.
   - 8 bytes: [0..3]=BE bytes already transferred offset, [4..7]=BE block size the device wants next (X:970-975).
     If offset == filesize -> keep reading (final status), else: read `blocksize` bytes from file at offset, OUT those
     bytes (single bulk write, up to blocksize e.g. 32768 initial), then OUT `00` (continue marker). (X:983-989)
   - 5-byte reply -> finished (X:978-980, contents unchecked).
   So: OUT 40 sz name00; IN 8B hdr(off=0,blk=N); OUT N bytes; OUT 00; IN 8B hdr(off,blk) ... ; IN 8B hdr(off==size) ;
   then IN 1B 00 and/or 5B -> done. CONFIRMED structure, INFERRED details of final packets.
   Overwrite behaviour and write-protected/disk full: reply 0x01 byte or hang -> INFERRED.
   Dest folder = currently open folder (INFERRED: aksy never passes a path, M:276).

## 2. SysEx
Frame (device id 0x5f Z4/Z8, userref empty): X:215-224, S:56-63
`F0 47 5F <userref> <section> <item> <args...> F7`
- 47 = Akai ID; 5F = Z48 id (S:6, H:6). userref with no userref = single byte `00` (C: byte = userref_length<<4 = 0, X:219).
- Python Request with USERREF type, request_id 0 -> `00` (T:~211). Optional userref nonzero: `10 xx` (BYTE) or `20 lo hi` (WORD) in
  generic type; Z48USERREF uses 0x20/0x40 length codes (T Z48UserRefType) -- unused in C path; use `00`. CONFIRMED.
Reply: `F0 47 5F <userref(1 byte 00 echo)> <reply_id> <section> <item> <data...> F7` (S:154-194, X:243-252: reply_id at index 4+userref_len).
reply_id: 0x52 'R' reply with data; 0x44 'D' done; 0x4f 'O' ok (intermediate ack, skipped by C reader); 0x45 'E' error.
Error data: 2 bytes after section/item: code = b1<<7 | b0 (S:179-183; note C reads bytes at +7,+8 after userref offset 0: X:250-251). CONFIRMED.
Reply data for 'R' starts after section+item (2 bytes): X:243-247 (offset 7+userref_len); S:165-173.
If the reply spec is unspecified the data is "typed" (each value prefixed by type byte, T TypedCompositeType); with spec it is untyped (S:190-193).
Keep-alive: reply of len 2 (F0 F7) ignored (S:158).

### Error codes (S:215-249, H:116-154): 0x00 unsupported, 0x01 checksum, 0x02 unknown, 0x03 bad msg, 0x04 param range,
0x05 op pending, 0x80 system, 0x81 no effect, 0x82 fatal, 0x83 CPU mem full, 0x84 wave mem full, 0x100 unknown item,
0x101 item not found, 0x102 in use, 0x103 bad handle, 0x104 bad name, 0x105 max items, 0x120 KG not found,
0x180 unknown disk err, 0x181 no disks, 0x182 disk invalid, 0x183 load err, 0x184 create err, 0x185 dir not empty,
0x186 delete err, 0x187 disk write-protected, 0x188 disk not writable, 0x189 disk full, 0x18A disk abort,
0x200 file err, 0x201 format unsupported, 0x202 wav bad, 0x203 file not found, 0x204 file exists. 0x101/0x203 -> ENOENT in aksy.

### Disktools commands (Z4: section 0x20) CONFIRMED D (data/z48/disktools); item = 2nd byte.
WARNING: src/aksy/devices/akai/z48/disktools.py is a CORRUPT mix: many cmds use S56K id 0x5e / section 0x10 / userref S56K
(z48/disktools.py:15-50). For Z4 trust data/z48/disktools (section 0x20, id 0x5f). The mixed ones (0x10 xx) are
Z4-incompatible except possibly via the S56K path; INFERRED that Z4 actual is `20 xx`.
| name | sec,item | args | reply |
| update_disklist | 20 01 | - | D (done) |
| select_disk | 20 02 | WORD handle | D |
| test_disk | 20 03 | WORD | D |
| get_no_disks | 20 04 | - | R: BYTE (data file says "PAD BYTE"; typed => `00 <n>`? INFERRED) |
| get_disklist | 20 05 | - | R: untyped repeated DISK records (S:DISKLIST T:~DisklistType) |
| get_curr_path | 20 09 | - | R: STRING |
| eject_disk | 20 0D | WORD | D |
| get_no_folders | 20 10 | - | R: WORD |
| get_folder_names | 20 12 | - | R: STRINGARRAY (NUL-separated names to F7) |
| open_folder | 20 13 | STRING (path, '' = root) | D |
| load_folder | 20 15 | STRING | D (loads to memory: avoid) |
| create_folder | 20 16 | STRING | D |
| del_folder | 20 17 | STRING | D |
| rename_folder | 20 18 | STRING,STRING | D |
| get_no_files | 20 20 | - | R: WORD |
| get_filenames | 20 22 | - | R: names+sizes (see below) |
| rename_file | 20 28 | STRING,STRING | D |
| delete (file or folder+content) | 20 29 | STRING | D |
| load_file | 20 2A | STRING | D (to memory; avoid) |
Z4 item numbering from D; the 'D' vs 'R' replies are INFERRED from reply_spec None => sysex.py:154-194 treats D/O as None.

## 3. Data types (T)
All values are 7-bit clean (each byte <=0x7f).
- BYTE: 1 byte. BOOL: BYTE 0/1. Type id 0x00 (T:~65).
- WORD (id 0x02): 2 bytes LE-7bit: `v&0x7f, v>>7`. max 16383. CompoundWord (S56K only): big-endian.
- SIGNED BYTE id 01: `sign, abs`. SIGNED WORD id 03: `sign, lo, hi`.
- DWORD (id 04): 4 bytes, 7-bit little-endian groups: `v&7f,(v>>7)&7f,(v>>14)&7f,(v>>21)&7f` (max 2^28-1).
- SDWORD 05 (sign+4), QWORD 06 (8 groups LE), SQWORD 07 (sign+8). TWO/THREE/FOUR_BYTES ids 09/0a/0b. STRING id 08.
- STRING: ASCII bytes + 0x00 terminator. In typed replies a leading 0x08 type byte precedes; in untyped it does not.
  Encode: bytes + NUL, no type byte (T StringType.encode). CONFIRMED. Aksy sends args UNTYPED (Command.create_arg_bytes S:33-43).
- Typed replies (reply_spec None): `<typeid><value>` repeated (T TypedCompositeType).
- DISK record (untyped in DISKLIST): WORD handle, BYTE disk_type(0 floppy,1 HD,2 CD,3 removable), BYTE format
  (0 other,1 MSDOS,2 FAT32,3 ISO9660,4 S1000,5 S3000,6 EMU,7 ROLAND,8 CD-AUDIO,100 EMPTY), BYTE scsi_id, BYTE writable, STRING name.
  CONFIRMED T:DiskType, M:41-50. List ends at F7.
- get_filenames reply: aksy python decodes NAMESIZEARRAY: repeated [STRING name, then 4 bytes DWORD(5-byte incl. type? see below)]
  CONFIRMED T:NameSizeArrayType: after STRING terminator it reads `string[len_parsed-1 : len_parsed+4]` i.e. the NUL plus 4 bytes
  with typed=False: DWORD.decode of a 5-byte slice drops first byte (the NUL) when len==size+1. So record = `name NUL size(4 bytes 7-bit LE DWORD)`.
  Files vs folders: files are those from get_filenames, folders from get_folder_names (separate commands); aksy also filters names with
  regex `[ -~]+$` (printable) and file extensions akm|akp|pgm|wav|aiff?|mid (fileutils.py:5-33, M:215-227).
- Handles: disk handle = WORD from disklist. Item handles = DWORD (not needed for disk browse).
- Folder path argument: M:243-245 does open_folder('') (root) then open_folder(path with '/' replaced by '\\'), i.e. backslash-separated
  full path from root, e.g. `SUB\SUB2`. CONFIRMED.

## 4. Flows
```
connect(): find 09e8:005f; set_config(1); claim_if(0); write(EP_OUT, b"\x03\x01")
sysex(sec,item,args): payload=F0 47 5F 00 sec item args F7; write(10, lo, hi, payload)
   loop read: skip AkaI, skip if reply_id==0x4f; accumulate; stop at ...F7; parse reply_id@idx4
   0x45: raise code=b[8]<<7|b[7]  (check indices: after 'sec item' at idx 5,6; data idx 7,8)  0x52: return data b[7:-1]  0x44: ok
list_disks(): sysex(20,01) [update_disklist]; r=sysex(20,05); parse DISK* until F7
select_disk(h): sysex(20,02, WORD(h))
list_folder(): names=sysex(20,12) -> STRINGARRAY; files=sysex(20,22) -> (name NUL dword)*; (optionally counts 20 10 / 20 20)
enter(path): sysex(20,13, STRING("")); sysex(20,13, STRING(path with '\\'))   # root then absolute
leave(): open parent path absolute (root then parent), INFERRED (no parent op seen)
download(name): enter(folder); write(41 name 00); handshake loop per 1b
upload(file,name): enter(folder); write(40 size name 00); handshake loop per 1c
delete(name): sysex(20,29,STRING(name))   # file or folder, recursive per D doc
create_folder(n): sysex(20,16,STRING(n)) in current folder
del_folder(n): sysex(20,17,STRING(n))
```
Aksy always sets current disk then folder before get/put (M:243, aksyfs).

## 5. Uncertainties / capture needs
1. Z4 vs S56K command ids: z48/disktools.py mixes 0x5e/0x10; data/z48/disktools uses 0x20. Capture one listing from ak.Sys/Z4 to confirm `F0 47 5F 00 20 05 F7`.
2. USB read buffer sizes and short reads: C uses exact-size reads in get (X:670); need capture of header/data packet sizes (data block may be split into several USB packets - libusb returns full request length).
3. Final packets of put (1-byte 00, 5-byte, 8-byte with offset==size) order not clear; capture a small upload.
4. get_no_disks reply form (PAD BYTE). get_filenames exact byte layout (name NUL dword vs typed) - decode of NameSizeArray ambiguous; capture a listing.
5. Folder path separator, case, 8.3/12-char limit, leave-folder, root = ''; needs capture.
6. Whether update_disklist is required before get_disklist; whether 'AkaI' polling needed during put.
7. Error reply layout for the disk GET (header first word 1 = not found) and PUT (1-byte 01) - confirm.
8. Userref: confirm device echoes `00`.
9. Reply index for error code: C uses buf[7], buf[8] = data after sec,item (X:250); S uses bytes after command (S:177-181). Consistent with userref=1 byte.
