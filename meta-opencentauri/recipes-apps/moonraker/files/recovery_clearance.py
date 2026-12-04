"""Offline CC1 recovery placement preview. This module sends no printer commands."""

import argparse
from dataclasses import dataclass, replace
from fractions import Fraction
from hashlib import sha256
from itertools import combinations, pairwise, product
import json
import math
from pathlib import Path
import re

if __package__:
    from . import moonraker_print_recovery as recovery
else:
    import moonraker_print_recovery as recovery


Point = tuple[float, float, float]
CLEARANCE_STEP = 0.25
UNKNOWN_Z = 'Unknown. The physical Z reference has not been verified.'


# BEGIN LEAN KERNEL
def projection_separates(start, finish, lower, upper):
    return (start < lower and finish < lower) or (upper < start and upper < finish)


_ROUTE_VERDICTS = ('unknown', 'unknown', 'unknown', 'unknown', 'outside', 'outside', 'blocked', 'clear')
# END LEAN KERNEL


def route_verdict(z_trusted, in_travel, separated):
    return _ROUTE_VERDICTS[4 * (z_trusted is True) + 2 * bool(in_travel) + bool(separated)]


def point(values) -> Point:
    if not isinstance(values, (list, tuple)) or len(values) != 3:
        raise ValueError('Expected three finite XYZ values.')
    result = tuple(float(value) for value in values)
    if not all(math.isfinite(value) for value in result):
        raise ValueError('Expected three finite XYZ values.')
    return result


@dataclass(frozen=True)
class Box:
    low: Point
    high: Point

    def __post_init__(self):
        if any(lo > hi for lo, hi in zip(self.low, self.high)):
            raise ValueError('Box minimum must not exceed its maximum.')

    @classmethod
    def from_json(cls, data):
        return cls(point(data['min']), point(data['max']))

    def contains(self, p):
        return all(lo <= value <= hi for lo, value, hi in zip(self.low, p, self.high))

    def hits_segment(self, start, end):
        """A closed segment is clear only with a strict separating axis."""
        axes = tuple(zip(start, end, self.low, self.high))
        if any(projection_separates(*axis) for axis in axes):
            return False
        # Cross the segment direction with each box edge direction. A normal
        # with a nonzero component on an unbounded axis cannot separate it.
        moving = tuple(axis for axis in axes if axis[0] != axis[1] and
                       math.isfinite(axis[2]) and math.isfinite(axis[3]))
        for first, second in combinations(moving, 2):
            a0, b0, lo0, hi0 = map(Fraction, first)
            a1, b1, lo1, hi1 = map(Fraction, second)
            n0, n1 = b1 - a1, a0 - b0
            lower = n0 * (lo0 if n0 > 0 else hi0) + n1 * (lo1 if n1 > 0 else hi1)
            upper = n0 * (hi0 if n0 > 0 else lo0) + n1 * (hi1 if n1 > 0 else lo1)
            if projection_separates(n0 * a0 + n1 * a1, n0 * b0 + n1 * b1, lower, upper):
                return False
        return True

    def as_json(self):
        return {'min': self.low, 'max': self.high}


@dataclass(frozen=True)
class Component:
    name: str
    box: Box
    x_fixed: bool = False

    def forbidden(self, obstacle, margin):
        """Return nozzle positions whose translating component could hit an obstacle."""
        # Expand after each binary64 subtraction so rounding cannot erase a
        # sliver of the exact configuration-space obstacle.
        low = [math.nextafter(math.nextafter(a - b, -math.inf) - padding, -math.inf)
               for a, b, padding in zip(obstacle.low, self.box.high, margin)]
        high = [math.nextafter(math.nextafter(a - b, math.inf) + padding, math.inf)
                for a, b, padding in zip(obstacle.high, self.box.low, margin)]
        if self.x_fixed:
            if not low[0] <= 0 <= high[0]:
                return None
            low[0], high[0] = -math.inf, math.inf
        return Box(tuple(low), tuple(high))


@dataclass(frozen=True)
class Profile:
    label: str
    evidence: str
    travel: Box
    check_area: Box
    margin: Point
    components: tuple[Component, ...]
    obstacles: tuple[Box, ...]
    check_radius: float
    optical_reference: Point | None

    @classmethod
    def from_json(cls, data):
        travel = Box.from_json(data['travel'])
        check_area = Box.from_json(data['check_area'])
        margin = point(data['margin_mm'])
        parts = tuple(Component(row['name'], Box.from_json(row), row['frame'] == 'fixed_x')
                      for row in data['components'])
        keepouts = tuple(Box.from_json(row) for row in data.get('additional_keepouts', ()))
        check_radius = float(data.get('check_radius_mm', 6.))
        optical = point(data['optical_reference_xyz']) if 'optical_reference_xyz' in data else None
        if not travel.contains(check_area.low) or not travel.contains(check_area.high):
            raise ValueError('The bare-bed check area must lie within the machine travel limits.')
        if any(value <= 0 for value in margin):
            raise ValueError('A positive clearance allowance is required on each axis.')
        if not parts or len(parts) > 16 or len(keepouts) > 8:
            raise ValueError('Use at most 16 component boxes and 8 additional keepout boxes.')
        if not any(part.box.contains((0., 0., 0.)) and not part.x_fixed for part in parts):
            raise ValueError('Include a moving envelope containing the nozzle tip.')
        if any(row['frame'] not in ('nozzle', 'fixed_x') for row in data['components']):
            raise ValueError('Component frames are nozzle or fixed_x.')
        if not math.isfinite(check_radius) or check_radius <= 0:
            raise ValueError('Use a positive bare-bed check radius.')
        if optical is not None and not travel.contains(optical):
            raise ValueError('The optical reference is outside configured travel.')
        return cls(data['label'], data['evidence'], travel, check_area, margin, parts, keepouts, check_radius, optical)


def motion_bounds(op, start, end, values):
    """Conservative XYZ bounds of a linear move or a supported planar I/J arc."""
    low = [min(a, b) for a, b in zip(start, end)]
    high = [max(a, b) for a, b in zip(start, end)]
    if op in (b'G2', b'G3'):
        cx = start[0] + values.get(b'I', 0.)
        cy = start[1] + values.get(b'J', 0.)
        start_radius = math.hypot(start[0] - cx, start[1] - cy)
        if start_radius <= 1e-9:
            raise ValueError('A deposited arc has no usable I/J center offset.')
        end_dx, end_dy = end[0] - cx, end[1] - cy
        end_radius = math.hypot(end_dx, end_dy)
        radius = max(start_radius, end_radius)
        begin = math.atan2(start[1] - cy, start[0] - cx)
        finish = math.atan2(end_dy, end_dx)
        # Klipper interpolates at the start radius before its final move to the target.
        if end_radius > 1e-9 and end_radius != start_radius:
            scale = start_radius / end_radius
            projected = cx + end_dx * scale, cy + end_dy * scale
            for axis, value in enumerate(projected):
                low[axis], high[axis] = min(low[axis], value), max(high[axis], value)
        sense = -1 if op == b'G2' else 1
        angle = math.remainder(finish - begin, math.tau)
        full_circle = end_radius <= 1e-9 or abs(angle) < 1e-9 or values.get(b'P', 0)
        sweep = math.tau if full_circle else (angle * sense) % math.tau
        for angle, x, y in ((0., cx + radius, cy), (math.pi / 2, cx, cy + radius),
                            (math.pi, cx - radius, cy), (3 * math.pi / 2, cx, cy - radius)):
            if ((angle - begin) * sense) % math.tau <= sweep + 1e-10:
                low[0], low[1] = min(low[0], x), min(low[1], y)
                high[0], high[1] = max(high[0], x), max(high[1], y)
    return low, high


class DepositionBounds:
    def __init__(self, bead_radius):
        if not math.isfinite(bead_radius) or bead_radius <= 0:
            raise ValueError('Specify a positive printed bead radius.')
        self.bead_radius = bead_radius
        self.low = [math.inf, math.inf, 0.]
        self.high = [-math.inf, -math.inf, -math.inf]
        self.error = None

    def add_move(self, op, state, values):
        if self.error or values.get(b'E', 0.) <= 0:
            return
        previous = tuple(state.get(axis) for axis in (b'X', b'Y', b'Z'))
        current = tuple(values.get(axis, old) for axis, old in zip((b'X', b'Y', b'Z'), previous))
        if op in (b'G0', b'G1') and current == previous:
            return
        if None in previous or None in current:
            self.error = 'No complete XYZ position at the start of a deposited move.'
            return
        try:
            low, high = motion_bounds(op, previous, current, values)
        except ValueError as exc:
            self.error = str(exc)
            return
        for axis in range(2):
            self.low[axis] = min(self.low[axis], low[axis] - self.bead_radius)
            self.high[axis] = max(self.high[axis], high[axis] + self.bead_radius)
        self.high[2] = max(self.high[2], high[2])

    def finish(self):
        if self.error or not math.isfinite(self.high[2]):
            raise ValueError(self.error or 'The stop must follow identifiable deposition.')
        return Box(tuple(self.low), tuple(self.high))


def print_bounds(path, offset, bead_radius):
    """Enclose all xy deposition up to the logged byte, including skirts and brim."""
    result = DepositionBounds(bead_radius)
    state = {}
    position = 0
    with path.open('rb') as source:
        for raw in recovery.bounded_lines(source):
            if position == offset:
                break
            position += len(raw)
            if position > offset:
                raise ValueError('The stop must be an exact G-code line boundary.')
            op, args = recovery.command(raw)
            if op not in recovery.MOVES:
                continue
            values = recovery.axes_for(args)
            result.add_move(op, state, values)
            state.update({axis: values[axis] for axis in (b'X', b'Y', b'Z') if axis in values})
    if position != offset:
        raise ValueError('The stop must be an exact G-code line boundary.')
    return result.finish()


def candidate_axis(lo, hi, origin, exclusions):
    candidates = {lo, hi, min(hi, max(lo, origin))}
    for a, b in exclusions:
        candidates.update(value for value in (a - CLEARANCE_STEP, b + CLEARANCE_STEP) if lo <= value <= hi)
    return candidates


def collision_zones(profile, part):
    return tuple((component.name, zone) for component in profile.components for obstacle in (part, *profile.obstacles)
                 if (zone := component.forbidden(obstacle, profile.margin)) is not None)


def bare_plate_exclusions(profile, part):
    gauge_x, gauge_y = (max(padding, profile.check_radius) for padding in profile.margin[:2])
    return tuple((math.nextafter(box.low[0] - gauge_x, -math.inf),
                  math.nextafter(box.high[0] + gauge_x, math.inf),
                  math.nextafter(box.low[1] - gauge_y, -math.inf),
                  math.nextafter(box.high[1] + gauge_y, math.inf)) for box in (part, *profile.obstacles))


def logical_route_profile(profile, mesh, settings):
    """Reserve the machine Z room needed for logical G-code moves under the active mesh."""
    if any(transform in settings for transform in ('skew_correction', 'z_thermal_adjust')):
        raise ValueError('An additional coordinate transform is outside the route model.')
    samples = [float(value) for row in mesh['mesh_matrix'] for value in row]
    if not samples:
        if mesh['profile_name']:
            raise ValueError('The active bed mesh is missing its Z matrix.')
        travel = profile.travel
        padding = 0.
    else:
        if not all(math.isfinite(value) for value in samples):
            raise ValueError('The active bed mesh has invalid Z values.')
        mesh_settings = settings['bed_mesh']
        fade = mesh_settings['fade_end'] > mesh_settings['fade_start']
        # Native mesh moves interpolate between matrix values. Fade can also use a
        # rounded average or a configured target, so include those extrema.
        if fade and mesh_settings.get('fade_target') is not None:
            samples.append(float(mesh_settings['fade_target']))
            if not math.isfinite(samples[-1]):
                raise ValueError('The active bed mesh has an invalid fade target.')
        rounding = .005001 if fade else .000001
        low = min(0., math.nextafter(min(samples) - rounding, -math.inf))
        high = max(0., math.nextafter(max(samples) + rounding, math.inf))
        travel = Box((*profile.travel.low[:2], math.nextafter(profile.travel.low[2] - low, math.inf)),
                     (*profile.travel.high[:2], math.nextafter(profile.travel.high[2] - high, -math.inf)))
        padding = math.nextafter(high - low, math.inf)
    area = Box(tuple(max(a, b) for a, b in zip(profile.check_area.low, travel.low)),
               tuple(min(a, b) for a, b in zip(profile.check_area.high, travel.high)))
    margin_z = math.nextafter(profile.margin[2] + padding, math.inf) if padding else profile.margin[2]
    return replace(profile, travel=travel, check_area=area, margin=(*profile.margin[:2], margin_z))


def g28_clearance(profile, part, start, settings, *, physical_z_trusted=False):
    """Assess the installed COSMOS optical Home All sequence in machine coordinates."""
    if route_verdict(physical_z_trusted, True, True) == 'unknown':
        return UNKNOWN_Z
    start = point(start)
    override = settings['homing_override']
    default_mesh = settings['gcode_macro _load_default_bed_mesh']

    def signature(section):
        body = '\n'.join(line.strip() for line in section['gcode'].splitlines() if line.strip())
        return sha256(body.encode()).hexdigest()

    if (signature(override) != '63d7ba169778668e309fe9e7749fea9527517b8f8f5bafadcb46d759308f8307'
            or signature(default_mesh) != '383ea17eea6e0b2979df5b1cad9dc0dd866c0d87836692dffa4eaf1122f6645d'
            or override['axes'] != 'XYZ' or any(override.get(f'set_position_{axis}') is not None for axis in 'xyz')
            or settings['printer']['kinematics'] != 'corexy'
            or any(transform in settings for transform in ('skew_correction', 'z_thermal_adjust'))):
        return 'Unknown. The installed homing macros differ from the analyzed COSMOS path.'

    rails = [settings[f'stepper_{axis}'] for axis in 'xyz']
    expected = [('tmc2209_stepper_x:virtual_endstop', True, True),
                ('tmc2209_stepper_y:virtual_endstop', True, False), ('PG8', False, False)]
    if any((rail['endstop_pin'], rail['use_sensorless_homing'], rail['homing_positive_dir']) != wiring
           for rail, wiring in zip(rails, expected)):
        return 'Unknown. The installed endstop configuration differs from the analyzed path.'
    ends = point([rail['position_endstop'] for rail in rails])
    backs = point([rail['homing_retract_dist'] for rail in rails])
    seeks = [1.5 * (ends[0] - rails[0]['position_min']),
             1.5 * (rails[1]['position_max'] - ends[1]),
             1.5 * (rails[2]['position_max'] - ends[2])]
    if any(not 0 < back <= seek or back != rail['min_home_dist']
           for back, seek, rail in zip(backs, seeks, rails)):
        return 'Unknown. The installed homing backoffs differ from the analyzed sequence.'
    x, y, z = start
    raised = z + 5
    if raised <= ends[2]:
        return 'Unknown. The modeled 5 mm lift does not reach above the optical switch.'
    right, front, optical = ends
    x_back, y_back = right - backs[0], front + backs[1]
    waypoints = [
        ('initial lift', (x, y, raised)),
        ('first Y approach', (x, front, raised)), ('first Y backoff', (x, y_back, raised)),
        ('X approach', (right, y_back, raised)), ('X backoff', (x_back, y_back, raised)),
        ('second Y approach', (x_back, front, raised)), ('second Y backoff', (x_back, y_back, raised)),
        ('center traverse', (128., 128., raised)), ('first optical Z approach', (128., 128., optical)),
        ('Z backoff', (128., 128., optical + backs[2])), ('second optical Z approach', (128., 128., optical)),
    ]
    zones = collision_zones(profile, part)
    for phase, end in waypoints:
        inside_travel = profile.travel.contains(start) and profile.travel.contains(end)
        blocker = next(((name, zone) for name, zone in zones if zone.hits_segment(start, end)), None) if inside_travel else None
        verdict = route_verdict(physical_z_trusted, inside_travel, blocker is None)
        if verdict == 'outside':
            return f'Outside live travel at {phase}.'
        if verdict == 'blocked':
            return f'Blocked in model at {phase} ({blocker[0]}).'
        start = end
    low, high = profile.travel.low, profile.travel.high
    retry_overlap = any(zone.low[2] <= raised <= zone.high[2]
                        and all(a <= hi and b >= lo for a, b, lo, hi in zip(zone.low[:2], zone.high[:2], low[:2], high[:2]))
                        for _, zone in zones)
    summary = f'{len(waypoints)} nominal moves clear (Y, X, Y, then optical Z{recovery.number(optical)} at X128 Y128).'
    return summary + (' In-bounds XY retry clearance unknown.' if retry_overlap else ' In-bounds XY retry sweeps clear.')


def plan_check(profile, part, start, check_z):
    if not profile.travel.contains(start):
        raise ValueError('The known homed starting position is outside the configured travel envelope.')
    if not math.isfinite(check_z) or not max(2., profile.check_area.low[2]) <= check_z <= profile.check_area.high[2]:
        raise ValueError('Use a cold clearance check of at least 2 mm within the check area.')
    forbidden = tuple(zone for _, zone in collision_zones(profile, part))

    def clear(a, b):
        return (profile.travel.contains(a) and profile.travel.contains(b)
                and all(not zone.hits_segment(a, b) for zone in forbidden))

    if not clear(start, start):
        return {'reason': 'Starting XYZ is already inside a padded obstacle envelope.'}

    # Keep a bare area for the check even if the nozzle could hover over a thin print.
    bare_plate = bare_plate_exclusions(profile, part)
    base = max(start[2], check_z)
    overflight = max((zone.high[2] + CLEARANCE_STEP for zone in forbidden), default=base)
    for travel_z in sorted({base, max(base, overflight)}):
        if travel_z > profile.travel.high[2]:
            continue
        over_start = start[0], start[1], travel_z
        if not clear(start, over_start):
            continue
        blocked_xy = tuple(zone for zone in forbidden if zone.low[2] <= travel_z and zone.high[2] >= check_z)
        lows, highs = profile.check_area.low, profile.check_area.high
        xs = candidate_axis(lows[0], highs[0], start[0],
                            [(b.low[0], b.high[0]) for b in blocked_xy] + [(a, b) for a, b, _, _ in bare_plate])
        ys = candidate_axis(lows[1], highs[1], start[1],
                            [(b.low[1], b.high[1]) for b in blocked_xy] + [(c, d) for _, _, c, d in bare_plate])
        best = None
        for x, y in product(xs, ys):
            if any(a <= x <= b and c <= y <= d for a, b, c, d in bare_plate):
                continue
            over_check, check = (x, y, travel_z), (x, y, check_z)
            if not clear(over_check, check):
                continue
            bends = ((), ((x, start[1], travel_z),), ((start[0], y, travel_z),))
            for bend in bends:
                waypoints = (start, over_start, *bend, over_check, check)
                route = (start, *(b for a, b in pairwise(waypoints) if a != b))
                links = tuple(pairwise(route))
                cost = sum(math.dist(a, b) for a, b in links)
                candidate = cost, (x, y), route
                if (best is None or candidate < best) and all(clear(a, b) for a, b in links):
                    best = candidate
        if best is not None:
            return {'check_xyz': best[2][-1], 'route_xyz': best[2], 'travel_z': travel_z}
    return {'reason': 'The tested direct, one-bend, and overflight routes found no clear bare-bed approach.'}


def preview(source, offset, profile, start, check_z=2.0, bead_radius=0.5):
    bounds = DepositionBounds(bead_radius)
    stop = recovery.inspect_gcode(source, offset, before_move=bounds.add_move)
    footprint = bounds.finish()
    result = {'mode': 'offline geometric preview', 'profile': profile.label, 'geometry_status': profile.evidence,
              'stop': {key: stop[key] for key in ('offset', 'line', 'layer', 'xyz')},
              'printed_envelope_mm': footprint.as_json(), 'margin_mm': profile.margin,
              'check_radius_mm': profile.check_radius, **plan_check(profile, footprint, start, check_z)}
    if profile.optical_reference is not None:
        clashes = [body.name for body in profile.components if any(zone.contains(profile.optical_reference)
                   for obstacle in (footprint, *profile.obstacles)
                   if (zone := body.forbidden(obstacle, profile.margin)) is not None)]
        result['optical_reference_pose'] = {'xyz': profile.optical_reference, 'intersections': clashes,
                                            'scope': 'Static reference pose only. G28 travel is unassessed.'}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('gcode', type=Path, help='The exact original uploaded OrcaSlicer G-code')
    parser.add_argument('stop_byte', type=int, help='Verified Klipper file offset from Recovery Preview')
    parser.add_argument('profile', type=Path, help='Machine and component envelope JSON')
    parser.add_argument('--start', type=float, nargs=3, required=True, metavar=('X', 'Y', 'Z'), help='Known homed XYZ in mm')
    parser.add_argument('--check-z', type=float, default=2., help='Cold bare-bed gap in mm (at least 2)')
    parser.add_argument('--bead-radius', type=float, default=.5, help='Conservative bead radius in mm')
    args = parser.parse_args()
    try:
        profile = Profile.from_json(json.loads(args.profile.read_text(encoding='utf-8')))
        result = preview(args.gcode, args.stop_byte, profile, point(args.start), args.check_z, args.bead_radius)
    except (ValueError, OSError, KeyError, TypeError, recovery.RecoveryError) as error:
        parser.exit(1, f'Clearance preview stopped: {error}\n')
    print(json.dumps(result, indent=2))
    return 0 if 'route_xyz' in result else 2


if __name__ == '__main__':
    raise SystemExit(main())
