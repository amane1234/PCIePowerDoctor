# PCIePowerDoctor

[한국어](README.ko.md)

Finds PCIe devices that may keep an Intel Mac or Hackintosh out of deep package C-states (C6 and deeper), which costs battery life.

A PCIe link that stays awake keeps the whole processor package awake. A typical culprit is a device without a macOS driver, such as an unused card reader: nothing ever turns on its link power management (ASPM). On one Comet Lake laptop, the package never went below C3 until an unused Realtek RTS525A card reader was removed.

The tool only reads. It needs no kernel extension and no boot argument, and it changes nothing.

## Usage

You need Python 3.8 or newer, which comes with the Xcode command line tools (`xcode-select --install`).

```bash
python3 pciepowerdoctor.py
```

To also measure which package C-states are reached, leave the Mac idle and run:

```bash
sudo python3 pciepowerdoctor.py --package
```

| Option | Description |
|---|---|
| `--package` | Measure the package C-states with `powermetrics` (needs `sudo`) |
| `--seconds N` | Length of that measurement, 30 seconds by default |
| `--json` | Print the report as JSON |
| `--input FILE` | Read a saved `ioreg -a -r -c IOPCIDevice` instead of this Mac |

The exit code is 0 without suspects, 1 with at least one suspect, and 2 after an error.

## Verdicts

Example (made up):

```
[SUSPECT] 2:0:0  pci10ec,525a  vendor specific  RTSX
    driver: none
    ASPM: device L0s+L1, port L0s+L1, at boot none
    both ends support ASPM L1, it was off at boot, and no driver is attached that could turn it on
    to try: pci-aspm-default = <02000000> (Data) on PciRoot(0x0)/Pci(0x1D,0x4)/Pci(0x0,0x0)
```

| Verdict | Meaning |
|---|---|
| `SUSPECT` | Both ends of the link support ASPM L1, it was off at boot, and the device has no driver |
| `CHECK` | L1 was off at boot but there is a driver that may have turned it on since, or one end does not support L1 |
| `UNKNOWN` | macOS does not publish the values |
| `OK` | L1 was on at boot |

## What to do about a suspect

Try one thing at a time, and compare `--package` before and after:

1. Turn the device off in the firmware setup, or remove it, if you do not need it.
2. Install a driver for it, if there is one.
3. On a Hackintosh, add `pci-aspm-default` = `<02000000>` (Data) to the device path shown, under `DeviceProperties` in OpenCore's `config.plist`. macOS then turns on L1 at both ends of the link. **This can hang the device or the Mac.** Keep a bootable copy of your EFI.

The path assumes that the PCI root is `PciRoot(0x0)`, as on nearly all laptops and desktops.

## Limits

- ASPM values are those macOS found (or was told to use) at boot. The registry does not show the present ones.
- L1 substates (L1.1, L1.2), which the deepest states may need, are not in the registry, and neither is a device powered down by its driver.
- A suspect is a lead, not a proof. USB devices, audio, displays and software also keep the package awake.
- Apple silicon is not supported.

The property names and rules come from Apple's open source [IOPCIFamily](https://github.com/apple-oss-distributions/IOPCIFamily).

## Tests

```bash
python3 -m unittest discover -s tests
```
