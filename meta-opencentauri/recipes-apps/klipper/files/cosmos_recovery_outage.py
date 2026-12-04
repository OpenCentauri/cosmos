# SPDX-License-Identifier: GPL-3.0-only
"""Opt-in CC1 outage detection and one-shot durable checkpoint writer."""

import json
import logging
import os
from pathlib import Path
import tempfile
import threading


BOARD_MODEL = b"Elegoo Centauri Carbon 1"
MODEL_PATH = Path("/proc/device-tree/model")
CHIP = "/dev/gpiochip0"
CHIP_LABEL = "2000000.pinctrl"
GPIO_GET_CHIPINFO_IOCTL = 0x8044B401
OUTAGE_LINE = 192  # CC1 PG0, active high.
CHARGE_LINE = 65  # CC1 PC1, charge enable. This never drives PG11.
CHARGE_SECONDS = 30.
DEBOUNCE_SECONDS = .05
MAX_RECORD_BYTES = 16384


def controller_label():
    import fcntl

    # Linux UAPI gpiochip_info contains a 32-byte name, a 32-byte label and a line count.
    info = bytearray(68)
    with open(CHIP, "rb", buffering=0) as chip:
        fcntl.ioctl(chip.fileno(), GPIO_GET_CHIPINFO_IOCTL, info)
    return info[32:64].split(b"\0", 1)[0].decode("ascii", errors="replace")


def write_checkpoint(path, record):
    payload = json.dumps(record, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if not 0 < len(payload) <= MAX_RECORD_BYTES:
        raise ValueError("The native recovery checkpoint exceeds its size limit")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".cosmos-outage-", delete=False) as target:
            temporary = Path(target.name)
            target.write(payload)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class OutageRecorder:
    def __init__(self, printer, path, capture):
        self.printer = printer
        self.path = Path(path)
        self.capture = capture
        self.reactor = printer.get_reactor()
        self.sensor = self.charge = self.fd_handle = self.timer = None
        self.arm_at = 0.
        self.latched = False
        self.state = "not_ready"
        self.last_write = None
        self.write_lock = threading.Lock()
        printer.register_event_handler("klippy:ready", self.start)
        printer.register_event_handler("klippy:disconnect", self.stop)

    def start(self):
        if self.sensor is not None:
            return
        try:
            if MODEL_PATH.read_bytes().rstrip(b"\0\n") != BOARD_MODEL:
                raise ValueError("This is not the supported CC1 device tree")
            if self.printer.lookup_object("power_loss", None) is not None:
                raise ValueError("A separate power-loss GPIO owner is configured")
            if not self.path.parent.is_dir():
                raise ValueError("The outage state directory does not exist")
            if controller_label() != CHIP_LABEL:
                raise ValueError("Unexpected CC1 GPIO controller")
            from periphery import GPIO

            self.sensor = GPIO(CHIP, OUTAGE_LINE, "in", edge="both", label="cosmos-recovery")
            if self.sensor.chip_label != CHIP_LABEL:
                raise ValueError("Unexpected CC1 GPIO controller")
            if self.sensor.read():
                raise ValueError("The outage signal is already asserted")
            self.charge = GPIO(CHIP, CHARGE_LINE, "high", label="cosmos-recovery")
            self.arm_at = self.reactor.monotonic() + CHARGE_SECONDS
            self.latched = False
            self.timer = self.reactor.register_timer(self._confirm, self.reactor.NEVER)
            self.fd_handle = self.reactor.register_fd(self.sensor.fd, self._edge)
            self.state = "monitoring"
        except (ImportError, OSError, ValueError) as exc:
            self.stop()
            self.state = "unavailable"
            logging.warning("COSMOS recovery outage monitoring unavailable: %s", exc)

    def stop(self):
        if self.fd_handle is not None:
            self.reactor.unregister_fd(self.fd_handle)
            self.fd_handle = None
        if self.timer is not None:
            self.reactor.unregister_timer(self.timer)
            self.timer = None
        for name in ("sensor", "charge"):
            gpio = getattr(self, name)
            if gpio is not None:
                setattr(self, name, None)
                if name == "charge":
                    try:
                        gpio.write(False)
                    except OSError:
                        logging.exception("COSMOS recovery could not disable charging")
                try:
                    gpio.close()
                except OSError:
                    logging.exception("COSMOS recovery could not release %s GPIO", name)
        self.state = "not_ready"

    def _edge(self, eventtime):
        try:
            event = self.sensor.read_event()
            if event.edge == "falling":
                self.latched = False
                self.reactor.update_timer(self.timer, self.reactor.NEVER)
            elif event.edge == "rising" and not self.latched and eventtime >= self.arm_at:
                self.reactor.update_timer(self.timer, eventtime + DEBOUNCE_SECONDS)
        except OSError:
            logging.exception("COSMOS recovery outage input failed")
            self.stop()
            self.state = "unavailable"

    def _confirm(self, eventtime):
        try:
            if self.sensor is None or self.latched or not self.sensor.read():
                return self.reactor.NEVER
            self.latched = True
            try:
                record = self.capture()
            except Exception:
                logging.exception("COSMOS recovery could not capture the outage checkpoint")
                return self.reactor.NEVER
            if record is None or not self.write_lock.acquire(blocking=False):
                return self.reactor.NEVER
            try:
                self.last_write = "pending"
                threading.Thread(target=self._persist, args=(record,), daemon=True).start()
            except (OSError, RuntimeError):
                self.last_write = "failed"
                self.write_lock.release()
                logging.exception("COSMOS recovery could not start checkpoint writer")
        except OSError:
            logging.exception("COSMOS recovery outage confirmation failed")
            self.stop()
            self.state = "unavailable"
        return self.reactor.NEVER

    def _persist(self, record):
        try:
            write_checkpoint(self.path, record)
            self.last_write = "saved"
        except (OSError, TypeError, ValueError):
            self.last_write = "failed"
            logging.exception("COSMOS recovery outage checkpoint write failed")
        finally:
            self.write_lock.release()

    def get_status(self, eventtime):
        state = self.state
        if state == "monitoring":
            state = "armed" if eventtime >= self.arm_at else "charging"
        return {"state": state, "last_write": self.last_write}
