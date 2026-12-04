# SPDX-License-Identifier: GPL-3.0-only
"""Exercise the certified predicate through the CC1 preview adapters."""

from configparser import RawConfigParser
from dataclasses import replace
from fractions import Fraction
from itertools import pairwise, product
import math
from pathlib import Path
from random import Random
import sys
import unittest


files = Path(__file__).resolve().parents[1] / "meta-opencentauri/recipes-apps"
sys.path.insert(0, str(files / "moonraker/files"))
from recovery_clearance import (
    Box, Component, Profile, collision_zones, g28_clearance, logical_route_profile, plan_check, route_verdict,
)


def slab_hit(box, start, end):
    """Independent closed interval oracle in the segment's time parameter."""
    first, last = Fraction(0), Fraction(1)
    for a, b, low, high in zip(start, end, box.low, box.high):
        if low == -math.inf and high == math.inf:
            continue
        a, b, low, high = map(Fraction, (a, b, low, high))
        if a == b:
            if not low <= a <= high:
                return False
        else:
            left, right = sorted(((low - a) / (b - a), (high - a) / (b - a)))
            first, last = max(first, left), min(last, right)
    return first <= last


def stock_settings():
    macros = RawConfigParser(strict=False, inline_comment_prefixes=(";", "#"))
    macros.read(files / "klipper/files/shared-macros.cfg", encoding="utf-8")

    settings = {
        "homing_override": {"gcode": macros["homing_override"]["gcode"], "axes": "XYZ"},
        "gcode_macro _load_default_bed_mesh": {"gcode": macros["gcode_macro _LOAD_DEFAULT_BED_MESH"]["gcode"]},
        "printer": {"kinematics": "corexy"},
    }
    rails = ((-2., 256., 256., 20., "tmc2209_stepper_x:virtual_endstop", True, True),
             (-2., 265., -2., 30., "tmc2209_stepper_y:virtual_endstop", True, False),
             (-4., 258., 4.89, 10., "PG8", False, False))
    for axis, (lo, hi, end, back, pin, stall, positive) in zip("xyz", rails):
        settings[f"stepper_{axis}"] = dict(position_min=lo, position_max=hi, position_endstop=end,
                                           homing_retract_dist=back, min_home_dist=back,
                                           endstop_pin=pin, use_sensorless_homing=stall,
                                           homing_positive_dir=positive)
    return settings


def profile():
    return Profile("CC1 fixture", "synthetic geometry", Box((-2, -2, -4), (256, 265, 258)),
                   Box((3, 3, 2), (250, 250, 258)), (1, 1, 1),
                   (Component("head", Box((-1, -1, 0), (1, 1, 10))),
                    Component("gantry", Box((-2, -1, 20), (256, 1, 35)), x_fixed=True)), (), 4, None)


class TestClearance(unittest.TestCase):
    def test_strict_contact_and_diagonal_separation(self):
        box = Box((1., 1., 1.), (2., 2., 2.))
        self.assertTrue(box.hits_segment((0., 3., 1.), (3., 0., 1.)))
        self.assertTrue(box.hits_segment((0., 2., 2.), (3., 2., 2.)))
        self.assertTrue(box.hits_segment((2., 2., 2.), (2., 2., 2.)))
        self.assertFalse(box.hits_segment((0., 2., 1.), (2., -.125, 1.)))
        self.assertFalse(box.hits_segment((0., math.nextafter(2., math.inf), 2.),
                                          (3., math.nextafter(2., math.inf), 2.)))
        self.assertFalse(box.hits_segment((0., 2., 2.), (0., 2., 2.)))

    def test_against_exact_slab_oracle_with_finite_and_fixed_x_boxes(self):
        random = Random(94781)
        def point():
            return tuple(random.randint(-31, 31) / random.choice((1, 4, 7)) for _ in range(3))
        for n in range(1024):
            p, q, start, end = point(), point(), point(), point()
            low, high = tuple(map(min, p, q)), tuple(map(max, p, q))
            if n % 3 == 0:
                low, high = (-math.inf, *low[1:]), (math.inf, *high[1:])
            box = Box(low, high)
            self.assertEqual(box.hits_segment(start, end), slab_hit(box, start, end), (box, start, end))

    def test_configuration_space_rounds_away_from_contact(self):
        obstacle = Box((.3, -.21, .11), (.52, .07, .16))
        body = Component("head", Box((-.09, -.07, .02), (.2, .08, .13)))
        margins = (.1, .11, .023)
        zone = body.forbidden(obstacle, margins)
        for axis in range(3):
            lo = Fraction(obstacle.low[axis]) - Fraction(body.box.high[axis]) - Fraction(margins[axis])
            hi = Fraction(obstacle.high[axis]) - Fraction(body.box.low[axis]) + Fraction(margins[axis])
            self.assertLessEqual(Fraction(zone.low[axis]), lo)
            self.assertGreaterEqual(Fraction(zone.high[axis]), hi)

    def test_mesh_budget_only_tightens_travel_and_enlarges_vertical_margin(self):
        limits = profile()
        mesh = {"mesh_matrix": [[-.21, .16], [-.02, .07]], "profile_name": "synthetic"}
        settings = {"bed_mesh": {"fade_start": 1., "fade_end": 10., "fade_target": .18}}
        adjusted = logical_route_profile(limits, mesh, settings)
        low = Fraction(-.21) - Fraction(.005001)
        high = Fraction(.18) + Fraction(.005001)
        self.assertGreaterEqual(Fraction(adjusted.travel.low[2]), Fraction(limits.travel.low[2]) - low)
        self.assertLessEqual(Fraction(adjusted.travel.high[2]), Fraction(limits.travel.high[2]) - high)
        self.assertGreaterEqual(Fraction(adjusted.margin[2]), Fraction(limits.margin[2]) + high - low)

    def test_g28_requires_an_explicit_trusted_z_and_checks_the_stock_route(self):
        for reachable, separated in product((False, True), repeat=2):
            self.assertEqual(route_verdict(False, reachable, separated), "unknown")
        limits = profile()
        part = Box((50, 50, 0), (200, 220, 1))
        start = (15., 128., 2.)
        self.assertTrue(g28_clearance(limits, part, start, {}).startswith("Unknown."))
        self.assertTrue(g28_clearance(limits, part, start, {}, physical_z_trusted=1).startswith("Unknown."))
        settings = stock_settings()
        self.assertIn("11 nominal moves clear", g28_clearance(limits, part, start, settings, physical_z_trusted=True))
        tall = Box(part.low, (200, 220, 25))
        self.assertIn("Blocked in model", g28_clearance(limits, tall, start, settings, physical_z_trusted=True))
        self.assertIn("Outside live travel", g28_clearance(limits, part, (15., 128., 254.), settings,
                                                            physical_z_trusted=True))
        settings["homing_override"]["gcode"] += "\nG1 Z1"
        self.assertTrue(g28_clearance(limits, part, start, settings, physical_z_trusted=True).startswith("Unknown."))

    def test_check_spot_route_has_no_colliding_link_and_ends_clear_of_print(self):
        limits = profile()
        part = Box((50, 50, 0), (200, 220, 1))
        start = (128., 128., 10.)
        result = plan_check(limits, part, start, 2.)
        route = result["route_xyz"]
        self.assertEqual(route[0], start)
        self.assertEqual(route[-1], result["check_xyz"])
        self.assertEqual(route[-1][2], 2.)
        for a, b in pairwise(route):
            self.assertTrue(limits.travel.contains(a) and limits.travel.contains(b))
            for _, zone in collision_zones(limits, part):
                self.assertFalse(slab_hit(zone, a, b))
        x, y, _ = route[-1]
        self.assertFalse(46. <= x <= 204. and 46. <= y <= 224.)

    def test_direct_profile_cannot_plan_a_check_point_outside_travel(self):
        limits = replace(profile(), travel=Box((0, 0, 0), (10, 10, 10)),
                         check_area=Box((20, 0, 2), (30, 10, 10)))
        part = Box((1, 1, 0), (2, 2, 1))
        self.assertNotIn("route_xyz", plan_check(limits, part, (5., 5., 5.), 2.))


if __name__ == "__main__":
    unittest.main()
