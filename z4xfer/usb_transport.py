# SPDX-License-Identifier: GPL-2.0-or-later
# Derived from aksy (Copyright (C) 2005-2007 Walco van Loon).
"""pyusb/libusb backend. On Windows the Z4 must be bound to WinUSB (Zadig)."""
import logging

from .protocol import Transport, TransportTimeout, Z4Error

log = logging.getLogger("z4xfer")
VID, PID = 0x09E8, 0x005F
EP_OUT, EP_IN = 0x02, 0x82


class UsbTransport(Transport):
    def __init__(self, vid=VID, pid=PID):
        self.vid, self.pid = vid, pid
        self.dev = None
        self._usb = None

    def open(self):
        try:
            import usb.core
            import usb.util
        except ImportError:
            raise Z4Error("pyusb is not installed. Run: pip install pyusb libusb-package")
        self._usb = usb
        backend = None
        try:
            import libusb_package
            backend = libusb_package.get_libusb1_backend()
        except ImportError:
            log.debug("libusb_package not installed; using system libusb")
        try:
            dev = usb.core.find(idVendor=self.vid, idProduct=self.pid, backend=backend)
        except usb.core.NoBackendError:
            raise Z4Error("libusb-1.0 not found. Run: pip install libusb-package")
        if dev is None:
            raise Z4Error("Akai Z4 (USB %04X:%04X) not found. Is it switched on, connected, and bound "
                          "to the WinUSB driver with Zadig? See README." % (self.vid, self.pid))
        try:
            dev.set_configuration(1)
        except usb.core.USBError as e:
            log.warning("set_configuration(1) failed (%s); continuing", e)
        try:
            usb.util.claim_interface(dev, 0)
        except usb.core.USBError as e:
            raise Z4Error("Cannot claim the Z4 USB interface (%s). Another program (ak.Sys, old akZ48USB "
                          "driver?) may be using it, or the driver is not WinUSB." % e)
        self.dev = dev
        self.write(b"\x03\x01")      # init, snooped from ak.Sys; no reply is read
        return self

    def _is_timeout(self, e):
        te = getattr(self._usb.core, "USBTimeoutError", None)
        if te is not None and isinstance(e, te):
            return True
        return getattr(e, "errno", None) in (110, 10060) or "timeout" in str(e).lower() or "timed out" in str(e).lower()

    def write(self, data):
        try:
            self.dev.write(EP_OUT, bytes(data), timeout=1000 if len(data) < 64 else 5000)
        except self._usb.core.USBError as e:
            raise Z4Error("USB write failed: %s" % e)

    def read(self, maxlen, timeout=2.0):
        try:
            return bytes(self.dev.read(EP_IN, maxlen, timeout=int(timeout * 1000)))
        except self._usb.core.USBError as e:
            if self._is_timeout(e):
                raise TransportTimeout("Sampler did not answer within %.1f s" % timeout)
            raise Z4Error("USB read failed: %s" % e)

    def close(self):
        if self.dev is not None:
            try:
                self._usb.util.release_interface(self.dev, 0)
                self._usb.util.dispose_resources(self.dev)
            except Exception as e:     # best effort on exit
                log.debug("close: %s", e)
            self.dev = None
