# SPDX-License-Identifier: GPL-3.0-only
"""Supervised Z references for recovery on the CC1 optical-endstop hardware."""

import math


OPTICAL_GAP_RESERVE = .5
MAX_OPTICAL_TRAVEL = 12.
MAX_FRAME_CORRECTION = 2.
OPTICAL_BACKOFF = 1.
OPTICAL_REPEAT_TOLERANCE = .05
MAX_TAP_TRAVEL = 8.
TAP_OVERRUN = .2
TAP_REPEAT_TOLERANCE = .05
TAP_PULLBACK = .4


class RecoveryZ:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        machine = config.getsection("printer")
        z = config.getsection("stepper_z")
        if machine.get("kinematics") != "corexy" or z.get("endstop_pin") != "PG8":
            raise config.error("cosmos_recovery_z requires the CC1 CoreXY optical Z endstop")
        if any(config.has_section(section) for section in
               ("skew_correction", "z_thermal_adjust", "axis_twist_compensation")):
            raise config.error("cosmos_recovery_z does not support additional coordinate transforms")
        self.tap_temperature = config.getfloat("tap_max_temperature", 150., minval=25., maxval=170.)
        self.toolhead = self.rail = self.stepper = self.endstop = None
        self._invalidate()
        self.printer.register_event_handler("klippy:connect", self._connect)
        self.printer.register_event_handler("stepper_enable:motor_off", self._invalidate)
        self.printer.register_event_handler("klippy:shutdown", self._invalidate)
        self.printer.register_event_handler("homing:home_rails_begin", self._home_begin)
        self.printer.register_event_handler("homing:home_rails_end", self._home_end)
        self.gcode.register_command("RECOVERY_HOME_Z", self.cmd_RECOVERY_HOME_Z,
                                    desc="Acquire the CC1 optical Z reference on a verified stationary XY corridor")
        self.gcode.register_command("RECOVERY_PROBE_BED", self.cmd_RECOVERY_PROBE_BED,
                                    desc="Measure repeatable nozzle contact over verified bare build plate")

    def _invalidate(self):
        self.trigger_step = None
        self.recovery_pose = None
        self.last_tap = None

    def _connect(self):
        self.toolhead = self.printer.lookup_object("toolhead")
        self.rail = self.toolhead.get_kinematics().rails[2]
        steppers, switches = self.rail.get_steppers(), self.rail.get_endstops()
        if len(steppers) != 1 or len(switches) != 1 or self.rail.get_homing_info().positive_dir:
            raise self.printer.config_error("Unsupported optical Z rail for COSMOS recovery")
        self.stepper, (self.endstop, self.switch_name) = steppers[0], switches[0]
        if self.endstop.get_steppers() != [self.stepper]:
            raise self.printer.config_error("COSMOS recovery requires an optical switch attached only to Z")
        enable = self.printer.lookup_object("stepper_enable")
        for stepper in self.toolhead.get_kinematics().get_steppers():
            callback = self._z_enable_changed if stepper is self.stepper else self._xy_enable_changed
            enable.lookup_enable(stepper.get_name()).register_state_callback(callback)

    def _z_enable_changed(self, print_time, enabled):
        if not enabled:
            self.toolhead.get_kinematics().clear_homing_state("z")
            self._invalidate()

    def _xy_enable_changed(self, print_time, enabled):
        if not enabled:
            self.toolhead.get_kinematics().clear_homing_state("xy")
            self.recovery_pose = self.last_tap = None

    def _home_begin(self, homing, rails):
        # Any regular home invalidates the recovery tap authorization.
        self.recovery_pose = self.last_tap = None
        if self.rail in rails:
            self.trigger_step = None

    def _home_end(self, homing, rails):
        if self.rail in rails and homing.homing_successful:
            self.trigger_step = homing.trigger_mcu_pos.get(self.stepper.get_name())

    def optical_reference(self, eventtime):
        if self.trigger_step is None or "z" not in self.toolhead.get_status(eventtime)["homed_axes"]:
            return None
        configured = self.rail.get_homing_info().position_endstop
        # The native MCU step counter stays in the same frame when PROBE HOME=Z
        # rebases the toolhead coordinate. Preserve the effective print datum.
        delta = (self.stepper.get_mcu_position() - self.trigger_step) * self.stepper.get_step_dist()
        effective = self.stepper.get_commanded_position() - delta
        if not math.isfinite(effective) or abs(effective - configured) > MAX_FRAME_CORRECTION:
            return None
        return {"switch_z": effective, "configured_z": configured}

    def get_status(self, eventtime):
        return {"optical_reference": self.optical_reference(eventtime), "bare_bed_tap": self.last_tap}

    def _idle_pose(self, gcmd):
        def idle():
            return (not self.printer.is_shutdown()
                    and not self.printer.lookup_object("virtual_sdcard").is_active()
                    and self.printer.lookup_object("print_stats").state not in ("printing", "paused")
                    and not self.printer.lookup_object("pause_resume").is_paused)

        if not idle() or self.printer.get_start_args().get("debuginput") is not None:
            raise gcmd.error("Recovery Z requires an idle printer and a live optical or load-cell input")
        self.printer.lookup_object("manual_probe").verify_no_manual_probe()
        self.toolhead.wait_moves()
        if not idle():
            raise gcmd.error("Printer state changed while preparing the recovery move")
        mesh = self.printer.lookup_object("bed_mesh", None)
        if mesh is not None and mesh.get_mesh() is not None:
            raise gcmd.error("Clear the active mesh before establishing a recovery Z reference")
        return list(self.toolhead.get_position())

    @staticmethod
    def _number(gcmd, name, default=None):
        value = gcmd.get_float(name) if default is None else gcmd.get_float(name, default)
        if not math.isfinite(value):
            raise gcmd.error(f"{name} must be finite")
        return value

    def cmd_RECOVERY_HOME_Z(self, gcmd):
        if gcmd.get("CONFIRM", "") != "BARE_PLATE_AND_CLEAR_SWEEP":
            raise gcmd.error("Verify bare plate and clearance for the whole stationary-XY descent")
        gap = self._number(gcmd, "GAP_MIN")
        travel = self._number(gcmd, "TRAVEL")
        hi = self.rail.get_homing_info()
        configured = hi.position_endstop
        restored = self._number(gcmd, "SWITCH_Z", configured)
        lo, upper = self.rail.get_range()
        if (not 0 < travel <= min(MAX_OPTICAL_TRAVEL, gap - OPTICAL_GAP_RESERVE)
                or abs(restored - configured) > MAX_FRAME_CORRECTION
                or not lo <= restored <= upper or configured + travel > upper):
            raise gcmd.error("Optical descent or restored switch coordinate exceeds the recovery bounds")
        start = self._idle_pose(gcmd)
        if self.endstop.query_endstop(self.toolhead.get_last_move_time()):
            raise gcmd.error("The optical switch is already triggered; a fresh edge is required")
        start[2] = configured + travel

        from .homing import HomingMove

        self._invalidate()
        kin = self.toolhead.get_kinematics()
        succeeded = False
        try:
            # A temporary coordinate allows just this bounded relative move.
            self.toolhead.set_position(start, homing_axes="z")
            speed = min(hi.second_homing_speed, 2.)

            def seek(from_z):
                target = list(self.toolhead.get_position())
                target[2] = configured
                hmove = HomingMove(self.printer, [(self.endstop, self.switch_name)], self.toolhead, gcmd)
                triggered = hmove.homing_move(target, speed, probe_pos=True)
                self.toolhead.wait_moves()
                if (hmove.check_no_movement() is not None
                        or not self.endstop.query_endstop(self.toolhead.get_last_move_time())
                        or not configured <= triggered[2] < from_z):
                    raise gcmd.error("Could not verify a fresh optical Z transition inside the descent")
                return triggered[2], hmove.stepper_positions[0].trig_pos

            first, _ = seek(start[2])
            backoff = first + OPTICAL_BACKOFF
            if backoff > start[2]:
                raise gcmd.error("No room to repeat the optical transition within the verified sweep")
            self.toolhead.manual_move([None, None, backoff], speed)
            self.toolhead.wait_moves()
            if self.endstop.query_endstop(self.toolhead.get_last_move_time()):
                raise gcmd.error("Optical switch stayed triggered after the bounded backoff")
            second, step = seek(backoff)
            if abs(first - second) > OPTICAL_REPEAT_TOLERANCE:
                raise gcmd.error("Optical Z transitions disagree")
            halt = self.toolhead.get_position()
            z = restored + (halt[2] - second)
            if not lo <= z <= upper:
                raise gcmd.error("Optical halt fell outside calibrated Z travel")
            final = list(halt)
            final[2] = z
            self.toolhead.set_position(final, homing_axes="z")
            self.trigger_step = step
            self.recovery_pose = self._pose_token()
            succeeded = True
        finally:
            if not succeeded:
                kin.clear_homing_state("z")
                self._invalidate()
        gcmd.respond_info(f"Optical Z referenced at switch Z{restored:.4f}; XY was stationary")

    def _pose_token(self):
        return (tuple(self.toolhead.get_position()[:3]),
                tuple(stepper.get_mcu_position() for stepper in self.toolhead.get_kinematics().get_steppers()))

    def cmd_RECOVERY_PROBE_BED(self, gcmd):
        if gcmd.get("CONFIRM", "") != "CLEAN_NOZZLE_BARE_PLATE_AND_CLEAR_SWEEP":
            raise gcmd.error("Confirm a clean nozzle, bare plate, and whole-assembly clearance through the tap")
        start = self._idle_pose(gcmd)
        eventtime = self.reactor.monotonic()
        axes = self.toolhead.get_status(eventtime)["homed_axes"]
        known_xy = "x" in axes and "y" in axes
        apply = gcmd.get_int("APPLY", 0, minval=0, maxval=1)
        if apply and not known_xy:
            raise gcmd.error("Applying a bed reference requires known XY at the original bed reference point")
        if (self.recovery_pose is None or self.recovery_pose != self._pose_token()
                or self.optical_reference(eventtime) is None):
            raise gcmd.error("A successful optical recovery at this same pose is required")
        temperature, target = self.toolhead.get_extruder().get_heater().get_temp(eventtime)
        if not 0. < temperature <= self.tap_temperature or not 0. <= target <= self.tap_temperature:
            raise gcmd.error("Let the clean nozzle stabilize at a qualified probing temperature")
        contact = self._number(gcmd, "EXPECTED_Z")
        floor = contact - TAP_OVERRUN
        lo, hi = self.rail.get_range()
        if not lo <= floor < contact < start[2] <= hi or start[2] - floor > MAX_TAP_TRAVEL:
            raise gcmd.error("Expected bare-plate contact is outside the bounded tap window")

        # Pin input to the stock load-cell wrapper. Keep activation macros and
        # user-supplied force and pullback overrides out of this move.
        settings = self.printer.lookup_object("configfile").get_status(eventtime)["config"]
        config = settings.get("load_cell_probe", {})
        if (config.get("sensor_type") != "hx711s"
                or any(config.get(key) for key in ("activate_gcode", "deactivate_gcode"))
                or not 0 < float(config.get("force_safety_limit", 2000)) <= 2000):
            raise gcmd.error("This recovery tap requires the stock CC1 load cell without activation moves")
        probe = self.printer.lookup_object("load_cell_probe").get_endstop()
        tapcmd = self.gcode.create_gcode_command("PROBE", "RECOVERY_PROBE_BED", {
            "PULLBACK_DISTANCE": str(TAP_PULLBACK), "PULLBACK_SPEED": "1.0", "DISABLE_PULLBACK_MOVE": "0",
        })
        self.recovery_pose = self.last_tap = None
        samples = []
        succeeded = False
        try:
            for _ in range(2):
                target_pos = list(self.toolhead.get_position())
                target_pos[2] = floor
                measured, valid = probe.probing_move(target_pos, 1., tapcmd)
                if not valid or not math.isfinite(measured[2]) or abs(measured[2] - contact) > TAP_OVERRUN:
                    raise gcmd.error("Bare-bed contact was invalid or outside the expected Z window")
                samples.append(measured[2])
                self.toolhead.manual_move([None, None, start[2]], 2.)
                self.toolhead.wait_moves()
            if abs(samples[0] - samples[1]) > TAP_REPEAT_TOLERANCE:
                raise gcmd.error("Bare-bed taps disagree")
            measured = sum(samples) / len(samples)
            correction = contact - measured
            if apply:
                final = list(self.toolhead.get_position())
                final[2] += correction
                if not lo <= final[2] <= hi:
                    raise gcmd.error("Corrected bare-bed reference exceeds live Z travel")
                self.toolhead.set_position(final, homing_axes="z")
            succeeded = True
        finally:
            if not succeeded:
                self.toolhead.get_kinematics().clear_homing_state("z")
                self._invalidate()
        self.last_tap = {"contact_z": measured, "expected_z": contact, "residual": -correction,
                         "applied_z_correction": correction if apply else None, "samples": samples,
                         "xy": start[:2] if known_xy else None}
        gcmd.respond_info(f"Bare plate contact Z{measured:.4f}; difference from expected Z {-correction:+.4f} mm")


def load_config(config):
    return RecoveryZ(config)
