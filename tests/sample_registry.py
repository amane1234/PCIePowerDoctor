"""Write a made-up registry to the file named on the command line: a driverless card reader and an SSD with ASPM off."""
import plistlib
import sys

from test_pciepowerdoctor import card_reader, driver, nub, port

ssd = nub("SSD0", "0", (0x144D, 0xA808), 0x010802, 0, aspm=0, children=[driver("IONVMeController")])
with open(sys.argv[1], "wb") as file:
    plistlib.dump([port("1D,4", card_reader()), port("1B", ssd)], file)
