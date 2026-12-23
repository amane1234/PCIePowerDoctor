# PCIePowerDoctor

[한국어](README.ko.md)

Finds PCIe devices that may keep an Intel Mac or Hackintosh out of deep package C-states (C6 and deeper), which costs battery life.

A PCIe link that stays awake keeps the whole processor package awake. A typical culprit is a device without a macOS driver, such as an unused card reader: nothing ever turns on its link power management (ASPM). On one Comet Lake laptop, the package never went below C3 until an unused Realtek RTS525A card reader was removed.

The tool only reads. It needs no kernel extension, and it changes nothing. It writes a file only if you ask for one with `--plist`.

## Usage

You need Python 3.8 or newer, which comes with the Xcode command line tools (`xcode-select --install`).

Run it without installing anything:

```bash
curl -fsSL https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py | python3 -
```

To also measure which package C-states are reached, leave the Mac idle and run:

```bash
curl -fsSL https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py | python3 - --package
```

This asks for your password, because `powermetrics` needs administrator rights. Only `powermetrics` gets them: do not put `sudo` in front of `python3`.

To read the script before you run it, download it first:

```bash
curl -fsSLO https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py
```

```bash
python3 pciepowerdoctor.py --package
```

| Option | Description |
|---|---|
| `--package` | Measure the package C-states with `powermetrics` (asks for your password) |
| `--live` | Read the present state from the PCI registers, see below |
| `--plist [FILE]` | Write the properties to try into a new plist, by default `config.plist` on the desktop, see below |
| `--seconds N` | Length of that measurement, 30 seconds by default |
| `--json` | Print the report as JSON (always in English) |
| `--lang en\|ko` | Language of the messages; by default that of the terminal (`LANG`) |
| `--input FILE` | Read a saved `ioreg -a -r -c IOPCIDevice` instead of this Mac |

The exit code is 0 without suspects, 1 with at least one suspect, 2 after an error, and 130 if you stop it with Ctrl-C.

## Verdicts

Example (made up):

```
[SUSPECT] Realtek vendor specific (pci10ec,525a)  RTSX  2:0:0
    driver: none
    ASPM: supported by device L0s+L1, by port L0s+L1; set: off
    both ends support ASPM L1, it is off, and no driver is attached that could turn it on
    to try: pci-aspm-default = <02000000> (Data) on PciRoot(0x0)/Pci(0x1D,0x4)/Pci(0x0,0x0)
```

| Verdict | Meaning |
|---|---|
| `SUSPECT` | Both ends of the link support ASPM L1, but it is off or macOS never set it, and the device has no driver |
| `CHECK` | L1 is off although the device has a driver, or one end does not support L1 |
| `UNKNOWN` | The device has a driver but macOS never set ASPM, or a value is missing |
| `OK` | L1 is on |

The report ends with a conclusion: whether you need to change anything at all. It is only certain with `--package`. If the package reaches C6 or deeper, you can ignore a `SUSPECT` or `CHECK`.

`CHECK` also marks a port that has something attached which macOS does not list.

## Reading the registers

By default, the tool knows only what macOS publishes, which may be out of date. `--live` reads the registers at both ends of every link, and so tells for sure whether ASPM L1, its substates and latency reporting (LTR) are on right now:

```bash
curl -fsSL https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py | python3 - --live
```

macOS allows this only with both of these:

- the boot argument `debug=0x100`
- SIP that allows kernel debugging: bit `0x4` of `csr-active-config`, or `csrutil enable --without debug` in recovery mode

Both make the Mac less secure, so undo them afterwards. Without them, the tool says so and goes on with what macOS publishes. Only a short reader runs as root, and it never writes.

## What to do about a suspect

Try one thing at a time, and compare `--package` before and after:

1. Turn the device off in the firmware setup, or remove it, if you do not need it.
2. Install a driver for it, if there is one.
3. On a Hackintosh, add `pci-aspm-default` = `<02000000>` (Data) to the device path shown, under `DeviceProperties` in OpenCore's `config.plist`. macOS then turns on L1 at both ends of the link. **This can hang the device or the Mac.** Keep a bootable copy of your EFI.

To get step 3 as a file to copy from, add `--plist`:

```bash
curl -fsSL https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py | python3 - --package --plist
```

This writes `config.plist` to the desktop, or `config-2.plist` and so on if there is one already.

- **It is not a complete `config.plist`. Never put it in place of the one in your EFI, or the Mac will not start.** Open both files, for example in ProperTree, and copy the entries below `DeviceProperties` > `Add` into yours. If yours has the same device path already, add only `pci-aspm-default` there.
- Only the first device is on. The others start with `#`, which OpenCore skips. Remove the `#` to try the next one.
- No file is written if the package already sleeps deeply, or if there is no device to try.

The path assumes that the PCI root is `PciRoot(0x0)`, as on nearly all laptops and desktops.

## Limits

- The tool relies on the `pci-aspm-default` property. Its meaning changed:
  - Up to macOS 14, it is what the hardware had at boot. A driver may have changed ASPM since.
  - Since macOS 15, it is what macOS or a driver set last. If nobody did, it is missing and the firmware's setting remains, which the registry does not show.
- L1 substates (L1.1, L1.2) and LTR, which the deepest states may need, are not in the registry, and neither is a device powered down by its driver. Use `--live` for these.
- A suspect is a lead, not a proof. USB devices, audio, displays and software also keep the package awake.
- Apple silicon is not supported.

The property names and rules come from Apple's open source [IOPCIFamily](https://github.com/apple-oss-distributions/IOPCIFamily).

## Tests

```bash
python3 -m unittest discover -s tests
```

## License

[MIT](LICENSE)
