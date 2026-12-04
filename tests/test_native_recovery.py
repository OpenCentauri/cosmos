# SPDX-License-Identifier: GPL-3.0-only
"""Host-only tests for the optional native CC1 recovery path."""

import importlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from types import ModuleType, SimpleNamespace
import unittest


recipes = Path(__file__).resolve().parents[1] / "meta-opencentauri/recipes-apps"
sys.path.insert(0, str(recipes / "klipper/files"))
from cosmos_recovery_capture import load_config

package = ModuleType("native_recovery_fixture")
package.__path__ = [str(recipes / "moonraker/files")]
sys.modules[package.__name__] = package
api_module = importlib.import_module(f"{package.__name__}.print_recovery")


class Printer:
    def __init__(self, path):
        self.handlers = {}
        self.sd = SimpleNamespace(file_path=lambda: str(path), file_size=1000,
                                  file_position=300, get_file_position=lambda: 350,
                                  is_cmd_from_sd=lambda: True)
        self.move = SimpleNamespace(get_status=lambda: {
            "gcode_position": (21., 20., .2, 0.),
            "homing_origin": (0., 0., -.12, 0.),
            "absolute_coordinates": True, "absolute_extrude": False,
        })
        self.stats = SimpleNamespace(state="printing")
        self.mesh = SimpleNamespace(get_status=lambda _: {"profile_name": "default"})
        self.afc = SimpleNamespace(current="CANVAS_2")
        self.heaters = SimpleNamespace(
            get_all_heaters=lambda: ["extruder", "heater_bed", "heater_generic other"],
            lookup_heater=lambda name: SimpleNamespace(
                get_temp=lambda _: (25., 220. if name == "extruder" else 60.)
            ),
        )
        self.capture = load_config(SimpleNamespace(get_printer=lambda: self, getboolean=lambda _, default: default))
        self.send("klippy:connect")

    def get_reactor(self):
        return SimpleNamespace(monotonic=lambda: 42.)

    def register_event_handler(self, event, callback):
        self.handlers.setdefault(event, []).append(callback)

    def lookup_object(self, name, default=None):
        return {"virtual_sdcard": self.sd, "print_stats": self.stats, "gcode_move": self.move,
                "bed_mesh": self.mesh, "AFC": self.afc, "heaters": self.heaters}.get(name, default)

    def send(self, event, *args):
        for handler in self.handlers[event]:
            handler(*args)


class TestCapture(unittest.TestCase):
    def test_retains_only_new_sd_layer_and_logs_one_failure(self):
        printer = Printer(Path("/gcodes/test.gcode"))
        printer.sd.is_cmd_from_sd = lambda: False
        printer.send("print_stats:layer_changed", 2)
        self.assertIsNone(printer.capture.get_status(0)["checkpoint"])
        printer.sd.is_cmd_from_sd = lambda: True
        printer.send("print_stats:layer_changed", 1)
        self.assertIsNone(printer.capture.get_status(0)["checkpoint"])
        printer.send("print_stats:layer_changed", 2)
        checkpoint = printer.capture.get_status(0)["checkpoint"]
        self.assertEqual((checkpoint["layer"], checkpoint["file_position"]), (2, 350))
        printer.send("print_stats:layer_changed", 2)
        self.assertIs(printer.capture.get_status(0)["checkpoint"], checkpoint)
        printer.sd.file_position = 401
        printer.stats.state = "paused"
        self.assertEqual(printer.capture._capture_outage()["event"], "power_loss")
        self.assertIsNone(printer.capture.get_status(0)["failure"])
        printer.stats.state = "error"
        self.assertIsNone(printer.capture._capture_outage())
        with self.assertLogs(level="INFO") as logs:
            printer.send("print_stats:error_printing")
            printer.send("klippy:shutdown")
        self.assertEqual(len(logs.output), 1)
        evidence = json.loads(logs.output[0].partition("COSMOS_RECOVERY_CHECKPOINT ")[2])
        self.assertEqual(evidence["dispatched_file_position"], 401)
        self.assertEqual(evidence["physical_z"], "unknown")
        self.assertEqual(evidence["schema_version"], 2)
        self.assertEqual(evidence["settings_at_event"], {
            "mesh_profile": "default", "z_offset": -.12,
            "heater_targets": {"extruder": 220., "heater_bed": 60.}, "canvas_lane": "CANVAS_2",
        })
        printer.send("virtual_sdcard:load_file")
        self.assertEqual(printer.capture.get_status(0), {"checkpoint": None, "failure": None})

    def test_does_not_log_after_completion_or_for_a_different_file(self):
        printer = Printer(Path("/gcodes/test.gcode"))
        printer.send("print_stats:layer_changed", 2)
        printer.sd.file_position = 401
        printer.sd.file_path = lambda: "/gcodes/other.gcode"
        with self.assertNoLogs(level="INFO"):
            printer.send("klippy:shutdown")
        self.assertIsNone(printer.capture.get_status(0)["failure"])
        printer.send("print_stats:complete_printing")
        self.assertIsNone(printer.capture.get_status(0)["checkpoint"])

    def test_shutdown_can_use_last_layer_switch_frame_if_live_anchor_was_cleared(self):
        printer = Printer(Path("/gcodes/test.gcode"))
        original = {"switch_z": 4.81, "configured_z": 4.89}
        printer.capture.recovery_z = SimpleNamespace(optical_reference=lambda _: original)
        printer.send("print_stats:layer_changed", 2)
        printer.sd.file_position = 401
        printer.capture.recovery_z.optical_reference = lambda _: None
        with self.assertLogs(level="INFO"):
            printer.send("klippy:shutdown")
        result = printer.capture.get_status(0)["failure"]["settings_at_event"]["optical_z_reference"]
        self.assertEqual(result, dict(original, source="layer"))


class Api:
    def __init__(self, root, job, failure):
        self.root, self.job, self.failure = root, job, failure
        self.calls = []
        self.state_path = root / "checkpoint.json"
        self.native_path = root / "native-outage.json"
        self.native_enabled = False
        self.logs = None
        self.live_z = None
        self.clear_during_scan = False

    def get_server(self):
        return self

    def register_endpoint(self, *args):
        pass

    def lookup_component(self, name):
        return self

    def get_event_loop(self):
        return self

    def get_directory(self, name):
        return str(self.root) if name == "gcodes" else self.logs if name == "logs" else None

    async def query_objects(self, objects):
        self.calls.append("query")
        status = {"cosmos_recovery_capture": {"failure": self.failure},
                  "webhooks": {"state": "ready"}, "virtual_sdcard": {"is_active": False},
                  "print_stats": {"state": "error"}, "pause_resume": {"is_paused": False},
                  "configfile": {"settings": {"power_loss": {"save_path": str(self.state_path)},
                                              "cosmos_recovery_capture": {
                                                  "outage_enable": self.native_enabled,
                                                  "outage_save_path": str(self.native_path),
                                              }}}}
        if self.live_z is not None:
            status["cosmos_recovery_z"] = self.live_z
        return {key: status[key] for key in objects if key in status}

    async def call_method(self, method, **kwargs):
        self.calls.append(method)
        if method == "server.history.list":
            return {"jobs": [self.job]}
        if method == "server.files.metadata":
            return self.job["metadata"]
        raise AssertionError(method)

    async def run_in_thread(self, method, *args):
        result = method(*args)
        if self.clear_during_scan:
            self.failure = None
        return result

    def error(self, message, status):
        return ValueError(message)


class TestNativeApi(unittest.IsolatedAsyncioTestCase):
    async def test_native_capture_produces_a_read_only_preview(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "test.gcode"
            marker = b"SET_PRINT_STATS_INFO TOTAL_LAYER=3 CURRENT_LAYER=2\n"
            gcode = (b"G90\nM83\n"
                     b"EXCLUDE_OBJECT_DEFINE NAME=test CENTER=21,20 POLYGON=[[20,20],[22,20],[22,21]]\n"
                     b"PRINT_START EXTRUDER=220 BED=60 CHAMBER=0 TOOL=0\n"
                     b"SET_PRINT_STATS_INFO TOTAL_LAYER=3 CURRENT_LAYER=1\n"
                     b"EXCLUDE_OBJECT_START NAME=test\n;Z:0.2\n"
                     b"G1 X20 Y20 Z0.2 F900\nG1 X21 E0.05\n;Z:0.4\n" + marker +
                     b"M140 S60\nG1 Z0.4\nG1 X22 E0.05\nEXCLUDE_OBJECT_END NAME=test\nPRINT_END\n")
            path.write_bytes(gcode)
            printer = Printer(path)
            printer.sd.file_size = len(gcode)
            printer.sd.file_position = gcode.index(marker)
            printer.sd.get_file_position = lambda: gcode.index(marker) + len(marker)
            saved_reference = {"switch_z": 4.83, "configured_z": 4.89}
            printer.capture.recovery_z = SimpleNamespace(optical_reference=lambda _: saved_reference)
            printer.send("print_stats:layer_changed", 2)
            printer.sd.file_position = gcode.index(b"EXCLUDE_OBJECT_END")
            printer.send("virtual_sdcard:dispatch_error")
            printer.stats.state = "cancelled"
            printer.send("print_stats:cancelled_printing")
            printer.sd.file_path = lambda: None
            printer.sd.file_size = 0
            printer.send("virtual_sdcard:reset_file")
            printer.send("print_stats:error_printing")
            failure = printer.capture.get_status(0)["failure"]
            job = {"job_id": "000012", "filename": path.name, "status": "cancelled",
                   "start_time": time.time() - 10, "end_time": time.time(),
                   "metadata": {"size": len(gcode), "modified": path.stat().st_mtime}}
            server = Api(root, job, failure)
            server.live_z = {"optical_reference": {"switch_z": 4.89, "configured_z": 4.89}, "bare_bed_tap": None}
            component = api_module.load_component(SimpleNamespace(get_server=lambda: server))
            result = await component.preview(None)
            self.assertEqual(result["event"], "native-error-checkpoint")
            self.assertEqual(result["physical_z"], "unknown")
            self.assertTrue(result["g28_clearance"].startswith("Unknown."))
            self.assertEqual(result["live_z_reference"], server.live_z)
            self.assertEqual(result["settings_at_event"]["optical_z_reference"], dict(saved_reference, source="event"))
            self.assertEqual((result["layer"], result["layer_z"]), (2, .4))
            self.assertEqual(result["next_extrusion"], "G1 X22 E0.05")
            self.assertNotIn("confirm", result)
            server.clear_during_scan = True
            with self.assertRaisesRegex(ValueError, "capture changed during preparation"):
                await component.preview(None)
            server.clear_during_scan = False
            server.failure = failure
            with self.assertRaisesRegex(ValueError, "not a Klipper shutdown"):
                await component.run(("bogus", 2, 220, 60, 60), None)
            self.assertEqual(list(root.iterdir()), [path])
            self.assertEqual(path.read_bytes(), gcode)

            server.failure = None
            with self.assertRaisesRegex(ValueError, "not a Klipper shutdown"):
                await component.preview(None)
            server.job = dict(job, status="interrupted", end_time=None)
            server.state_path.write_text(json.dumps({
                "timestamp": failure["timestamp"], "checkpoint": failure["checkpoint"],
                "instant": {"file_path": str(path), "file_position": printer.sd.file_position},
            }))
            legacy = await component.preview(None)
            self.assertEqual(legacy["event"], "power-loss-checkpoint")
            self.assertEqual(legacy["outage_offset"], result["dispatched_offset"])

            server.native_enabled = True
            self.assertEqual((await component.preview(None))["event"], "power-loss-checkpoint")
            outage = dict(failure, event="power_loss")
            server.native_path.write_text(json.dumps(outage), encoding="utf-8")
            durable = await component.preview(None)
            self.assertEqual(durable["event"], "native-power-loss-checkpoint")
            self.assertEqual(durable["mode"], "preview-only")
            self.assertEqual(durable["physical_z"], "unknown")
            self.assertEqual(durable["g28_clearance"], result["g28_clearance"])
            self.assertEqual(durable["outage_offset"], legacy["outage_offset"])
            self.assertEqual(durable["settings_at_event"], result["settings_at_event"])
            self.assertNotIn("confirm", durable)
            with self.assertRaisesRegex(ValueError, "not a Klipper shutdown"):
                await component.run(("bogus", 2, 220, 60, 60), None)
            server.job = dict(job, status="klippy_shutdown")
            self.assertEqual((await component.preview(None))["event"], "native-power-loss-checkpoint")
            shutdown_request = SimpleNamespace(get_str=lambda key, default: "shutdown-log")
            server.logs = str(root)
            start_message = json.dumps({"method": "gcode/script", "params": {
                "script": 'SDCARD_PRINT_FILE FILENAME="test.gcode"',
            }}).encode("ascii")
            strict_offset = gcode.index(b"G1 X22 E0.05")
            (root / "klippy.log").write_text(
                f"Start printer at fixture ({job['start_time'] - 100.:.6f} 0.000000)\n"
                f"Stats 109.900: fixture\nExiting SD card print (position {strict_offset})\n"
                "Stats 110.000: fixture\nTransition to shutdown state: fixture\n"
                f"Received 100.000: {start_message!r}\n",
                encoding="ascii",
            )
            strict = await component.preview(shutdown_request)
            self.assertEqual(strict["offset"], strict_offset)
            self.assertEqual(strict["g28_clearance"], result["g28_clearance"])
            self.assertIn("confirm", strict)
            server.job = dict(job, status="interrupted", end_time=None)
            stale = dict(outage, timestamp=job["start_time"] - 1)
            server.native_path.write_text(json.dumps(stale), encoding="utf-8")
            self.assertEqual((await component.preview(None))["event"], "power-loss-checkpoint")
            server.native_path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "unsupported format"):
                await component.preview(None)
            self.assertEqual(set(server.calls), {"query", "server.history.list", "server.files.metadata"})


if __name__ == "__main__":
    unittest.main()
