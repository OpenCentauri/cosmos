# SPDX-License-Identifier: GPL-3.0-only
"""Retain one commanded recovery checkpoint from Virtual SD layer markers."""

import json
import logging
import math
from pathlib import Path
import time


class CosmosRecoveryCapture:
    def __init__(self, config):
        printer = self.printer = config.get_printer()
        self.sd = self.gcode_move = self.stats = None
        self.mesh = self.afc = None
        self.recovery_z = None
        self.heaters = {}
        self.reactor = printer.get_reactor()
        self.outage = None
        if config.getboolean("outage_enable", False):
            from .cosmos_recovery_outage import OutageRecorder

            path = Path(config.get("outage_save_path", "/data/cosmos_recovery_outage.json"))
            if not path.is_absolute():
                raise config.error("outage_save_path must be absolute")
            self.outage = OutageRecorder(printer, path, self._capture_outage)
        self._reset()
        printer.register_event_handler("klippy:connect", self._connect)
        printer.register_event_handler("print_stats:layer_changed", self._layer)
        printer.register_event_handler("virtual_sdcard:dispatch_error", self._error)
        printer.register_event_handler("print_stats:error_printing", self._error)
        printer.register_event_handler("klippy:shutdown", self._shutdown)
        for event in ("print_stats:complete_printing", "virtual_sdcard:load_file"):
            printer.register_event_handler(event, self._reset)
        for event in ("print_stats:reset", "print_stats:cancelled_printing", "virtual_sdcard:reset_file"):
            printer.register_event_handler(event, self._clear_checkpoint)

    def _connect(self):
        self.sd = self.printer.lookup_object("virtual_sdcard")
        self.gcode_move = self.printer.lookup_object("gcode_move")
        self.stats = self.printer.lookup_object("print_stats")
        self.mesh = self.printer.lookup_object("bed_mesh", None)
        self.afc = self.printer.lookup_object("AFC", None)
        self.recovery_z = self.printer.lookup_object("cosmos_recovery_z", None)
        heaters = self.printer.lookup_object("heaters", None)
        if heaters is not None:
            names = heaters.get_all_heaters()
            for name in ("extruder", "heater_bed"):
                if name in names:
                    self.heaters[name] = heaters.lookup_heater(name)

    def _reset(self):
        self.checkpoint = None
        self.failure = None

    def _clear_checkpoint(self):
        # COSMOS cancels the file during error cleanup. Keep evidence emitted
        # before that cleanup until a different file is loaded.
        self.checkpoint = None

    def _layer(self, layer):
        if (
            self.sd is None
            or layer < 2
            or self.stats.state != "printing"
            or not self.sd.is_cmd_from_sd()
        ):
            return
        if self.checkpoint is not None and layer <= self.checkpoint["layer"]:
            return
        path = self.sd.file_path()
        before, after = self.sd.file_position, self.sd.get_file_position()
        if not path or not 0 <= before < after <= self.sd.file_size:
            return
        move = self.gcode_move.get_status()
        self.checkpoint = {
            "file_path": path,
            "file_size": self.sd.file_size,
            "file_position": after,
            "layer": layer,
            "gcode_position": tuple(move["gcode_position"]),
            "absolute_coordinates": move["absolute_coordinates"],
            "absolute_extrude": move["absolute_extrude"],
        }
        if self.recovery_z is not None:
            self.checkpoint["optical_z_reference"] = self.recovery_z.optical_reference(self.reactor.monotonic())

    def _error(self):
        self._record_failure("print_error")

    def _shutdown(self):
        self._record_failure("klippy_shutdown")

    def _capture_outage(self):
        if self.stats is None or self.stats.state not in ("printing", "paused"):
            return None
        return self._failure_record("power_loss")

    def _recovery_settings(self):
        eventtime = self.reactor.monotonic()
        origin = self.gcode_move.get_status().get("homing_origin")
        z_offset = origin[2] if origin is not None and math.isfinite(origin[2]) else None
        mesh = self.mesh.get_status(eventtime).get("profile_name") if self.mesh is not None else None
        lane = getattr(self.afc, "current", None)
        targets = {}
        for name, heater in self.heaters.items():
            target = heater.get_temp(eventtime)[1]
            if math.isfinite(target):
                targets[name] = target
        settings = {"mesh_profile": mesh, "z_offset": z_offset, "heater_targets": targets,
                    "canvas_lane": lane if lane in ("CANVAS_1", "CANVAS_2", "CANVAS_3", "CANVAS_4") else None}
        if self.recovery_z is not None:
            optical = self.recovery_z.optical_reference(eventtime)
            if optical is not None:
                settings["optical_z_reference"] = dict(optical, source="event")
            elif self.checkpoint.get("optical_z_reference") is not None:
                settings["optical_z_reference"] = dict(self.checkpoint["optical_z_reference"], source="layer")
        return settings

    def _failure_record(self, event):
        if self.checkpoint is None or self.stats.state not in ("printing", "paused", "error"):
            return None
        path, cursor = self.sd.file_path(), self.sd.file_position
        if (
            path != self.checkpoint["file_path"]
            or self.sd.file_size != self.checkpoint["file_size"]
            or not self.checkpoint["file_position"] <= cursor <= self.sd.file_size
        ):
            return None
        return {
            "schema_version": 2,
            "event": event,
            "timestamp": time.time(),
            "checkpoint": self.checkpoint,
            "dispatched_file_position": cursor,
            "settings_at_event": self._recovery_settings(),
            "physical_z": "unknown",
        }

    def _record_failure(self, event):
        if self.failure is None:
            try:
                self.failure = self._failure_record(event)
            except Exception:
                logging.exception("COSMOS recovery could not capture the print failure")
                return
            if self.failure is not None:
                logging.info("COSMOS_RECOVERY_CHECKPOINT %s", json.dumps(self.failure))

    def get_status(self, eventtime):
        status = {"checkpoint": self.checkpoint, "failure": self.failure}
        if self.outage is not None:
            status["outage_recorder"] = self.outage.get_status(eventtime)
        return status


def load_config(config):
    return CosmosRecoveryCapture(config)
