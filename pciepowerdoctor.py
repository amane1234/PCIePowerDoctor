#!/usr/bin/env python3
"""PCIePowerDoctor: find PCIe devices that may keep an Intel Mac out of deep package C-states.

Read only: it runs `ioreg` (and `powermetrics` with --package), and changes nothing.
"""

import argparse
import json
import os
import plistlib
import re
import subprocess
import sys

VERSION = "0.2.0"

# Link Control bits, as in the pci-aspm-default property (IOPCIFamily, IOPCIPrivate.h)
L0S, L1, CLKREQ = 0x1, 0x2, 0x100

# Device/port type in the PCI Express Capabilities register, bits 7:4
ROOT_PORT, INTEGRATED_ENDPOINT, EVENT_COLLECTOR = 4, 9, 10

SUSPECT, CHECK, OK, UNKNOWN = "SUSPECT", "CHECK", "OK", "UNKNOWN"
ORDER = {SUSPECT: 0, CHECK: 1, UNKNOWN: 2, OK: 3}

CLASSES = {
    0x0106: "SATA controller", 0x0108: "NVMe SSD", 0x0200: "Ethernet", 0x0280: "Wi-Fi/network",
    0x0300: "GPU", 0x0302: "GPU", 0x0403: "audio", 0x0604: "PCI bridge", 0x0805: "SD card reader",
    0x0880: "system peripheral", 0x0C03: "USB controller", 0xFF00: "vendor specific",
}


class DoctorError(Exception):
    pass


def number(value):
    """An IORegistry value (Number, or little-endian Data) as an int, None if it is missing or something else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, bytes) and 0 < len(value) <= 8:
        return int.from_bytes(value, "little")
    return None


def aspm_text(bits):
    if bits is None:
        return "?"
    return "+".join(name for bit, name in ((L0S, "L0s"), (L1, "L1")) if bits & bit) or "none"


class Device:
    """One IOPCIDevice of the registry."""

    def __init__(self, entry, parent):
        self.parent = parent
        self.name = entry.get("IORegistryEntryName", "?")
        self.location = entry.get("IORegistryEntryLocation", "")
        self.address = entry.get("pcidebug", "")
        self.vendor = number(entry.get("vendor-id"))
        self.device = number(entry.get("device-id"))
        code = number(entry.get("class-code"))
        self.pci_class = None if code is None else (code >> 8) & 0xFFFF
        self.express = number(entry.get("IOPCIExpressCapabilities"))
        self.link_caps = number(entry.get("IOPCIExpressLinkCapabilities"))
        self.aspm_default = number(entry.get("pci-aspm-default"))
        self.drivers = []

    @property
    def pci_id(self):
        if self.vendor is None or self.device is None:
            return "?"
        return "pci%x,%x" % (self.vendor & 0xFFFF, self.device & 0xFFFF)

    @property
    def kind(self):
        return CLASSES.get(self.pci_class, "class %s" % ("?" if self.pci_class is None else "%04x" % self.pci_class))

    @property
    def port_type(self):
        return None if self.express is None else (self.express >> 4) & 0xF

    @property
    def aspm_supported(self):
        return None if self.link_caps is None else (self.link_caps >> 10) & 0x3

    @property
    def aspm_enabled(self):
        return None if self.aspm_default is None else self.aspm_default & 0x3

    @property
    def has_link(self):
        """True for the lower end of a link: not for root ports and devices inside of the chipset or CPU."""
        return (self.parent is not None and self.express is not None and bool(self.link_caps)
                and self.port_type not in (ROOT_PORT, INTEGRATED_ENDPOINT, EVENT_COLLECTOR))

    def device_path(self):
        """EFI device path for OpenCore DeviceProperties. None if a location is not device[,function] in hex."""
        parts, device = [], self
        while device is not None:
            match = re.fullmatch(r"([0-9A-Fa-f]{1,2})(?:,([0-9A-Fa-f]))?", device.location)
            if not match:
                return None
            parts.append("Pci(0x%X,0x%X)" % (int(match.group(1), 16), int(match.group(2) or "0", 16)))
            device = device.parent
        return "/".join(["PciRoot(0x0)"] + parts[::-1])


def parse_registry(data):
    """The devices in the output of `ioreg -a`."""
    # ioreg does not escape control characters, which XML forbids
    data = re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"", data)
    if not data.strip():
        raise DoctorError("ioreg returned nothing: no PCI device found")
    try:
        roots = plistlib.loads(data)
    except Exception as error:
        raise DoctorError("cannot parse the ioreg output: %s" % error)
    if isinstance(roots, dict):
        roots = [roots]
    if not isinstance(roots, list):
        raise DoctorError("the file is no ioreg archive (ioreg -a)")

    devices = {}

    def walk(entry, parent):
        current = parent
        # IOPCIDevice or a subclass of it: only PCI nubs have these two properties together
        if entry.get("IOObjectClass") == "IOPCIDevice" or ("vendor-id" in entry and "pcidebug" in entry):
            key = entry.get("IORegistryEntryID", id(entry))
            current = devices.get(key)
            if current is None:
                current = devices[key] = Device(entry, parent)
            elif current.parent is None:
                # ioreg -r may list a nested device a second time as a root of its own, without its parent
                current.parent = parent
        for child in entry.get("IORegistryEntryChildren", []):
            name = child.get("IOObjectClass", "?")
            if current is not parent and name != "IOPCIDevice" and not name.endswith("Client") \
                    and name not in current.drivers:
                current.drivers.append(name)
            walk(child, current)

    for root in roots:
        walk(root, None)
    if not devices:
        raise DoctorError("no PCI device found (this tool needs an Intel Mac)")
    return list(devices.values())


def diagnose(device):
    """(verdict, reason) for the link above a device."""
    supported, port = device.aspm_supported, device.parent.aspm_supported
    driver = bool(device.drivers)
    if port is None:
        return UNKNOWN, "the port above it reports no link capabilities"
    if not supported & port & L1:
        side = "the device" if not supported & L1 else "the port above it"
        return CHECK, "%s does not support ASPM L1: the link stays awake unless the device is powered down" % side
    # Up to macOS 14 pci-aspm-default is what the hardware had at boot. Since macOS 15 it is what macOS or a driver set
    # last, and missing when nobody did: then the setting of the firmware remains, which the registry does not show
    if device.aspm_enabled is None:
        if not driver:
            return SUSPECT, "both ends support ASPM L1, macOS never set it, and no driver is attached that could; the firmware may have left it off"
        return UNKNOWN, "both ends support ASPM L1, but macOS never set it: only the firmware's setting counts, which is not visible"
    if device.aspm_enabled & L1:
        return OK, "ASPM L1 is on"
    if not driver:
        return SUSPECT, "both ends support ASPM L1, it is off, and no driver is attached that could turn it on"
    return CHECK, "both ends support ASPM L1, but it is off (up to macOS 14: was off at boot, its driver may have changed it)"


def report(devices):
    rows = []
    for device in devices:
        if not device.has_link:
            continue
        verdict, reason = diagnose(device)
        row = {
            "verdict": verdict, "reason": reason, "name": device.name, "id": device.pci_id, "kind": device.kind,
            "address": device.address, "drivers": device.drivers,
            "aspm_supported": aspm_text(device.aspm_supported),
            "aspm_port_supported": aspm_text(device.parent.aspm_supported),
            "aspm_set": aspm_text(device.aspm_enabled),
            "l1_possible": bool((device.aspm_supported or 0) & (device.parent.aspm_supported or 0) & L1),
        }
        path = device.device_path()
        if path and row["l1_possible"] and verdict != OK:
            row["device_path"] = path
        rows.append(row)
    rows.sort(key=lambda row: (ORDER[row["verdict"]], bool(row["drivers"]), row["address"]))
    return rows


def parse_package(text):
    """Package C-state residency in percent from `powermetrics --samplers cpu_power`, e.g. {2: 8.2, 3: 90.1}."""
    match = re.search(r"Package \d+ C-state residency:[^(\n]*\(([^)]*)\)", text)
    if not match:
        return None
    return {int(state): float(share) for state, share in re.findall(r"C(\d+):\s*([\d.]+)%", match.group(1))}


def package_text(states):
    deepest = max((state for state, share in states.items() if share > 0), default=0)
    line = "Package C-states: " + ", ".join("C%d %.1f%%" % item for item in sorted(states.items()))
    if deepest >= 6:
        return line + "\nThe package reached C%d, so nothing blocks deep idle all the time." % deepest
    return line + ("\nThe package never went below %s. If the Mac was idle, something keeps it awake; "
                   "a PCIe link is one possible cause." % ("C%d" % deepest if deepest else "C0"))


def print_report(rows, package):
    if not rows:
        print("No PCIe link below a root port was found.")
    for row in rows:
        print("[%s] %s  %s  %s  %s" % (row["verdict"], row["address"] or "?", row["id"], row["kind"], row["name"]))
        print("    driver: %s" % (", ".join(row["drivers"]) or "none"))
        print("    ASPM: supported by device %s, by port %s; set: %s" % (
            row["aspm_supported"], row["aspm_port_supported"], row["aspm_set"] if row["aspm_set"] != "?" else "never by macOS"))
        print("    %s" % row["reason"])
        if "device_path" in row:
            print("    to try: pci-aspm-default = <02000000> (Data) on %s" % row["device_path"])
        print()
    if package is not None:
        print(package_text(package))
        print()
    suspects = sum(row["verdict"] == SUSPECT for row in rows)
    print("%d suspect%s, %d to check, %d link%s in total." % (
        suspects, "" if suspects == 1 else "s", sum(row["verdict"] == CHECK for row in rows),
        len(rows), "" if len(rows) == 1 else "s"))
    if any("device_path" in row for row in rows):
        print("Turning ASPM on can hang a device or the Mac. Keep a bootable copy of your EFI and change one device at a time.")
    print("A suspect is a lead, not a proof: compare --package before and after a change.")


def run(command):
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as error:
        raise DoctorError("cannot run %s: %s (macOS only)" % (command[0], error))
    if result.returncode:
        raise DoctorError("%s failed: %s" % (command[0], result.stderr.decode(errors="replace").strip()))
    return result.stdout


def measure_package(seconds):
    """Only powermetrics runs as root, never this script: that matters when it comes straight from the network."""
    command = ["/usr/bin/powermetrics", "--samplers", "cpu_power", "-n", "1", "-i", str(seconds * 1000)]
    if os.geteuid() != 0:
        print("powermetrics needs administrator rights: sudo may ask for your password.", file=sys.stderr)
        command.insert(0, "sudo")
    print("Measuring for %d s, leave the Mac idle..." % seconds, file=sys.stderr)
    package = parse_package(run(command).decode(errors="replace"))
    if package is None:
        raise DoctorError("powermetrics reported no package C-states (Intel Macs only)")
    return package


def positive(text):
    value = int(text)
    if not 1 <= value <= 3600:
        raise argparse.ArgumentTypeError("must be 1 to 3600")
    return value


def main(arguments=None):
    parser = argparse.ArgumentParser(prog="pciepowerdoctor", description="Find PCIe devices that may keep an Intel Mac out of deep package C-states. Changes nothing.")
    parser.add_argument("--package", action="store_true", help="also measure the package C-states with powermetrics (asks for your password); leave the Mac idle meanwhile")
    parser.add_argument("--seconds", type=positive, default=30, help="length of the --package measurement (default 30)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--input", metavar="FILE", help="read a saved `ioreg -a -r -c IOPCIDevice` instead of this Mac")
    parser.add_argument("--version", action="version", version=VERSION)
    options = parser.parse_args(arguments)
    if options.input and options.package:
        parser.error("--package measures this Mac and cannot be combined with --input")
    try:
        if options.input:
            try:
                with open(options.input, "rb") as file:
                    data = file.read()
            except OSError as error:
                raise DoctorError(str(error))
        else:
            # Without -l only the PCI devices come with properties: no serial numbers of disks and the like
            data = run(["ioreg", "-a", "-r", "-c", "IOPCIDevice"])
        rows = report(parse_registry(data))
        package = measure_package(options.seconds) if options.package else None
    except DoctorError as error:
        print("error: %s" % error, file=sys.stderr)
        return 2
    if options.json:
        print(json.dumps({"version": VERSION, "links": rows, "package_c_states": package}, indent=2))
    else:
        print_report(rows, package)
    return 1 if any(row["verdict"] == SUSPECT for row in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
