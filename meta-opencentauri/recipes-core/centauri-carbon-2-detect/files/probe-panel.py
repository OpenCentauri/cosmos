#!/usr/bin/env python3
"""Identify the fitted display panel from its built-in touch controller."""

import fcntl
import glob
import struct
import sys

TOUCH_NAME = "Sitronix I2C Touchscreen"
EVIOCGABS_X = 0x80184540
EVIOCGABS_Y = 0x80184541
PANELS = {
    (532, 300): "st77922",
    (480, 854): "st7102",
}


def find_touchscreen():
    for path in glob.glob("/sys/class/input/event*/device/name"):
        with open(path) as name:
            if name.read().strip() == TOUCH_NAME:
                return "/dev/input/" + path.split("/")[4]
    return None


def axis_size(device, request):
    absinfo = fcntl.ioctl(device, request, bytes(24))
    return struct.unpack("6i", absinfo)[2] + 1


def detect():
    path = find_touchscreen()
    if path is None:
        print("No Sitronix touchscreen found", file=sys.stderr)
        return "unknown"
    with open(path, "rb", buffering=0) as device:
        size = (axis_size(device, EVIOCGABS_X), axis_size(device, EVIOCGABS_Y))
    if size not in PANELS:
        print(f"Unexpected touchscreen size: {size[0]}x{size[1]}", file=sys.stderr)
        return "unknown"
    return PANELS[size]


if __name__ == "__main__":
    try:
        print(detect())
    except OSError as error:
        print(f"Panel probe failed: {error}", file=sys.stderr)
        print("unknown")
