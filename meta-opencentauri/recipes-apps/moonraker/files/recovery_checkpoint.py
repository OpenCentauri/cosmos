"""Read-only adapters for native and community CC1 recovery checkpoints."""

from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from time import time

if __package__:
    from . import moonraker_print_recovery as recovery
else:
    import moonraker_print_recovery as recovery


UPSTREAM_REVISION = '32ce6a7d24d8f2afcea744e2042d4a77fc5aa120'
DEFAULT_PATH = '/data/power_loss_state.json'
INTERRUPTED_STATES = frozenset(('interrupted', 'klippy_disconnect', 'server_exit', 'error'))
NATIVE_ERROR_STATES = frozenset(('error', 'cancelled'))
NATIVE_OUTAGE_STATES = INTERRUPTED_STATES | {'klippy_shutdown'}
MAX_RECORD_BYTES = 16384


def configured_path(settings):
    section = settings.get('power_loss', {})
    path = section.get('save_path', DEFAULT_PATH)
    recovery.require(isinstance(path, str) and Path(path).is_absolute(),
                     'The configured power-loss checkpoint path must be absolute.')
    return Path(path)


def configured_native_path(settings):
    section = settings.get('cosmos_recovery_capture', {})
    if not section.get('outage_enable'):
        return None
    path = section.get('outage_save_path')
    recovery.require(isinstance(path, str) and Path(path).is_absolute(),
                     'The native outage checkpoint path must be absolute.')
    return Path(path)


def identity(file_stat):
    return (file_stat.st_dev, file_stat.st_ino, file_stat.st_size, file_stat.st_mtime_ns, file_stat.st_ctime_ns)


def read_state(path):
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
    with os.fdopen(os.open(path, flags), 'rb') as source:
        first = os.fstat(source.fileno())
        recovery.require(stat.S_ISREG(first.st_mode) and 0 < first.st_size <= MAX_RECORD_BYTES,
                         'The saved power-loss checkpoint is not a small regular file.')
        raw = source.read(MAX_RECORD_BYTES + 1)
        recovery.require(len(raw) == first.st_size and identity(os.fstat(source.fileno())) == identity(first)
                         and identity(path.stat()) == identity(first), 'The power-loss checkpoint changed while it was read.')
    try:
        data = json.loads(raw)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise recovery.RecoveryError('The saved power-loss checkpoint contains invalid JSON.') from exc
    recovery.require(isinstance(data, dict), 'The saved power-loss checkpoint has an unknown format.')
    return data, first


def finite(value):
    return type(value) in (int, float) and -1e12 <= value <= 1e12


def _preview_record(job, gcodes, record, live_metadata):
    name = recovery.source_name(job)
    source = gcodes.joinpath(*name.parts).resolve(strict=True)
    recovery.require(gcodes in source.parents and source.is_file(), 'Source file is outside the G-code directory.')
    first = source.stat()
    recovery.require(first.st_size <= recovery.FILE_LIMIT, 'Source exceeds the recovery size limit.')
    recovery.match_metadata(job['metadata'], live_metadata)
    original_uuid = job['metadata'].get('uuid')
    recovery.require(not original_uuid or original_uuid == live_metadata.get('uuid'),
                     'The original G-code metadata identity changed since the interrupted print.')
    recovery.match_metadata(job['metadata'], {'size': first.st_size, 'modified': first.st_mtime})

    timestamp, started, ended = record.get('timestamp'), job.get('start_time'), job.get('end_time')
    recovery.require(finite(timestamp) and finite(started) and started <= timestamp <= time() + 5
                     and (ended is None or (finite(ended) and timestamp <= ended + 5)),
                     'The saved checkpoint does not match the interrupted job time.')
    checkpoint, instant = record.get('checkpoint'), record.get('instant')
    recovery.require(isinstance(checkpoint, dict) and isinstance(instant, dict),
                     'A saved layer checkpoint and outage cursor are both required for review.')
    for sample in (checkpoint, instant):
        filename = sample.get('file_path')
        recovery.require(isinstance(filename, str) and Path(filename).is_absolute()
                         and Path(filename).resolve() == source, 'The saved checkpoint names a different G-code file.')
    offset, outage = checkpoint.get('file_position'), instant.get('file_position')
    layer, saved_xyz = checkpoint.get('layer'), checkpoint.get('gcode_position')
    recovery.require(type(offset) is int and type(outage) is int and 0 < offset <= outage < first.st_size,
                     'The saved checkpoint or outage cursor is outside the original file.')
    recovery.require(type(layer) is int and layer >= 2 and isinstance(saved_xyz, list) and len(saved_xyz) in (3, 4)
                     and all(finite(value) for value in saved_xyz) and checkpoint.get('absolute_extrude') is False,
                     'The saved checkpoint is missing the layer, position or supported extrusion mode.')

    source_hash = sha256()
    plan = recovery.inspect_gcode(source, offset, source_hash=source_hash, checkpoint_only=True, outage_offset=outage)
    recovery.require(plan['layer'] == layer and all(abs(a - b) <= .001 for a, b in zip(saved_xyz[:3], plan['xyz'])),
                     'The saved checkpoint layer or XYZ does not match the original G-code at its byte.')
    recovery.require(identity(source.stat()) == identity(first), 'The G-code changed while preparing the preview.')
    return {'job_id': job['job_id'], 'file': str(name),
            'file_sha256': source_hash.hexdigest(), 'layer': layer, 'layer_z': plan['layer_z'],
            'line': plan['line'], 'offset': offset, 'cursor_offset': outage, 'xyz': plan['xyz'],
            'original_tool': plan['original_tool'], 'next_extrusion': plan['entry'][0],
            'physical_z': 'unknown', 'mode': 'preview-only'}


def preview(job, gcodes, state_path, live_metadata):
    """Return a proposed checkpoint for review without constructing runnable G-code."""
    recovery.require(job['status'] in INTERRUPTED_STATES, 'This job has no supported power-loss history status.')
    state_path = Path(state_path)
    recovery.require(state_path.is_absolute(), 'The power-loss checkpoint path must be absolute.')
    try:
        record, state_stat = read_state(state_path)
    except FileNotFoundError as exc:
        raise recovery.RecoveryError('The interrupted job has no saved power-loss checkpoint to review.') from exc
    result = _preview_record(job, gcodes, record, live_metadata)
    recovery.require(identity(state_path.stat()) == identity(state_stat), 'The checkpoint changed while preparing the preview.')
    return dict(result, event='power-loss-checkpoint', outage_offset=result['cursor_offset'])


def _native_record(failure, metadata):
    checkpoint = failure.get('checkpoint')
    recovery.require(isinstance(checkpoint, dict) and checkpoint.get('absolute_coordinates') is True
                     and checkpoint.get('file_size') == metadata['size'],
                     'The native checkpoint file or coordinate mode does not match the interrupted job.')
    position = checkpoint.get('gcode_position')
    recovery.require(isinstance(position, (tuple, list)), 'The native checkpoint position is incomplete.')
    checkpoint = dict(checkpoint, gcode_position=list(position))
    return {'timestamp': failure.get('timestamp'), 'checkpoint': checkpoint,
            'instant': {'file_path': checkpoint.get('file_path'),
                        'file_position': failure.get('dispatched_file_position')}}


def _reported_settings(failure):
    settings = failure.get('settings_at_event')
    if not isinstance(settings, dict):
        return None
    targets = settings.get('heater_targets')
    mesh, offset, lane = (settings.get(key) for key in ('mesh_profile', 'z_offset', 'canvas_lane'))
    result = {'mesh_profile': mesh[:80] if isinstance(mesh, str) else None,
              'z_offset': offset if finite(offset) else None,
              'heater_targets': {name: targets[name] for name in ('extruder', 'heater_bed')
                                 if isinstance(targets, dict) and finite(targets.get(name))},
              'canvas_lane': lane if lane in ('CANVAS_1', 'CANVAS_2', 'CANVAS_3', 'CANVAS_4') else None}
    optical = settings.get('optical_z_reference')
    if isinstance(optical, dict):
        switch, configured = optical.get('switch_z'), optical.get('configured_z')
        source = optical.get('source')
        if finite(switch) and finite(configured) and abs(switch - configured) <= 2. and source in ('event', 'layer'):
            result['optical_z_reference'] = {'switch_z': switch, 'configured_z': configured, 'source': source}
    return result


def preview_native_error(job, gcodes, failure, live_metadata):
    """Review a native Kalico capture from an SD print error in the same session."""
    recovery.require(job['status'] in NATIVE_ERROR_STATES and failure.get('schema_version') in (1, 2)
                     and failure.get('event') == 'print_error', 'No matching native print-error checkpoint.')
    result = _preview_record(job, gcodes, _native_record(failure, job['metadata']), live_metadata)
    return dict(result, event='native-error-checkpoint', dispatched_offset=result['cursor_offset'],
                settings_at_event=_reported_settings(failure))


def preview_native_outage(job, gcodes, path, live_metadata):
    """Review a durable hardware-outage record when it belongs to this job."""
    recovery.require(job['status'] in NATIVE_OUTAGE_STATES, 'This job has no supported native outage history status.')
    try:
        failure, original = read_state(path)
    except FileNotFoundError:
        return None
    recovery.require(failure.get('schema_version') == 2 and failure.get('event') == 'power_loss',
                     'The native outage checkpoint has an unsupported format.')
    timestamp, started, ended = failure.get('timestamp'), job.get('start_time'), job.get('end_time')
    recovery.require(finite(timestamp) and finite(started) and (ended is None or finite(ended)),
                     'The native outage checkpoint time cannot be verified.')
    # A previously saved outage must not mask a different job or a much later failure.
    if timestamp < started or (ended is not None and not -5 <= ended - timestamp <= 60):
        return None
    result = _preview_record(job, gcodes, _native_record(failure, job['metadata']), live_metadata)
    recovery.require(identity(path.stat()) == identity(original), 'The native outage checkpoint changed during review.')
    return dict(result, event='native-power-loss-checkpoint', outage_offset=result['cursor_offset'],
                settings_at_event=_reported_settings(failure))
