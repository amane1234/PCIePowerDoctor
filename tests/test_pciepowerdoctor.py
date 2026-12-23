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
        behind_old_bridge = nub("OLD", "0", port=7, children=[driver("IOPCI2PCIBridge", card_reader(port=None, caps=None))])
        self.assertEqual([row["name"] for row in rows(port("1D", behind_old_bridge))], ["OLD"])
        self.assertEqual(rows(nub("IGPU", "2", code=0x030000, port=9, caps=None),
                              nub("SMBUS", "1F,4", code=0x0C0500, port=None, caps=None), port("1C")), [])

    def test_nothing_published(self):
        row, = rows(port("1D", card_reader(port=None, caps=None)))
        self.assertEqual(row["verdict"], doctor.UNKNOWN)
        self.assertIn("no link information", row["reason"])

    def test_port_off(self):
        row, = rows(port("1D", card_reader(aspm=2), aspm=0))
        self.assertEqual(row["verdict"], doctor.SUSPECT)
        self.assertIn("off at the port", row["reason"])
        row, = rows(port("1D", card_reader(aspm=2, children=[driver("D")]), aspm=0))
        self.assertEqual(row["verdict"], doctor.CHECK)
        # Injected by OpenCore: macOS set both ends, but up to macOS 14 the port still shows its value at boot
        row, = rows(port("1D", card_reader(aspm=data(2)), aspm=0))
        self.assertEqual(row["verdict"], doctor.OK)

    def test_hidden_device(self):
        for extra in ({"IOPCIExpressSlotStatus": 1 << 6}, {"IOPCIExpressLinkStatus": 1 << 13, "caps": BOTH | 1 << 20}):
            row, = rows(port("1D", **extra))
            self.assertEqual(row["verdict"], doctor.CHECK)
            self.assertIn("does not list it", row["reason"])
            self.assertEqual(len(rows(port("1D", card_reader(), **extra))), 1)
        self.assertEqual(rows(port("1D", IOPCIExpressSlotStatus=0, IOPCIExpressLinkStatus=1 << 13)), [])

    def test_nested_and_listed_twice(self):
        reader = card_reader()
        switch = nub("SW", "0", port=5, children=[driver("IOPCI2PCIBridge", nub(
            "DP", "3", port=6, children=[driver("IOPCI2PCIBridge", reader)]))])
        root = port("1C,2", switch)
        inner = switch["IORegistryEntryChildren"][0]["IORegistryEntryChildren"][0]
        expected = "PciRoot(0x0)/Pci(0x1C,0x2)/Pci(0x0,0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)"
        for roots in ((root,), (root, switch, inner, reader), (reader, inner, switch, root)):
            found = rows(*roots)
            # The port at the bottom of the switch has no link of its own to the top
            self.assertEqual([row["name"] for row in found], ["RTSX", "SW"])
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


def config_space(device_id, link_control, link_caps=BOTH, port_type=0, power=0, l1ss=None, ltr=None):
    """Registers of a device, as {offset: value}: power management at 0x40, PCI Express at 0x70."""
    space = {0: device_id, 4: 1 << 20, 0x34: 0x40, 0x40: 0x7001, 0x44: power, 0x70: port_type << 20 | 0x10, 0x7C: link_caps,
             0x80: 0x1011 << 16 | link_control, 0x94: 0, 0x98: 0, 0x100: 0x14810001, 0x148: 0x1E}
    if ltr is not None:
        space.update({0x94: 1 << 11, 0x98: ltr << 10})
    if l1ss is not None:
        space.update({0x14C: 0x1F, 0x150: l1ss})
    return space


class Live(unittest.TestCase):
    PORT, READER = 0x9D148086, 0x525A10EC

    def rows(self, device, above, **options):
        reader = card_reader(pcidebug="2:0:0", **options)
        devices = doctor.parse_registry(plistlib.dumps([port("1D", reader, pcidebug="0:29:0(2:2)")]))
        helper = {"__name__": "helper"}
        exec(doctor.READER, helper)
        spaces = {"2:0:0": device, "0:29:0": above}

        def run(command):
            self.assertEqual(command[0], "sudo")
            self.assertEqual(command[-2:], ["0:29:0", "2:0:0"])
            return json.dumps({address: helper["probe"](lambda offset: spaces[address].get(offset, 0))
                               for address in command[-2:]}).encode()

        with mock.patch.object(doctor, "run", side_effect=run), mock.patch.object(doctor.os, "geteuid", return_value=501), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(doctor.read_live(devices))
        return doctor.report(devices)

    def test_structure(self):
        helper = {"__name__": "helper"}
        exec(doctor.READER, helper)
        self.assertEqual(helper["ctypes"].sizeof(helper["Parameters"]), 32)
        self.assertEqual(helper["Parameters"].value.offset, 16)

    def test_off(self):
        # The registry says that L1 is on, the registers know better. Off at one end is off
        for device, above in ((0, 2), (2, 0), (1, 1)):
            row, = self.rows(config_space(self.READER, device), config_space(self.PORT, above), aspm=2, children=[driver("D")])
            self.assertEqual((row["verdict"], row["live"]), (doctor.SUSPECT, True))
            self.assertIn("device_path", row)

    def test_on(self):
        row, = self.rows(config_space(self.READER, 0x142), config_space(self.PORT, 0x42), aspm=0)
        self.assertEqual((row["verdict"], row["aspm_set"]), (doctor.OK, "L1"))

    def test_details(self):
        for options, word in (({"l1ss": 0}, "L1.1"), ({"l1ss": 3}, "L1.1"), ({"ltr": 0}, "LTR"), ({"l1ss": 0xF, "ltr": 1}, None)):
            row, = self.rows(config_space(self.READER, 2, **options), config_space(self.PORT, 2, **options))
            self.assertEqual(row["verdict"], doctor.CHECK if word else doctor.OK)
            self.assertIn(word or "right now", row["reason"])

    def test_powered_down(self):
        for caps in (BOTH, 0x11):
            row, = self.rows(config_space(self.READER, 0, link_caps=caps, power=3), config_space(self.PORT, 0))
            self.assertEqual(row["verdict"], doctor.OK)
        row, = self.rows({0: 0xFFFFFFFF}, config_space(self.PORT, 2))
        self.assertEqual((row["verdict"], row["live"]), (doctor.UNKNOWN, False))
        self.assertNotIn("device_path", row)

    def test_other_device(self):
        # Another device at this address: the registry decides
        row, = self.rows(config_space(0x12348086, 2), config_space(self.PORT, 2))
        self.assertEqual((row["verdict"], row["live"]), (doctor.SUSPECT, False))

    def test_endless_lists(self):
        space = config_space(self.READER, 2)
        space.update({0x70: 0x4010, 0x148: 0x10000001})
        row, = self.rows(space, config_space(self.PORT, 2))
        self.assertEqual(row["verdict"], doctor.OK)

    def test_refused(self):
        devices = doctor.parse_registry(plistlib.dumps([port("1D", card_reader(pcidebug="2:0:0"), pcidebug="0:29:0(2:2)")]))
        with mock.patch.object(doctor, "run", return_value=b"refused\n"), contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(doctor.read_live(devices))


class Package(unittest.TestCase):
    TEXT = ("**** Processor usage ****\n\nPackage 0 C-state residency: 90.10% (C2: 3.10% C3: 87.00% C6: 0.00% C7: 0.00% "
            "C8: 0.00% C9: 0.00% C10: 0.00% )\nCore 0 C-state residency: 99.00% (C3: 0.00% C6: 1.00% C7: 98.00% )\n")

    def test_blocked(self):
        states = doctor.parse_package(self.TEXT)
        self.assertEqual(states, {2: 3.1, 3: 87.0, 6: 0, 7: 0, 8: 0, 9: 0, 10: 0})
        self.assertEqual(doctor.deepest_state(states), 3)

    def test_conclusion(self):
        suspect, check, fine = ({"verdict": verdict} for verdict in (doctor.SUSPECT, doctor.CHECK, doctor.OK))
        for links, package, words in (
                ([suspect], None, "Change nothing yet"), ([check], None, "Change nothing yet"), ([fine], None, "Nothing stands out"),
                ([], None, "Nothing stands out"), ([suspect], {3: 1.0, 8: 60.0, 10: 0}, "nothing to do"),
                ([suspect], {3: 1.0, 7: 0.5, 8: 0}, "no need to change"), ([suspect], {2: 0, 3: 0}, "never slept"),
                ([check, suspect], {3: 90.0, 6: 0}, "marked SUSPECT"), ([check, fine], {3: 90.0, 6: 0}, "marked CHECK"),
                ([fine], {3: 90.0, 6: 0}, "links look fine")):
            self.assertIn(words, doctor.conclude(links, package))

    def test_no_advice_when_it_sleeps(self):
        found = rows(port("1D", card_reader()))
        for package, advice in ((None, True), ({3: 90.0, 6: 0}, True), ({3: 9.0, 6: 50.0}, False)):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                doctor.print_report(found, package, 2)
            self.assertEqual("to try" in out.getvalue(), advice)
            self.assertEqual("can hang" in out.getvalue(), advice)
            self.assertIn("Realtek vendor specific (pci10ec,525a)", out.getvalue())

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

    def test_interrupted(self):
        with mock.patch.object(doctor, "run", side_effect=KeyboardInterrupt), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(doctor.main(["--lang", "en"]), 130)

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


class Plist(unittest.TestCase):
    PATHS = ["PciRoot(0x0)/Pci(0x1D,0x4)/Pci(0x0,0x0)", "#PciRoot(0x0)/Pci(0x1B,0x0)/Pci(0x0,0x0)"]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = folder.name
        os.mkdir(os.path.join(self.home, "Desktop"))
        self.found = rows(port("1B", nub("A<&>--B", "0", (0x144D, 0xA808), 0x010802, 0, aspm=0, children=[driver("D")])),
                          port("1D,4", card_reader()), port("1C", card_reader(aspm=2)))

    def save(self, found, package=None, path=None):
        with mock.patch.dict(os.environ, {"HOME": self.home}), mock.patch.object(doctor.os, "geteuid", return_value=501):
            return doctor.save_plist(found, package, path)

    def desktop(self):
        return sorted(os.listdir(os.path.join(self.home, "Desktop")))

    def test_content(self):
        self.addCleanup(setattr, doctor, "language", "en")
        for doctor.language in ("ko", "en"):
            tree = plistlib.loads(doctor.make_plist([row for row in self.found if "device_path" in row]).encode())
            self.assertEqual(list(tree), ["DeviceProperties"])
            added = tree["DeviceProperties"]["Add"]
            # The suspect first and on, the other one off, and nothing for the device that is fine
            self.assertEqual(list(added), self.PATHS)
            for entry in added.values():
                self.assertEqual(entry["pci-aspm-default"], b"\x02\0\0\0")
            self.assertIn("A<&>--B", added[self.PATHS[1]]["#device"])

    def test_never_overwrites(self):
        for name in ("config.plist", "config-2.plist", "config-3.plist"):
            self.assertIn(os.path.join(self.home, "Desktop", name), self.save(self.found))
        self.assertEqual(self.desktop(), ["config-2.plist", "config-3.plist", "config.plist"])
        path = os.path.join(self.home, "mine.plist")
        self.save(self.found, path=path)
        with open(path, "a") as file:
            file.write("mine")
        with self.assertRaises(doctor.DoctorError):
            self.save(self.found, path=path)
        with open(path, encoding="utf-8") as file:
            self.assertTrue(file.read().endswith("mine"))

    def test_nothing_to_write(self):
        self.assertIn("nothing to change", self.save(self.found, {3: 1.0, 8: 60.0}))
        self.assertIn("no device was found", self.save(rows(port("1C", card_reader(aspm=2)))))
        self.assertEqual(self.desktop(), [])

    def test_no_desktop(self):
        os.rmdir(os.path.join(self.home, "Desktop"))
        with self.assertRaises(doctor.DoctorError):
            self.save(self.found)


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
            if isinstance(node, ast.FunctionDef) and node.name.startswith("diagnose"):
                messages |= {inner.value.elts[1].value for inner in ast.walk(node) if isinstance(inner, ast.Return)}
            if isinstance(node, ast.FunctionDef) and node.name == "conclude":
                messages |= {inner.value.value for inner in ast.walk(node) if isinstance(inner, ast.Return)}
        # Chosen by a table in print_report
        messages |= {"never by macOS", "off"}
        # Not verdicts of diagnose, but of report
        messages.add("the device does not answer: it is probably switched off, and then it blocks nothing")
        messages.add("something is attached to this port, but macOS does not list it: it may be hidden or have failed to start")
        self.assertEqual(messages, set(doctor.KOREAN))

    def test_same_placeholders(self):
        for english, korean in doctor.KOREAN.items():
            self.assertEqual(re.findall(r"%[sd]", english), re.findall(r"%[sd]", korean), english)


if __name__ == "__main__":
    unittest.main()
