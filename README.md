# z4xfer - browse an Akai Z4 sampler's disks from Windows 10

Lets you see the disks and folders on a Z4 over USB and copy files to and from
your PC (drag and drop, or the Copy buttons).

## IMPORTANT: Only tested briefly on one machine. Use at own risk. Written by Claude.

This program was written from a protocol description derived from the open
source project **aksy** by Walco van Loon, and tested only against a software
simulator. **It has never talked to a real Z4.** Some details were guessed
(exact file-list format, the final handshake of an upload, whether an existing
file can be overwritten, folder name rules). The program logs raw replies and
tries to tolerate variations, but it may fail or misbehave.

Risks: an upload might hang the sampler's USB (power-cycle it), or leave a
partial file; deleting is permanent. **Back up your disks first and try with
unimportant files.** The program never overwrites a file on either side
without asking you.

## Setup (Windows 10, 64-bit)

1. Install Python 3.10+ from python.org (tick "Add python.exe to PATH").
2. Open Command Prompt and run:
   `pip install pyusb libusb-package tkinterdnd2`
   (tkinterdnd2 is optional; without it you use the Copy buttons.)
3. Remove the old Akai driver: Device Manager > Sound/Universal Serial Bus
   devices > the Z4 / "akZ48USB" entry > Uninstall device, tick "Delete the
   driver software", and unplug/replug. Close ak.Sys and any other Akai software.
4. Download Zadig (zadig.akeo.ie). Switch the Z4 on, connect USB. In Zadig:
   Options > List All Devices, choose the Z4 (USB ID 09E8 005F), pick the
   **WinUSB** driver, click Replace Driver.
5. Unzip this folder, click Start Z4 Transfer.bat then click "Connect to Z4".

To go back to ak.Sys later, reinstall the Akai driver over WinUSB in Device Manager.

## Using it

- Window: PC folder on the left, sampler on the right (double-click a disk or
  folder to enter, `[..]` to go up). Select files and press **Copy ->**
  (PC to sampler) or **<- Copy** (sampler to PC), or drag and drop (drop files
  onto the sampler pane; drag from the sampler pane to the PC pane).
- Names on the sampler must be plain ASCII (no `\ / :`).
- Command line (sampler paths are `DISK:/folder/file`; `#3:` selects disk by number):

      python -m z4xfer ls
      python -m z4xfer ls HD0:/SAMPLES
      python -m z4xfer get HD0:/SAMPLES/KICK.wav C:\temp\
      python -m z4xfer put C:\temp\KICK.wav HD0:/SAMPLES
      python -m z4xfer mkdir HD0:/NEWFOLDER
      python -m z4xfer rm HD0:/SAMPLES/KICK.wav        (asks first; --yes skips)

## Debug log - please send it back

Run with `--debug` to record every byte sent/received:

    python -m z4xfer --debug z4log.txt           (window)
    python -m z4xfer --debug z4log.txt ls

If anything fails or works, send `z4log.txt` (and what you clicked / what the
error said) to the person who gave you this tool, or attach it to an issue.
The log contains file and disk names but nothing else personal. Even a log of a
successful listing helps confirm the guessed formats and lets the code be fixed.

## Try without hardware

`python -m z4xfer --sim ls` uses a built-in fake Z4. Tests: `python -I -m unittest`.

## License

GPL-2.0-or-later. Protocol knowledge derived from aksy, (C) 2005-2007 Walco van
Loon (see NOTICE-aksy.txt).
