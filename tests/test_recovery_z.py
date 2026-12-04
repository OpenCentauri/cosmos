# SPDX-License-Identifier: GPL-3.0-only
"""Host-only fixtures for bounded optical motion and a supervised load-cell check."""

from importlib import import_module
import math
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest


files = Path(__file__).resolve().parents[1] / "meta-opencentauri/recipes-apps/klipper/files"
package = ModuleType("recovery_z_fixture")
package.__path__ = [str(files)]
sys.modules[package.__name__] = package
RecoveryZ = import_module(f"{package.__name__}.cosmos_recovery_z").RecoveryZ


class Gcode:
    error = ValueError

    def __init__(self, **arguments):
        self.arguments = arguments
        self.messages = []

    def get(self, key, default=None):
        return self.arguments.get(key, default)

    def get_float(self, key, default=None):
        return float(self.get(key, default))

    def get_int(self, key, default, minval, maxval):
        value = int(self.get(key, default))
        if not minval <= value <= maxval:
            raise self.error("integer out of bounds")
        return value

    def respond_info(self, message):
        self.messages.append(message)


class Machine:
    def __init__(self, test):
        self.axes = set("xy")
        self.position = [15., 128., 0., 9.]
        self.steps = 10000
        self.state = "error"
        self.manual_probe_active = False
        self.asserted = False
        self.temperature = (100., 0.)
        self.trigger_distances = [2., 1.01]
        self.tap_readings = [(.015, True), (.025, True)]
        self.reconstruct_xy = False
        self.moves = []
        self.commands = {}
        self.handlers = {}
        self.synthetic = None
        self.stepper = SimpleNamespace(get_name=lambda: "stepper_z", get_mcu_position=lambda: self.steps,
                                       get_step_dist=lambda: .0025, get_commanded_position=lambda: self.position[2])
        self.switch = SimpleNamespace(get_steppers=lambda: [self.stepper], query_endstop=lambda _: self.asserted)
        self.rail = SimpleNamespace(get_steppers=lambda: [self.stepper], get_endstops=lambda: [(self.switch, "stepper_z")],
                                    get_range=lambda: (-4., 258.),
                                    get_homing_info=lambda: SimpleNamespace(
                                        position_endstop=4.89, positive_dir=False, second_homing_speed=2.))
        x_stepper = SimpleNamespace(get_name=lambda: "stepper_x", get_mcu_position=lambda: 100)
        self.kin = SimpleNamespace(rails=[None, None, self.rail], get_steppers=lambda: [x_stepper, self.stepper],
                                   clear_homing_state=lambda axes: self.axes.difference_update(axes))
        self.objects = {
            "gcode": SimpleNamespace(register_command=lambda key, fn, **_: self.commands.update({key: fn}),
                                     create_gcode_command=self.create_gcode),
            "toolhead": self,
            "stepper_enable": SimpleNamespace(lookup_enable=lambda name:
                SimpleNamespace(register_state_callback=lambda cb: self.handlers.update({name: cb}))),
            "virtual_sdcard": SimpleNamespace(is_active=lambda: False),
            "print_stats": self,
            "pause_resume": SimpleNamespace(is_paused=False),
            "bed_mesh": SimpleNamespace(get_mesh=lambda: None),
            "manual_probe": SimpleNamespace(verify_no_manual_probe=self.verify_no_manual_probe),
            "configfile": SimpleNamespace(get_status=lambda _: {"config": {"load_cell_probe": {
                "sensor_type": "hx711s",
            }}}),
            "load_cell_probe": SimpleNamespace(get_endstop=lambda: SimpleNamespace(probing_move=self.tap)),
        }
        self.printer = SimpleNamespace(
            get_reactor=lambda: SimpleNamespace(monotonic=lambda: 1.),
            lookup_object=self.objects.get, register_event_handler=self.handlers.__setitem__,
            get_start_args=lambda: {}, config_error=ValueError, is_shutdown=lambda: False,
        )
        config = SimpleNamespace(
            get_printer=lambda: self.printer, getsection=lambda _: SimpleNamespace(
                get={"kinematics": "corexy", "endstop_pin": "PG8"}.get),
            has_section=lambda _: False, getfloat=lambda _, default, **__: default, error=ValueError,
        )
        self.z = RecoveryZ(config)
        self.handlers["klippy:connect"]()
        homing = ModuleType(f"{package.__name__}.homing")
        homing.HomingMove = self.make_homing
        sys.modules[homing.__name__] = homing
        test.addCleanup(sys.modules.pop, homing.__name__)

    def get_position(self):
        return self.position.copy()

    def get_status(self, _):
        return {"homed_axes": "".join(sorted(self.axes))}

    def get_kinematics(self):
        return self.kin

    def get_extruder(self):
        return SimpleNamespace(get_heater=lambda: SimpleNamespace(get_temp=lambda _: self.temperature))

    def get_last_move_time(self):
        return 1.

    def wait_moves(self):
        pass

    def verify_no_manual_probe(self):
        if self.manual_probe_active:
            raise ValueError("Manual probe is active")

    def set_position(self, target, homing_axes=""):
        if target[:2] != self.position[:2] or target[3:] != self.position[3:]:
            raise AssertionError("Recovery changed XY or E")
        self.position = target.copy()
        self.axes.update(homing_axes)

    def move_z(self, z):
        self.steps += round((z - self.position[2]) / .0025)
        self.position[2] = z

    def manual_move(self, target, speed):
        assert target[:2] == [None, None]
        self.moves.append(("lift", tuple(target), speed))
        self.move_z(target[2])
        self.asserted = False

    def make_homing(self, printer, endstops, toolhead, gcmd):
        assert printer is self.printer and toolhead is self and endstops == [(self.switch, "stepper_z")]
        result = SimpleNamespace(check_no_movement=lambda: None, stepper_positions=[])

        def seek(target, speed, *, probe_pos):
            assert probe_pos and target[:2] == self.position[:2] and target[3:] == self.position[3:]
            self.moves.append(("optical", tuple(target), speed))
            distance = self.trigger_distances.pop(0)
            if distance is None:
                self.move_z(target[2])
                raise gcmd.error("No trigger")
            self.move_z(self.position[2] - distance)
            if self.reconstruct_xy:
                self.position[0] = math.nextafter(self.position[0], math.inf)
            result.stepper_positions = [SimpleNamespace(trig_pos=self.steps)]
            self.asserted = True
            return self.get_position()

        result.homing_move = seek
        return result

    def create_gcode(self, name, line, parameters):
        self.synthetic = parameters
        return Gcode(**parameters)

    def tap(self, target, speed, gcmd):
        assert gcmd.get("FORCE_SAFETY_LIMIT") is None
        assert target[:2] == self.position[:2] and target[3:] == self.position[3:]
        self.moves.append(("probe", tuple(target), speed))
        measured, valid = self.tap_readings.pop(0)
        self.move_z(measured + .4)
        if self.reconstruct_xy:
            self.position[0] = math.nextafter(self.position[0], math.inf)
        return [*self.position[:2], measured], valid

    def optical(self, **kwargs):
        params = dict(CONFIRM="BARE_PLATE_AND_CLEAR_SWEEP", GAP_MIN=4.0, TRAVEL=3.0)
        self.commands["RECOVERY_HOME_Z"](Gcode(**(params | kwargs)))

    def bed_tap(self, **kwargs):
        params = dict(CONFIRM="CLEAN_NOZZLE_BARE_PLATE_AND_CLEAR_SWEEP", EXPECTED_Z=0.)
        self.commands["RECOVERY_PROBE_BED"](Gcode(**(params | kwargs)))


class TestRecoveryZ(unittest.TestCase):
    def test_two_optical_edges_and_taps_change_only_z(self):
        machine = Machine(self)
        machine.optical(SWITCH_Z=4.85)
        self.assertEqual([m[0] for m in machine.moves], ["optical", "lift", "optical"])
        self.assertEqual(machine.position, [15., 128., 4.85, 9.])
        self.assertEqual(machine.z.optical_reference(1.), {"switch_z": 4.85, "configured_z": 4.89})
        machine.bed_tap(APPLY=1)
        self.assertEqual(machine.position, [15., 128., 4.83, 9.])
        reading = machine.z.get_status(1.)["bare_bed_tap"]
        self.assertAlmostEqual(reading["applied_z_correction"], -.02)
        self.assertEqual(reading["xy"], [15., 128.])
        self.assertTrue(all(m[1][2] == -.2 for m in machine.moves if m[0] == "probe"))
        self.assertEqual(machine.synthetic["DISABLE_PULLBACK_MOVE"], "0")

    def test_requires_idle_clearance_and_an_open_switch(self):
        machine = Machine(self)
        machine.state = "paused"
        with self.assertRaisesRegex(ValueError, "idle"):
            machine.optical()
        machine.state = "error"
        with self.assertRaisesRegex(ValueError, "bounds"):
            machine.optical(GAP_MIN=3.2)
        with self.assertRaisesRegex(ValueError, "finite"):
            machine.optical(TRAVEL="nan")
        machine.asserted = True
        with self.assertRaisesRegex(ValueError, "already triggered"):
            machine.optical()
        self.assertEqual(machine.moves, [])
        self.assertNotIn("z", machine.axes)

    def test_respects_native_manual_probe_guard(self):
        machine = Machine(self)
        machine.manual_probe_active = True
        with self.assertRaisesRegex(ValueError, "Manual probe is active"):
            machine.optical()
        self.assertEqual(machine.moves, [])

    def test_failure_revokes_provisional_z(self):
        machine = Machine(self)
        machine.trigger_distances[0] = None
        with self.assertRaisesRegex(ValueError, "No trigger"):
            machine.optical()
        self.assertIsNone(machine.z.optical_reference(1.))
        self.assertNotIn("z", machine.axes)

    def test_disagreeing_edges_do_not_home_z(self):
        machine = Machine(self)
        machine.trigger_distances[1] = 1.08
        with self.assertRaisesRegex(ValueError, "transitions disagree"):
            machine.optical()
        self.assertNotIn("z", machine.axes)

    def test_refreshes_stationary_xy_after_native_coordinate_reconstruction(self):
        machine = Machine(self)
        machine.axes.clear()
        machine.reconstruct_xy = True
        machine.optical()
        self.assertEqual(machine.axes, {"z"})
        machine.bed_tap()
        self.assertIsNone(machine.z.last_tap["xy"])

    def test_tap_rejects_changed_pose_hot_nozzle_and_invalid_contact(self):
        machine = Machine(self)
        machine.optical()
        machine.position[0] = 16.
        with self.assertRaisesRegex(ValueError, "same pose"):
            machine.bed_tap()
        machine.position[0] = 15.
        machine.temperature = (155., 0.)
        with self.assertRaisesRegex(ValueError, "probing temperature"):
            machine.bed_tap()
        machine.temperature = (100., 0.)
        machine.tap_readings[0] = (.02, False)
        with self.assertRaisesRegex(ValueError, "invalid"):
            machine.bed_tap()
        self.assertNotIn("z", machine.axes)
        self.assertIsNone(machine.z.get_status(1.)["bare_bed_tap"])

    def test_normal_home_capture_tracks_rebased_frame_and_z_disable(self):
        machine = Machine(self)
        machine.axes.add("z")
        machine.position[2] = 4.89
        homing = SimpleNamespace(homing_successful=True, trigger_mcu_pos={"stepper_z": machine.steps})
        machine.handlers["homing:home_rails_begin"](homing, [machine.rail])
        machine.handlers["homing:home_rails_end"](homing, [machine.rail])
        machine.position[2] -= .23
        machine.move_z(15.)
        reference = machine.z.get_status(1.)["optical_reference"]
        self.assertAlmostEqual(reference["switch_z"], 4.66)
        machine.handlers["stepper_z"](1., False)
        self.assertIsNone(machine.z.optical_reference(1.))
        self.assertNotIn("z", machine.axes)

    def test_disabling_a_corexy_motor_invalidates_the_tap_pose(self):
        machine = Machine(self)
        machine.optical()
        machine.handlers["stepper_x"](1., False)
        self.assertEqual(machine.axes, {"z"})
        self.assertIsNotNone(machine.z.optical_reference(1.))
        with self.assertRaisesRegex(ValueError, "same pose"):
            machine.bed_tap()
