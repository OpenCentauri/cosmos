# SPDX-License-Identifier: GPL-3.0-only
"""Host fixtures for the CC1 edge recorder and durable state file."""

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "meta-opencentauri/recipes-apps/klipper/files"))
import cosmos_recovery_outage as outage


class Reactor:
    NEVER = 1e30

    def monotonic(self):
        return 10.

    def register_timer(self, callback, when):
        self.timer = SimpleNamespace(callback=callback, when=when)
        return self.timer

    def update_timer(self, handle, when):
        handle.when = when

    def unregister_timer(self, handle):
        self.timer = None

    def register_fd(self, fd, callback):
        self.read = callback
        return fd

    def unregister_fd(self, fd):
        self.read = None


class Pin:
    def __init__(self, line):
        self.fd = line
        self.chip_label = outage.CHIP_LABEL
        self.high = False
        self.edge = None
        self.closed = False
        self.writes = []

    def read(self):
        return self.high

    def read_event(self):
        return SimpleNamespace(edge=self.edge)

    def write(self, high):
        self.writes.append(high)

    def close(self):
        self.closed = True


class TestOutage(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "outage.json"
        self.reactor = Reactor()
        self.handlers = {}
        self.owner = None
        self.calls = []
        self.sensor, self.charge = Pin(outage.OUTAGE_LINE), Pin(outage.CHARGE_LINE)
        self.captures = 0
        printer = SimpleNamespace(
            get_reactor=lambda: self.reactor,
            register_event_handler=self.handlers.__setitem__,
            lookup_object=lambda name, default: self.owner if name == "power_loss" else default,
        )
        self.recorder = outage.OutageRecorder(printer, self.path, self.capture)
        model = patch.object(outage, "MODEL_PATH")
        self.model = model.start()
        self.addCleanup(model.stop)
        self.model.read_bytes.return_value = outage.BOARD_MODEL + b"\0"
        controller = patch.object(outage, "controller_label", return_value=outage.CHIP_LABEL)
        self.controller = controller.start()
        self.addCleanup(controller.stop)
        periphery = patch.dict(sys.modules, {"periphery": SimpleNamespace(GPIO=self.gpio)})
        periphery.start()
        self.addCleanup(periphery.stop)

    def gpio(self, chip, line, direction, **kwargs):
        self.calls.append((chip, line, direction, kwargs))
        return {outage.OUTAGE_LINE: self.sensor, outage.CHARGE_LINE: self.charge}[line]

    def capture(self):
        self.captures += 1
        return {"event": "power_loss"}

    def edge(self, high, at):
        self.sensor.high = high
        self.sensor.edge = "rising" if high else "falling"
        self.reactor.read(at)

    def test_latches_debounced_assertion_and_saves_off_the_reactor(self):
        self.handlers["klippy:ready"]()
        self.assertEqual(self.calls, [
            (outage.CHIP, 192, "in", {"edge": "both", "label": "cosmos-recovery"}),
            (outage.CHIP, 65, "high", {"label": "cosmos-recovery"}),
        ])
        timer = self.reactor.timer
        self.assertEqual(self.recorder.get_status(39.)["state"], "charging")
        self.edge(True, 38.)
        self.assertEqual(timer.when, self.reactor.NEVER)
        self.edge(False, 39.)
        self.assertEqual(self.recorder.get_status(40.)["state"], "armed")
        self.edge(True, 41.)
        self.assertAlmostEqual(timer.when, 41.05)
        self.edge(False, 41.02)
        self.assertEqual(timer.when, self.reactor.NEVER)
        self.edge(True, 42.)
        self.sensor.high = False
        timer.callback(timer.when)
        self.assertEqual(self.captures, 0)

        self.edge(True, 43.)
        with patch.object(outage, "write_checkpoint") as write, patch.object(outage.threading, "Thread") as thread:
            self.assertEqual(timer.callback(timer.when), self.reactor.NEVER)
            self.assertEqual(self.captures, 1)
            self.assertEqual(self.recorder.get_status(43.1)["last_write"], "pending")
            thread.return_value.start.assert_called_once_with()
            write.assert_not_called()
            params = thread.call_args.kwargs
            self.assertTrue(params["daemon"])
            params["target"](*params["args"])
            write.assert_called_once_with(self.path, {"event": "power_loss"})
            self.assertEqual(self.recorder.get_status(44.)["last_write"], "saved")
            self.assertEqual(timer.callback(44.), self.reactor.NEVER)
            self.assertEqual(self.captures, 1)

        self.handlers["klippy:disconnect"]()
        self.assertEqual(self.charge.writes, [False])
        self.assertTrue(self.charge.closed and self.sensor.closed)
        self.assertIsNone(self.reactor.read)
        self.assertIsNone(self.reactor.timer)

    def test_refuses_another_board_another_owner_or_wrong_controller(self):
        self.model.read_bytes.return_value = b"Other board"
        with self.assertLogs(level="WARNING"):
            self.recorder.start()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.recorder.get_status(40.)["state"], "unavailable")
        self.model.read_bytes.return_value = outage.BOARD_MODEL
        self.owner = object()
        with self.assertLogs(level="WARNING"):
            self.recorder.start()
        self.assertEqual(self.calls, [])
        self.owner = None
        self.controller.return_value = "other-controller"
        with self.assertLogs(level="WARNING"):
            self.recorder.start()
        self.assertEqual(self.calls, [])
        self.controller.return_value = outage.CHIP_LABEL
        self.sensor.chip_label = "other-controller"
        with self.assertLogs(level="WARNING"):
            self.recorder.start()
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.sensor.closed)
        self.assertFalse(self.charge.writes)

    @unittest.skipUnless(hasattr(os, "O_DIRECTORY"), "The CC1 writer uses Linux directory fsync")
    def test_atomic_writer_flushes_file_and_directory_and_preserves_valid_record(self):
        self.path.write_text('{"old": 1}', encoding="utf-8")
        with patch.object(outage.os, "fsync", wraps=os.fsync) as fsync:
            outage.write_checkpoint(self.path, {"saved": 2})
            self.assertEqual(fsync.call_count, 2)
        self.assertEqual(json.loads(self.path.read_bytes()), {"saved": 2})
        with self.assertRaises(ValueError):
            outage.write_checkpoint(self.path, {"too_large": "a" * outage.MAX_RECORD_BYTES})
        with patch.object(outage.os, "replace", side_effect=OSError("fixture failure")):
            with self.assertRaises(OSError):
                outage.write_checkpoint(self.path, {"failed": True})
        self.assertEqual(json.loads(self.path.read_bytes()), {"saved": 2})
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
