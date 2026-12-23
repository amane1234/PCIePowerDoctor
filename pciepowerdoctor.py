#!/usr/bin/env python3
"""PCIePowerDoctor: find PCIe devices that may keep an Intel Mac out of deep package C-states.

Read only: it runs `ioreg`, `powermetrics` with --package, and reads PCI registers with --live.
It changes nothing, and writes a file only with --plist: a new one, never over an existing one.
"""

import argparse
import json
import os
import plistlib
import re
import subprocess
import sys
from xml.sax.saxutils import escape

VERSION = "0.6.0"

# Link Control bits, as in the pci-aspm-default property (IOPCIFamily, IOPCIPrivate.h)
L0S, L1, CLKREQ = 0x1, 0x2, 0x100

# Device/port type in the PCI Express Capabilities register, bits 7:4
ROOT_PORT, SWITCH_PORT, REVERSE_BRIDGE, INTEGRATED_ENDPOINT, EVENT_COLLECTOR = 4, 6, 8, 9, 10

SUSPECT, CHECK, OK, UNKNOWN = "SUSPECT", "CHECK", "OK", "UNKNOWN"
ORDER = {SUSPECT: 0, CHECK: 1, UNKNOWN: 2, OK: 3}

CLASSES = {
    0x0106: "SATA controller", 0x0108: "NVMe SSD", 0x0200: "Ethernet", 0x0280: "Wi-Fi/network",
    0x0300: "GPU", 0x0302: "GPU", 0x0403: "audio", 0x0604: "PCI bridge", 0x0805: "SD card reader",
    0x0880: "system peripheral", 0x0C03: "USB controller", 0xFF00: "vendor specific",
}

VENDORS = {
    0x025E: "Solidigm", 0x1002: "AMD", 0x1022: "AMD", 0x106B: "Apple", 0x10DE: "NVIDIA", 0x10EC: "Realtek", 0x1179: "Toshiba",
    0x11AB: "Marvell", 0x1217: "O2 Micro", 0x126F: "Silicon Motion", 0x1344: "Micron", 0x144D: "Samsung", 0x14C3: "MediaTek",
    0x14E4: "Broadcom", 0x15B7: "SanDisk/WD", 0x168C: "Qualcomm Atheros", 0x1969: "Qualcomm Atheros", 0x17A0: "Genesys Logic",
    0x17CB: "Qualcomm", 0x197B: "JMicron", 0x1987: "Phison", 0x1B21: "ASMedia", 0x1B4B: "Marvell", 0x1C5C: "SK hynix",
    0x1CC1: "ADATA", 0x1E0F: "Kioxia", 0x2646: "Kingston", 0x8086: "Intel", 0xC0A9: "Crucial",
}

# Messages in Korean. Those not listed stay in English, as do the verdicts and the JSON report
KOREAN = {
    "SATA controller": "SATA 컨트롤러", "Ethernet": "이더넷", "Wi-Fi/network": "Wi-Fi/네트워크", "audio": "오디오",
    "PCI bridge": "PCI 브리지", "SD card reader": "SD 카드리더", "system peripheral": "시스템 장치",
    "USB controller": "USB 컨트롤러", "vendor specific": "기타 장치",
    "the port above it reports no link capabilities":
        "이 장치가 연결된 포트의 링크 정보를 읽을 수 없습니다",
    "the device does not support ASPM L1: the link stays awake unless the device is powered down":
        "장치가 ASPM L1을 지원하지 않습니다. 장치 전원이 꺼지지 않는 한 링크가 계속 깨어 있습니다",
    "the port above it does not support ASPM L1: the link stays awake unless the device is powered down":
        "장치가 연결된 포트가 ASPM L1을 지원하지 않습니다. 장치 전원이 꺼지지 않는 한 링크가 계속 깨어 있습니다",
    "both ends support ASPM L1, macOS never set it, and no driver is attached that could; the firmware may have left it off":
        "양쪽 다 ASPM L1을 지원하지만 macOS가 설정한 적이 없고, 켜 줄 드라이버도 없습니다. 바이오스가 꺼 둔 채일 수 있습니다",
    "both ends support ASPM L1, but macOS never set it: only the firmware's setting counts, which is not visible":
        "양쪽 다 ASPM L1을 지원하지만 macOS가 설정한 적이 없습니다. 바이오스 설정을 따르는데, 그 값은 볼 수 없습니다",
    "ASPM L1 is on": "ASPM L1이 켜져 있습니다",
    "both ends support ASPM L1, it is off, and no driver is attached that could turn it on":
        "양쪽 다 ASPM L1을 지원하는데 꺼져 있고, 켜 줄 드라이버도 없습니다",
    "both ends support ASPM L1, but it is off (up to macOS 14: was off at boot, its driver may have changed it)":
        "양쪽 다 ASPM L1을 지원하는데 꺼져 있습니다 (macOS 14까지는 부팅 때 값이라, 그 뒤에 드라이버가 켰을 수도 있습니다)",
    "Package C-states: %s": "패키지 C-state: %s",
    "unknown vendor": "제조사 미상",
    "NOT a complete config.plist: the Mac does not start with this file alone. Copy the entries below DeviceProperties > Add into your own config.plist.":
        "완전한 config.plist가 아닙니다. 이 파일만으로는 부팅되지 않습니다. DeviceProperties > Add 아래 항목만 원래 쓰던 config.plist에 복사하세요.",
    "cannot write the file: %s": "파일을 저장할 수 없습니다: %s",
    "%s exists already, and is left as it is": "%s 파일이 이미 있어서 건드리지 않았습니다",
    "No plist was written: there is nothing to change.": "바꿀 필요가 없어서 plist 파일을 만들지 않았습니다.",
    "No plist was written: no device was found for which pci-aspm-default could help.":
        "pci-aspm-default로 나아질 만한 장치가 없어서 plist 파일을 만들지 않았습니다.",
    "Written: %s": "파일을 만들었습니다: %s",
    "This is NOT a complete config.plist. Never put it in place of the one in your EFI: copy its entries below DeviceProperties > Add into yours.":
        "완전한 config.plist가 아니니 EFI에 있는 파일과 바꿔치기하면 안 됩니다. DeviceProperties > Add 아래 항목만 원래 파일에 복사하세요.",
    "Only the first device is on. The others start with #, which OpenCore skips: remove the # to try the next one.":
        "첫 번째 장치만 켜 두었습니다. 나머지는 앞에 #이 붙어 있어 OpenCore가 건너뜁니다. 다음 장치를 시험할 때 #을 지우세요.",
    "write the properties to try into a new plist, to copy from into the config.plist of OpenCore (default: config.plist on the desktop)":
        "시험해 볼 속성을 새 plist 파일로 저장. OpenCore의 config.plist에 복사해 넣는 용도 (기본값: 바탕화면의 config.plist)",
    "Stopped.": "중단했습니다.",
    "the device does not answer: it is probably switched off, and then it blocks nothing":
        "장치가 응답하지 않습니다. 전원이 꺼진 상태로 보이며, 그렇다면 절전을 막지 않습니다",
    "Conclusion: %s": "결론: %s",
    "Change nothing yet. Run it again with --package while the Mac is idle, to see whether these links matter at all.":
        "아직 아무것도 바꾸지 마세요. 맥을 쓰지 않을 때 --package를 붙여 다시 돌려서, 실제로 문제가 되는지부터 확인하세요.",
    "Nothing stands out. Run it with --package while the Mac is idle, to see how deep the package sleeps.":
        "눈에 띄는 문제는 없습니다. 절전이 어디까지 내려가는지 보려면 맥을 쓰지 않을 때 --package를 붙여 돌려 보세요.",
    "There is nothing to do: the package reaches the deepest states. You can ignore the links marked SUSPECT or CHECK.":
        "손댈 것이 없습니다. 가장 깊은 절전까지 잘 내려갑니다. SUSPECT나 CHECK로 나온 장치가 있어도 무시해도 됩니다.",
    "No PCIe link blocks deep idle all the time, so there is no need to change anything. C8 and deeper often need the display to be off.":
        "깊은 절전을 계속 막고 있는 PCIe 장치는 없으니 바꿀 필요가 없습니다. C8부터는 화면이 꺼져야 내려가는 경우가 많습니다.",
    "The package never slept at all: the Mac was busy, or C-states are off in the firmware setup. Settle that first, then measure again.":
        "절전에 한 번도 들어가지 않았습니다. 맥이 바쁘게 돌고 있었거나 바이오스에서 C-state가 꺼져 있을 수 있습니다. 이것부터 확인하고 다시 재 보세요.",
    "The package does not get to deep idle. Start with the first link marked SUSPECT.":
        "깊은 절전으로 내려가지 못합니다. SUSPECT로 나온 첫 번째 장치부터 손보세요.",
    "The package does not get to deep idle, and no link is an obvious cause. Try the links marked CHECK one at a time.":
        "깊은 절전으로 내려가지 못하는데, 뚜렷한 범인은 없습니다. CHECK로 나온 장치를 하나씩 시험해 보세요.",
    "The package does not get to deep idle, but the PCIe links look fine. Look at USB devices, audio, running programs, and the package C-state limit in the firmware setup.":
        "깊은 절전으로 내려가지 못하지만 PCIe 쪽은 문제가 없어 보입니다. USB 장치, 오디오, 실행 중인 프로그램, 바이오스의 패키지 C-state 제한을 확인해 보세요.",
    "No PCIe link below a root port was found.": "루트 포트에 연결된 PCIe 장치를 찾지 못했습니다.",
    "none": "없음",
    "off": "꺼짐",
    "never by macOS": "macOS가 설정한 적 없음",
    "driver: %s": "드라이버: %s",
    "ASPM: supported by device %s, by port %s; set: %s": "ASPM: 장치 지원 %s, 포트 지원 %s, 설정 상태: %s",
    "to try: pci-aspm-default = <02000000> (Data) on %s": "시험해 볼 값: pci-aspm-default = <02000000> (Data), 경로 %s",
    "Suspects: %d, to check: %d, links in total: %d.": "SUSPECT %d개, CHECK %d개, 전체 링크 %d개",
    "Turning ASPM on can hang a device or the Mac. Keep a bootable copy of your EFI and change one device at a time.":
        "ASPM을 켜면 장치나 맥이 멈출 수도 있습니다. 부팅되는 EFI를 따로 복사해 두고, 한 번에 한 장치씩만 바꿔 보세요.",
    "A suspect is a lead, not a proof: compare --package before and after a change.":
        "SUSPECT가 나왔다고 꼭 그 장치가 범인인 건 아닙니다. 바꾸기 전후의 --package 결과를 비교해 보세요.",
    "powermetrics needs administrator rights: sudo may ask for your password.":
        "powermetrics를 관리자 권한으로 실행합니다. 암호를 물어볼 수 있습니다.",
    "Measuring for %d s, leave the Mac idle...": "%d초 동안 측정합니다. 맥을 만지지 말고 그대로 두세요...",
    "error: %s": "오류: %s",
    "ioreg returned nothing: no PCI device found": "ioreg 결과가 비어 있습니다. PCI 장치를 찾지 못했습니다",
    "cannot parse the ioreg output: %s": "ioreg 결과를 해석할 수 없습니다: %s",
    "the file is no ioreg archive (ioreg -a)": "ioreg -a로 저장한 파일이 아닙니다",
    "no PCI device found (this tool needs an Intel Mac)": "PCI 장치를 찾지 못했습니다 (인텔 맥에서만 쓸 수 있습니다)",
    "cannot run %s: %s (macOS only)": "%s 명령을 실행할 수 없습니다: %s (macOS 전용)",
    "%s failed: %s": "%s 실행에 실패했습니다: %s",
    "powermetrics reported no package C-states (Intel Macs only)":
        "powermetrics 결과에 패키지 C-state가 없습니다 (인텔 맥에서만 나옵니다)",
    "must be 1 to 3600": "1부터 3600 사이여야 합니다",
    "--package and --live need this Mac and cannot be combined with --input":
        "--package와 --live는 지금 쓰는 맥에서만 되므로 --input과 함께 쓸 수 없습니다",
    "macOS publishes no link information for it": "macOS가 이 장치의 링크 정보를 알려 주지 않습니다",
    "ASPM L1 is on at the device but off at the port above it, so the link does not use it":
        "장치 쪽은 ASPM L1이 켜져 있는데 연결된 포트 쪽이 꺼져 있어서, 실제로는 쓰이지 않습니다",
    "the device is powered down right now (D3)": "지금은 장치 전원이 내려가 있습니다 (D3)",
    "both ends support ASPM L1, but it is off right now": "양쪽 다 ASPM L1을 지원하는데 지금 꺼져 있습니다",
    "ASPM L1 is on, but its substates L1.1 and L1.2 are off: the deepest C-states may be out of reach":
        "ASPM L1은 켜져 있지만 하위 상태인 L1.1과 L1.2가 꺼져 있습니다. 가장 깊은 C-state까지는 못 내려갈 수 있습니다",
    "ASPM L1 is on, but latency reporting (LTR) is off: the deepest C-states may be out of reach":
        "ASPM L1은 켜져 있지만 지연 시간 보고(LTR)가 꺼져 있습니다. 가장 깊은 C-state까지는 못 내려갈 수 있습니다",
    "ASPM L1 is on right now": "지금 ASPM L1이 켜져 있습니다",
    "something is attached to this port, but macOS does not list it: it may be hidden or have failed to start":
        "이 포트에 뭔가 연결돼 있는데 macOS 장치 목록에는 없습니다. 숨겨졌거나 초기화에 실패한 장치일 수 있습니다",
    "[read from the registers]": "[레지스터에서 읽음]",
    "PCI devices seen: %d. Those without a link of their own (ports, and devices inside of the CPU or chipset) are not listed.":
        "찾은 PCI 장치는 모두 %d개입니다. 포트나 CPU·칩셋 내장 장치처럼 자체 링크가 없는 것은 목록에서 뺐습니다.",
    "Reading PCI registers needs administrator rights: sudo may ask for your password.":
        "PCI 레지스터를 관리자 권한으로 읽습니다. 암호를 물어볼 수 있습니다.",
    "macOS refused access to the PCI registers, so --live is left out. It needs the boot-arg debug=0x100 and SIP that allows kernel debugging (bit 0x4 of csr-active-config).":
        "macOS가 PCI 레지스터 접근을 막아서 --live 없이 진행합니다. 부트 인자 debug=0x100과, 커널 디버깅을 허용하는 SIP 설정(csr-active-config의 0x4 비트)이 필요합니다.",
    "read the present state from the PCI registers (asks for your password; needs the boot-arg debug=0x100 and SIP that allows kernel debugging)":
        "PCI 레지스터에서 현재 상태를 직접 읽음 (암호 필요. 부트 인자 debug=0x100과 커널 디버깅을 허용하는 SIP 설정이 있어야 함)",
    "Find PCIe devices that may keep an Intel Mac out of deep package C-states. Changes nothing.":
        "인텔 맥이 깊은 패키지 C-state로 못 내려가게 막는 PCIe 장치를 찾습니다. 시스템 설정은 건드리지 않습니다.",
    "also measure the package C-states with powermetrics (asks for your password); leave the Mac idle meanwhile":
        "powermetrics로 패키지 C-state까지 측정 (암호 필요). 측정 중에는 맥을 만지지 마세요",
    "length of the --package measurement (default 30)": "--package 측정 시간(초), 기본값 30",
    "print the report as JSON": "결과를 JSON으로 출력 (항상 영어)",
    "read a saved `ioreg -a -r -c IOPCIDevice` instead of this Mac":
        "지금 쓰는 맥 대신 `ioreg -a -r -c IOPCIDevice` 결과를 저장한 파일을 분석",
    "language of the messages (default: that of the terminal)": "출력 언어 (기본값: 터미널 언어)",
}

language = "en"


def tr(text):
    return KOREAN.get(text, text) if language == "ko" else text


def terminal_language():
    # The first one that is set wins, as in setlocale(3)
    locale = next(filter(None, map(os.environ.get, ("LC_ALL", "LC_MESSAGES", "LANG"))), "")
    return "ko" if re.match(r"ko(?![A-Za-z])", locale) else "en"

# Run by --live as root, in a process of its own, to keep the code with these rights short. It only ever reads (method 0),
# and only the capability lists and the registers below: some devices do not like a dump of everything
READER = r"""
import ctypes, json, sys

def probe(read):
    identity = read(0)
    if identity in (0, 0xFFFFFFFF):
        return None
    found = {"id": identity}
    at = read(0x34) & 0xFC if read(4) >> 20 & 1 else 0
    for _ in range(48):
        if at < 0x40:
            break
        head = read(at)
        if head & 0xFF == 0x01:
            found["power_state"] = read(at + 4) & 3
        elif head & 0xFF == 0x10:
            found.update(link_caps=read(at + 0x0C), link_control=read(at + 0x10) & 0xFFFF,
                         device_caps2=read(at + 0x24), device_control2=read(at + 0x28) & 0xFFFF)
        at = head >> 8 & 0xFC
    at = 0x100 if "link_caps" in found else 0
    for _ in range(96):
        if at < 0x100:
            break
        head = read(at)
        if head in (0, 0xFFFFFFFF):
            break
        if head & 0xFFFF == 0x1E:
            found.update(l1ss_caps=read(at + 4), l1ss_control=read(at + 8))
        at = head >> 20 & 0xFFC
    return found

class Parameters(ctypes.Structure):
    # IOPCIDiagnosticsParameters in IOPCIPrivate.h
    _fields_ = [("options", ctypes.c_uint32), ("space", ctypes.c_uint32), ("width", ctypes.c_uint32),
                ("reserved", ctypes.c_uint32), ("value", ctypes.c_uint64), ("address", ctypes.c_uint64)]

def main():
    u32, pointer, size = ctypes.c_uint32, ctypes.c_void_p, ctypes.c_size_t
    kit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    kit.IOServiceMatching.restype, kit.IOServiceMatching.argtypes = pointer, [ctypes.c_char_p]
    kit.IOServiceGetMatchingService.restype, kit.IOServiceGetMatchingService.argtypes = u32, [u32, pointer]
    kit.IOServiceOpen.argtypes = [u32, u32, u32, ctypes.POINTER(u32)]
    kit.IOConnectCallStructMethod.argtypes = [u32, u32, pointer, size, pointer, ctypes.POINTER(size)]
    bridge, connection = kit.IOServiceGetMatchingService(0, kit.IOServiceMatching(b"IOPCIBridge")), u32()
    task = u32.in_dll(ctypes.CDLL(None), "mach_task_self_")
    if not bridge or kit.IOServiceOpen(bridge, task, 0x99000001, ctypes.byref(connection)):
        print("refused")
        return

    def reader(bus, device, function):
        def read(offset):
            asked = Parameters(space=0, width=32, address=offset | function << 16 | device << 19 | bus << 24)
            answer, length = Parameters(), size(ctypes.sizeof(Parameters))
            error = kit.IOConnectCallStructMethod(connection, 0, ctypes.byref(asked), ctypes.sizeof(asked),
                                                  ctypes.byref(answer), ctypes.byref(length))
            if error:
                sys.exit("cannot read PCI registers: 0x%x" % (error & 0xFFFFFFFF))
            return answer.value & 0xFFFFFFFF
        return read

    print(json.dumps({address: probe(reader(*map(int, address.split(":")))) for address in sys.argv[1:]}))

if __name__ == "__main__":
    main()
"""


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
        self.link_status = number(entry.get("IOPCIExpressLinkStatus"))
        self.slot_status = number(entry.get("IOPCIExpressSlotStatus"))
        self.aspm_default = number(entry.get("pci-aspm-default"))
        # Data comes from the firmware or OpenCore, and macOS then applies it to both ends. A number is from macOS itself
        self.aspm_injected = isinstance(entry.get("pci-aspm-default"), bytes)
        self.has_devices = False
        self.live = None
        self.silent = False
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
    def bus_address(self):
        """bus:device:function without the bus range that bridges add. None if it is something else."""
        match = re.match(r"\d+:\d+:\d+(?=\(|$)", self.address)
        return match and match.group()

    @property
    def is_port(self):
        """True for the upper end of a link."""
        return self.port_type in (ROOT_PORT, SWITCH_PORT) and self.pci_class == 0x0604

    @property
    def has_link(self):
        """True for the lower end of a link: not for ports and devices inside of the chipset or CPU."""
        if self.parent is None or self.port_type in (ROOT_PORT, SWITCH_PORT, REVERSE_BRIDGE, INTEGRATED_ENDPOINT, EVENT_COLLECTOR):
            return False
        # Below a port there is always a link, even if macOS publishes nothing about it
        return self.parent.is_port or (self.express is not None and bool(self.link_caps))

    @property
    def hides_device(self):
        """True for a port that has something attached, although macOS lists nothing below it."""
        if not self.is_port or self.has_devices:
            return False
        present = (self.slot_status or 0) & 1 << 6
        # Data Link Layer Link Active counts only if the port reports it
        active = (self.link_caps or 0) & 1 << 20 and (self.link_status or 0) & 1 << 13
        return bool(present or active)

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
        raise DoctorError(tr("ioreg returned nothing: no PCI device found"))
    try:
        roots = plistlib.loads(data)
    except Exception as error:
        raise DoctorError(tr("cannot parse the ioreg output: %s") % error)
    if isinstance(roots, dict):
        roots = [roots]
    if not isinstance(roots, list):
        raise DoctorError(tr("the file is no ioreg archive (ioreg -a)"))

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
            if parent is not None:
                parent.has_devices = True
        for child in entry.get("IORegistryEntryChildren", []):
            name = child.get("IOObjectClass", "?")
            if current is not parent and name != "IOPCIDevice" and not name.endswith("Client") \
                    and name not in current.drivers:
                current.drivers.append(name)
            walk(child, current)

    for root in roots:
        walk(root, None)
    if not devices:
        raise DoctorError(tr("no PCI device found (this tool needs an Intel Mac)"))
    return list(devices.values())


def diagnose(device):
    """(verdict, reason) for the link above a device."""
    supported, port = device.aspm_supported, device.parent.aspm_supported
    driver = bool(device.drivers)
    if not device.link_caps:
        return UNKNOWN, "macOS publishes no link information for it"
    if port is None:
        return UNKNOWN, "the port above it reports no link capabilities"
    if not supported & port & L1:
        if not supported & L1:
            return CHECK, "the device does not support ASPM L1: the link stays awake unless the device is powered down"
        return CHECK, "the port above it does not support ASPM L1: the link stays awake unless the device is powered down"
    # Up to macOS 14 pci-aspm-default is what the hardware had at boot. Since macOS 15 it is what macOS or a driver set
    # last, and missing when nobody did: then the setting of the firmware remains, which the registry does not show
    if device.aspm_enabled is None:
        if not driver:
            return SUSPECT, "both ends support ASPM L1, macOS never set it, and no driver is attached that could; the firmware may have left it off"
        return UNKNOWN, "both ends support ASPM L1, but macOS never set it: only the firmware's setting counts, which is not visible"
    if device.aspm_enabled & L1:
        port_enabled = device.parent.aspm_enabled
        if not device.aspm_injected and port_enabled is not None and not port_enabled & L1:
            return CHECK if driver else SUSPECT, "ASPM L1 is on at the device but off at the port above it, so the link does not use it"
        return OK, "ASPM L1 is on"
    if not driver:
        return SUSPECT, "both ends support ASPM L1, it is off, and no driver is attached that could turn it on"
    return CHECK, "both ends support ASPM L1, but it is off (up to macOS 14: was off at boot, its driver may have changed it)"


def diagnose_live(device, port):
    """Like diagnose, from the registers that READER read at both ends."""
    if device.get("power_state") == 3:
        return OK, "the device is powered down right now (D3)"
    if not device["link_caps"] & port["link_caps"] & L1 << 10:
        if not device["link_caps"] & L1 << 10:
            return CHECK, "the device does not support ASPM L1: the link stays awake unless the device is powered down"
        return CHECK, "the port above it does not support ASPM L1: the link stays awake unless the device is powered down"
    if not device["link_control"] & port["link_control"] & L1:
        return SUSPECT, "both ends support ASPM L1, but it is off right now"
    # Bits 3:2 are ASPM L1.1 and L1.2, in the capability as well as in the control register
    if device.get("l1ss_caps", 0) & port.get("l1ss_caps", 0) & 0xC \
            and not device.get("l1ss_control", 0) & port.get("l1ss_control", 0) & 0xC:
        return CHECK, "ASPM L1 is on, but its substates L1.1 and L1.2 are off: the deepest C-states may be out of reach"
    if device["device_caps2"] & port["device_caps2"] & 1 << 11 \
            and not device["device_control2"] & port["device_control2"] & 1 << 10:
        return CHECK, "ASPM L1 is on, but latency reporting (LTR) is off: the deepest C-states may be out of reach"
    return OK, "ASPM L1 is on right now"


def report(devices):
    rows = []
    for device in devices:
        if device.hides_device:
            rows.append({
                "verdict": CHECK, "reason": "something is attached to this port, but macOS does not list it: it may be hidden or have failed to start",
                "name": device.name, "id": device.pci_id, "vendor": VENDORS.get(device.vendor), "kind": device.kind, "address": device.address, "drivers": device.drivers,
                "aspm_supported": "?", "aspm_port_supported": aspm_text(device.aspm_supported), "aspm_set": aspm_text(device.aspm_enabled),
                "l1_possible": False, "live": False,
            })
        if not device.has_link:
            continue
        live = bool(device.live and device.parent.live)
        if live:
            device.link_caps, device.parent.link_caps = device.live["link_caps"], device.parent.live["link_caps"]
            device.aspm_default = device.live["link_control"] & device.parent.live["link_control"]
        if device.silent:
            verdict, reason = UNKNOWN, "the device does not answer: it is probably switched off, and then it blocks nothing"
        else:
            verdict, reason = diagnose_live(device.live, device.parent.live) if live else diagnose(device)
        row = {
            "verdict": verdict, "reason": reason, "name": device.name, "id": device.pci_id,
            "vendor": VENDORS.get(device.vendor), "kind": device.kind,
            "address": device.address, "drivers": device.drivers,
            "aspm_supported": aspm_text(device.aspm_supported),
            "aspm_port_supported": aspm_text(device.parent.aspm_supported),
            "aspm_set": aspm_text(device.aspm_enabled),
            "live": live,
            "l1_possible": bool((device.aspm_supported or 0) & (device.parent.aspm_supported or 0) & L1),
        }
        path = device.device_path()
        if path and row["l1_possible"] and verdict != OK and not device.silent:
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


def deepest_state(package):
    return max((state for state, share in package.items() if share > 0), default=0)


def conclude(rows, package):
    """What to do now, in one paragraph."""
    verdicts = [row["verdict"] for row in rows]
    if package is None:
        if SUSPECT in verdicts or CHECK in verdicts:
            return "Change nothing yet. Run it again with --package while the Mac is idle, to see whether these links matter at all."
        return "Nothing stands out. Run it with --package while the Mac is idle, to see how deep the package sleeps."
    deepest = deepest_state(package)
    if deepest >= 8:
        return "There is nothing to do: the package reaches the deepest states. You can ignore the links marked SUSPECT or CHECK."
    if deepest >= 6:
        return "No PCIe link blocks deep idle all the time, so there is no need to change anything. C8 and deeper often need the display to be off."
    if deepest == 0:
        return "The package never slept at all: the Mac was busy, or C-states are off in the firmware setup. Settle that first, then measure again."
    if SUSPECT in verdicts:
        return "The package does not get to deep idle. Start with the first link marked SUSPECT."
    if CHECK in verdicts:
        return "The package does not get to deep idle, and no link is an obvious cause. Try the links marked CHECK one at a time."
    return "The package does not get to deep idle, but the PCIe links look fine. Look at USB devices, audio, running programs, and the package C-state limit in the firmware setup."


def should_advise(package):
    """No advice to change what works."""
    return package is None or 0 < deepest_state(package) < 6


def make_plist(rows):
    """DeviceProperties for the config.plist of OpenCore, with the first device on and the others off."""
    entries = []
    for row in rows:
        # OpenCore skips keys that start with #. Such a key also names the device, as editors drop XML comments
        label = "%s: %s %s (%s) %s" % (row["verdict"], row["vendor"] or tr("unknown vendor"), tr(row["kind"]), row["id"], row["name"])
        label = re.sub(r"[\x00-\x1f]", "", label)
        entries.append("""\
			<key>%s%s</key>
			<dict>
				<key>#device</key>
				<string>%s</string>
				<key>pci-aspm-default</key>
				<data>AgAAAA==</data>
			</dict>
""" % ("#" if entries else "", row["device_path"], escape(label)))
    return """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<!-- %s -->
<dict>
	<key>DeviceProperties</key>
	<dict>
		<key>Add</key>
		<dict>
%s		</dict>
	</dict>
</dict>
</plist>
""" % (tr("NOT a complete config.plist: the Mac does not start with this file alone. Copy the entries below DeviceProperties > Add into your own config.plist."), "".join(entries))


def write_plist(text, path=None):
    """Write a new file, and return its path. Without a path: config.plist on the desktop, or config-2.plist and so on."""
    if path is None:
        # With sudo in front of this script, the desktop of root is not the one that is meant
        home = os.path.expanduser("~" + (os.environ.get("SUDO_USER", "") if os.geteuid() == 0 else ""))
        candidates = [os.path.join(home, "Desktop", "config%s.plist" % end) for end in [""] + ["-%d" % n for n in range(2, 100)]]
    else:
        candidates = [path]
    try:
        for candidate in candidates:
            try:
                with open(candidate, "x", encoding="utf-8") as file:
                    file.write(text)
                return candidate
            except FileExistsError:
                continue
    except OSError as error:
        raise DoctorError(tr("cannot write the file: %s") % error)
    raise DoctorError(tr("%s exists already, and is left as it is") % candidates[-1])


def save_plist(rows, package, path):
    """For --plist. What to tell the user about it."""
    rows = [row for row in rows if "device_path" in row]
    if not should_advise(package):
        return tr("No plist was written: there is nothing to change.")
    if not rows:
        return tr("No plist was written: no device was found for which pci-aspm-default could help.")
    lines = [tr("Written: %s") % write_plist(make_plist(rows), path),
             tr("This is NOT a complete config.plist. Never put it in place of the one in your EFI: copy its entries below DeviceProperties > Add into yours.")]
    if len(rows) > 1:
        lines.append(tr("Only the first device is on. The others start with #, which OpenCore skips: remove the # to try the next one."))
    return "\n".join(lines)


def print_report(rows, package, total):
    advise = should_advise(package)
    if not rows:
        print(tr("No PCIe link below a root port was found."))
    for row in rows:
        print("[%s] %s %s (%s)  %s  %s" % (
            row["verdict"], row["vendor"] or tr("unknown vendor"), tr(row["kind"]), row["id"], row["name"], row["address"]))
        print("    " + tr("driver: %s") % (", ".join(row["drivers"]) or tr("none")))
        print("    " + tr("ASPM: supported by device %s, by port %s; set: %s") % (
            tr(row["aspm_supported"]), tr(row["aspm_port_supported"]),
            tr({"?": "never by macOS", "none": "off"}.get(row["aspm_set"], row["aspm_set"]))))
        print("    " + tr(row["reason"]) + (" " + tr("[read from the registers]") if row["live"] else ""))
        if "device_path" in row and advise:
            print("    " + tr("to try: pci-aspm-default = <02000000> (Data) on %s") % row["device_path"])
        print()
    if package is not None:
        print(tr("Package C-states: %s") % ", ".join("C%d %.1f%%" % item for item in sorted(package.items())))
        print()
    verdicts = [row["verdict"] for row in rows]
    print(tr("Suspects: %d, to check: %d, links in total: %d.") % (verdicts.count(SUSPECT), verdicts.count(CHECK), len(rows)))
    print(tr("PCI devices seen: %d. Those without a link of their own (ports, and devices inside of the CPU or chipset) are not listed.") % total)
    print()
    print(tr("Conclusion: %s") % tr(conclude(rows, package)))
    if advise and any("device_path" in row for row in rows):
        print(tr("Turning ASPM on can hang a device or the Mac. Keep a bootable copy of your EFI and change one device at a time."))
        print(tr("A suspect is a lead, not a proof: compare --package before and after a change."))


def run(command):
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as error:
        raise DoctorError(tr("cannot run %s: %s (macOS only)") % (command[0], error))
    if result.returncode:
        raise DoctorError(tr("%s failed: %s") % (command[0], result.stderr.decode(errors="replace").strip()))
    return result.stdout


def read_live(devices):
    """Read the registers at both ends of every link, into Device.live. False if macOS does not allow it."""
    wanted = {}
    for device in devices:
        for end in (device, device.parent) if device.has_link else ():
            if end.bus_address:
                wanted[end.bus_address] = end
    if not wanted:
        return True
    command = [sys.executable, "-I", "-c", READER] + sorted(wanted)
    if os.geteuid() != 0:
        print(tr("Reading PCI registers needs administrator rights: sudo may ask for your password."), file=sys.stderr)
        command.insert(0, "sudo")
    output = run(command).decode()
    if output.strip() == "refused":
        return False
    for address, found in json.loads(output).items():
        device = wanted[address]
        device.silent = found is None
        # Bus numbers can change after the start: use nothing that belongs to another device
        if found and "link_caps" in found and device.vendor is not None and device.device is not None \
                and found["id"] == (device.device & 0xFFFF) << 16 | device.vendor & 0xFFFF:
            device.live = found
    return True


def measure_package(seconds):
    """Only powermetrics runs as root, never this script: that matters when it comes straight from the network."""
    command = ["/usr/bin/powermetrics", "--samplers", "cpu_power", "-n", "1", "-i", str(seconds * 1000)]
    if os.geteuid() != 0:
        print(tr("powermetrics needs administrator rights: sudo may ask for your password."), file=sys.stderr)
        command.insert(0, "sudo")
    print(tr("Measuring for %d s, leave the Mac idle...") % seconds, file=sys.stderr)
    package = parse_package(run(command).decode(errors="replace"))
    if package is None:
        raise DoctorError(tr("powermetrics reported no package C-states (Intel Macs only)"))
    return package


def positive(text):
    value = int(text)
    if not 1 <= value <= 3600:
        raise argparse.ArgumentTypeError(tr("must be 1 to 3600"))
    return value


def main(arguments=None):
    global language
    # The language must be known before the help texts are made: look for --lang ahead of the real parser
    words = sys.argv[1:] if arguments is None else arguments
    chosen = re.findall(r"^--lang[=\n](en|ko)$", "\n".join(words), re.MULTILINE)
    language = chosen[-1] if chosen else terminal_language()
    parser = argparse.ArgumentParser(prog="pciepowerdoctor", allow_abbrev=False, description=tr("Find PCIe devices that may keep an Intel Mac out of deep package C-states. Changes nothing."))
    parser.add_argument("--package", action="store_true", help=tr("also measure the package C-states with powermetrics (asks for your password); leave the Mac idle meanwhile"))
    parser.add_argument("--live", action="store_true", help=tr("read the present state from the PCI registers (asks for your password; needs the boot-arg debug=0x100 and SIP that allows kernel debugging)"))
    parser.add_argument("--plist", metavar="FILE", nargs="?", const="", help=tr("write the properties to try into a new plist, to copy from into the config.plist of OpenCore (default: config.plist on the desktop)"))
    parser.add_argument("--seconds", type=positive, default=30, help=tr("length of the --package measurement (default 30)"))
    parser.add_argument("--json", action="store_true", help=tr("print the report as JSON"))
    parser.add_argument("--input", metavar="FILE", help=tr("read a saved `ioreg -a -r -c IOPCIDevice` instead of this Mac"))
    parser.add_argument("--lang", choices=("en", "ko"), help=tr("language of the messages (default: that of the terminal)"))
    parser.add_argument("--version", action="version", version=VERSION)
    options = parser.parse_args(arguments)
    if options.input and (options.package or options.live):
        parser.error(tr("--package and --live need this Mac and cannot be combined with --input"))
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
        devices = parse_registry(data)
        if options.live and not read_live(devices):
            print(tr("macOS refused access to the PCI registers, so --live is left out. It needs the boot-arg debug=0x100 and SIP that allows kernel debugging (bit 0x4 of csr-active-config)."), file=sys.stderr)
        rows = report(devices)
        package = measure_package(options.seconds) if options.package else None
        saved = None if options.plist is None else save_plist(rows, package, options.plist or None)
    except DoctorError as error:
        print(tr("error: %s") % error, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n" + tr("Stopped."), file=sys.stderr)
        return 130
    if options.json:
        print(json.dumps({"version": VERSION, "devices": len(devices), "links": rows, "package_c_states": package,
                          "conclusion": conclude(rows, package)}, indent=2))
    else:
        print_report(rows, package, len(devices))
    if saved:
        print("\n" + saved, file=sys.stderr if options.json else sys.stdout)
    return 1 if any(row["verdict"] == SUSPECT for row in rows) else 0


if __name__ == "__main__":
    # Terminals that cannot show Korean: print question marks instead of failing
    sys.stdout.reconfigure(errors="replace")
    sys.exit(main())
