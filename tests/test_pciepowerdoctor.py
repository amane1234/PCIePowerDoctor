import ast
import contextlib
import io
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import pciepowerdoctor as doctor  # noqa: E402

BOTH, CLKREQ_CAP = 3 << 10, 1 << 18
_ids = iter(range(1, 1 << 30))


def data(value, size=4):
    return value.to_bytes(size, "little")


def nub(name, location, pci_id=(0x8086, 0x9D14), code=0x060400, port=4, caps=BOTH | 0x11, aspm=2, children=(), **extra):
    entry = {
        "IOObjectClass": "IOPCIDevice", "IORegistryEntryName": name, "IORegistryEntryLocation": location,
        "IORegistryEntryID": next(_ids), "pcidebug": "0:%s" % location, "vendor-id": data(pci_id[0]),
        "device-id": data(pci_id[1]), "class-code": data(code), "IORegistryEntryChildren": list(children),
    }
    for key, value in (("IOPCIExpressCapabilities", None if port is None else port << 4 | 2),
                       ("IOPCIExpressLinkCapabilities", caps), ("pci-aspm-default", aspm)):
        if value is not None:
            entry[key] = value
    entry.update(extra)
    return entry


def driver(name, *children):
    return {"IOObjectClass": name, "IORegistryEntryName": name, "IORegistryEntryID": next(_ids),
            "IORegistryEntryChildren": list(children)}


def port(location, *devices, **options):
    return nub("RP", location, children=[driver("IOPCI2PCIBridge", *devices)], **options)


def card_reader(**options):
    options = {"aspm": 0, "port": 0, **options}
    return nub("RTSX", "0", (0x10EC, 0x525A), 0xFF0000, **options)


def rows(*roots):
    return doctor.report(doctor.parse_registry(plistlib.dumps(list(roots))))


class Registry(unittest.TestCase):
    def test_driverless_card_reader(self):
        row, = rows(port("1D,4", card_reader()))
        self.assertEqual(row["verdict"], doctor.SUSPECT)
        self.assertEqual(row["id"], "pci10ec,525a")
        self.assertEqual(row["drivers"], [])
        self.assertEqual(row["device_path"], "PciRoot(0x0)/Pci(0x1D,0x4)/Pci(0x0,0x0)")

    def test_driver(self):
        row, = rows(port("1D", card_reader(children=[driver("Sinetek")])))
        self.assertEqual((row["verdict"], row["drivers"]), (doctor.CHECK, ["Sinetek"]))
        # A program that has the device open is no driver
        row, = rows(port("1D", card_reader(children=[driver("IOPCIDeviceUserClient")])))
        self.assertEqual(row["verdict"], doctor.SUSPECT)

    def test_aspm_on(self):
        for value in (2, 3, 0x102, data(2), data(0x103)):
            row, = rows(port("1D", card_reader(aspm=value)))
            self.assertEqual(row["verdict"], doctor.OK)
            self.assertNotIn("device_path", row)
        # L0s or CLKREQ alone do not allow deep states
        for value in (1, 0x100, data(0x101)):
            row, = rows(port("1D", card_reader(aspm=value)))
            self.assertEqual(row["verdict"], doctor.SUSPECT)

    def test_no_support(self):
        row, = rows(port("1D", card_reader(caps=1 << 10 | 0x11)))
        self.assertEqual(row["verdict"], doctor.CHECK)
        self.assertIn("the device does not", row["reason"])
        self.assertNotIn("device_path", row)
        row, = rows(port("1D", card_reader(), caps=0x11))
        self.assertIn("the port above it does not", row["reason"])

    def test_missing_values(self):
        # Since macOS 15 the property is missing until macOS or a driver sets ASPM
        row, = rows(port("1D", card_reader(aspm=None), aspm=None))
        self.assertEqual(row["verdict"], doctor.SUSPECT)
        self.assertIn("never set", row["reason"])
        self.assertIn("device_path", row)
        row, = rows(port("1D", card_reader(aspm=None, children=[driver("D")])))
        self.assertEqual(row["verdict"], doctor.UNKNOWN)
        row, = rows(port("1D", card_reader(), caps=None))
        self.assertEqual(row["verdict"], doctor.UNKNOWN)

    def test_no_link(self):
        # Integrated devices, legacy PCI, an empty root port, and an integrated endpoint below a bridge
        self.assertEqual(rows(nub("IGPU", "2", code=0x030000, port=9, caps=None),
                              nub("SMBUS", "1F,4", code=0x0C0500, port=None, caps=None), port("1C"),
                              port("1D", card_reader(port=None, caps=None))), [])

    def test_nested_and_listed_twice(self):
        reader = card_reader()
        switch = nub("SW", "0", port=5, children=[driver("IOPCI2PCIBridge", nub(
            "DP", "3", port=6, children=[driver("IOPCI2PCIBridge", reader)]))])
        root = port("1C,2", switch)
        inner = switch["IORegistryEntryChildren"][0]["IORegistryEntryChildren"][0]
        expected = "PciRoot(0x0)/Pci(0x1C,0x2)/Pci(0x0,0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)"
        for roots in ((root,), (root, switch, inner, reader), (reader, inner, switch, root)):
            found = rows(*roots)
            self.assertEqual(len(found), 3)
            self.assertEqual((found[0]["verdict"], found[0]["device_path"]), (doctor.SUSPECT, expected))

    def test_whole_registry(self):
        tree = {"IOObjectClass": "IORegistryEntry", "IORegistryEntryName": "Root",
                "IORegistryEntryChildren": [driver("AppleACPIPCI", port("1D", card_reader()))]}
        row, = doctor.report(doctor.parse_registry(plistlib.dumps(tree)))
        self.assertEqual(row["verdict"], doctor.SUSPECT)

    def test_strange_location(self):
        self.assertNotIn("device_path", rows(port("pci-bridge", card_reader()))[0])

    def test_suspects_first(self):
        found = rows(port("1B", card_reader(aspm=2)), port("1C", card_reader(children=[driver("D")])), port("1D", card_reader()))
        self.assertEqual([row["verdict"] for row in found], [doctor.SUSPECT, doctor.CHECK, doctor.OK])

    def test_control_characters(self):
        raw = plistlib.dumps([port("1D", card_reader(note="@@"))]).replace(b"@@", b"\x01\x1b")
        self.assertEqual(len(doctor.report(doctor.parse_registry(raw))), 1)

    def test_bad_input(self):
        for raw in (b"", b"\n", b"garbage", plistlib.dumps([]), plistlib.dumps("text"), plistlib.dumps([driver("X")])):
            with self.assertRaises(doctor.DoctorError):
                doctor.parse_registry(raw)


class Package(unittest.TestCase):
    TEXT = ("**** Processor usage ****\n\nPackage 0 C-state residency: 90.10% (C2: 3.10% C3: 87.00% C6: 0.00% C7: 0.00% "
            "C8: 0.00% C9: 0.00% C10: 0.00% )\nCore 0 C-state residency: 99.00% (C3: 0.00% C6: 1.00% C7: 98.00% )\n")

    def test_blocked(self):
        states = doctor.parse_package(self.TEXT)
        self.assertEqual(states, {2: 3.1, 3: 87.0, 6: 0, 7: 0, 8: 0, 9: 0, 10: 0})
        self.assertIn("never went below C3", doctor.package_text(states))

    def test_deep(self):
        self.assertIn("reached C8", doctor.package_text({3: 1.0, 8: 60.0, 10: 0}))

    def test_other_output(self):
        self.assertIsNone(doctor.parse_package("CPU Power: 20 mW\n"))

    def test_only_powermetrics_is_root(self):
        for user, first in ((501, "sudo"), (0, "/usr/bin/powermetrics")):
            with mock.patch.object(doctor.os, "geteuid", return_value=user), \
                    mock.patch.object(doctor, "run", return_value=self.TEXT.encode()) as run, \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(doctor.measure_package(30)[3], 87.0)
            command = run.call_args[0][0]
            self.assertEqual(command[0], first)
            self.assertIn("30000", command)


class Program(unittest.TestCase):
    def test_piped(self):
        """curl ... | python3 -"""
        with open(doctor.__file__, "rb") as file:
            source = file.read()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "ioreg.plist")
            with open(path, "wb") as file:
                plistlib.dump([port("1D", card_reader())], file)
            result = subprocess.run([sys.executable, "-", "--input", path], input=source, stdout=subprocess.PIPE)
            self.assertEqual(result.returncode, 1)
            self.assertIn(b"[SUSPECT]", result.stdout)
            # A download cut off anywhere must not run half of the program
            for size in range(0, len(source) - 20, 997):
                result = subprocess.run([sys.executable, "-", "--input", path], input=source[:size],
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self.assertEqual(result.stdout, b"")

    def main(self, raw, *arguments):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "ioreg.plist")
            with open(path, "wb") as file:
                file.write(raw)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = doctor.main(["--input", path, "--lang", "en", *arguments])
            return code, out.getvalue(), err.getvalue()

    def test_exit_codes(self):
        code, out, _ = self.main(plistlib.dumps([port("1D", card_reader())]))
        self.assertEqual(code, 1)
        self.assertIn("[SUSPECT]", out)
        self.assertIn("Suspects: 1,", out)
        self.assertIn("set: off", out)
        self.assertEqual(self.main(plistlib.dumps([port("1D", card_reader(aspm=2))]))[0], 0)
        code, out, err = self.main(b"garbage")
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith("error: "))

    def test_korean(self):
        raw = plistlib.dumps([port("1D", card_reader())])
        code, out, _ = self.main(raw, "--lang", "ko")
        self.assertEqual(code, 1)
        self.assertIn("[SUSPECT]", out)
        self.assertIn("드라이버: 없음", out)
        self.assertIn("설정 상태: 꺼짐", out)
        self.assertIn("SUSPECT 1개", out)
        self.assertTrue(self.main(b"garbage", "--lang=ko")[2].startswith("오류: "))
        # Programs read the JSON: it does not depend on the language
        self.assertEqual(self.main(raw, "--json", "--lang", "ko"), self.main(raw, "--json"))

    def test_json(self):
        code, out, _ = self.main(plistlib.dumps([port("1D", card_reader())]), "--json")
        report = json.loads(out)
        self.assertEqual((code, len(report["links"]), report["package_c_states"]), (1, 1, None))


class Language(unittest.TestCase):
    def tearDown(self):
        doctor.language = "en"

    def test_terminal_language(self):
        for environment, expected in (
                ({"LANG": "ko_KR.UTF-8"}, "ko"), ({"LANG": "ko"}, "ko"), ({"LANG": "en_US.UTF-8"}, "en"), ({}, "en"),
                ({"LANG": "kok_IN"}, "en"), ({"LC_ALL": "C", "LANG": "ko_KR.UTF-8"}, "en"),
                ({"LC_ALL": "", "LANG": "ko_KR.UTF-8"}, "ko"), ({"LC_MESSAGES": "ko_KR.UTF-8", "LANG": "en_US"}, "ko")):
            with mock.patch.dict(os.environ, environment, clear=True):
                self.assertEqual(doctor.terminal_language(), expected, environment)

    def test_every_message_is_translated(self):
        with open(doctor.__file__, encoding="utf-8") as file:
            tree = ast.parse(file.read())
        messages = set(doctor.CLASSES.values()) - {"NVMe SSD", "GPU"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "tr" and isinstance(node.args[0], ast.Constant):
                messages.add(node.args[0].value)
            if isinstance(node, ast.FunctionDef) and node.name == "diagnose":
                messages |= {inner.value.elts[1].value for inner in ast.walk(node) if isinstance(inner, ast.Return)}
        # Chosen by a table in print_report
        messages |= {"never by macOS", "off"}
        self.assertEqual(messages, set(doctor.KOREAN))

    def test_same_placeholders(self):
        for english, korean in doctor.KOREAN.items():
            self.assertEqual(re.findall(r"%[sd]", english), re.findall(r"%[sd]", korean), english)


if __name__ == "__main__":
    unittest.main()
