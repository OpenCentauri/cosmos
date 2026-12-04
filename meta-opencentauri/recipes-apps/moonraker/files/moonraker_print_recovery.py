"""On-demand recovery planner for single-tool COSMOS CC1 OrcaSlicer jobs."""

import argparse
import ast
import hashlib
import http.client
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4


class RecoveryError(Exception):
    pass


LOG_NAMES = ('klippy.log.2', 'klippy.log.1', 'klippy.log')
FILE_LIMIT = 256 * 1024 * 1024
LOG_LIMIT = 12 * 1024 * 1024
CHUNK_SIZE = 128 * 1024
LINE_LIMIT = 64 * 1024
COMMAND = re.compile(rb'([A-Z][A-Z_0-9]*)(?:\s+(.*))?\Z')
MOVE_ARG = re.compile(rb'([XYZEFIJKP])([+-]?(?:\d+(?:\.\d*)?|\.\d+))\Z')
MOVES = {b'G0', b'G1', b'G2', b'G3'}
OBJECT_NAME = rb'[A-Za-z0-9_.-]+'
KAMP_PURGE_KEYS = ('purge_margin', 'purge_amount', 'purge_height')
KAMP_LOG_KEYS = {f'variable_{key}'.encode(): key for key in KAMP_PURGE_KEYS}


def require(condition, explanation):
    if not condition:
        raise RecoveryError(explanation)


def bounded_lines(stream):
    for line in iter(lambda: stream.readline(LINE_LIMIT + 1), b''):
        require(len(line) <= LINE_LIMIT, 'A log or G-code line exceeds the recovery parser size limit.')
        yield line


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as file:
        for chunk in iter(lambda: file.read(CHUNK_SIZE), b''):
            result.update(chunk)
    return result.hexdigest()


def job_source(job):
    require(job['status'] == 'klippy_shutdown', 'Latest job is not a Klipper shutdown.')
    return source_name(job)


def source_name(job):
    name = job['filename']
    parts = name.split('/')
    require(re.fullmatch(r'[0-9A-Fa-f]{6,16}', job['job_id']) is not None, 'Invalid Moonraker job ID.')
    require(job.get('exists', True), 'Moonraker reports that the original G-code is missing.')
    require(name.lower().endswith('.gcode') and '\\' not in name and '"' not in name
            and not any(ord(char) < 32 for char in name)
            and all(part not in ('', '.', '..') for part in parts)
            and not parts[-1].startswith('cc1-recovery-'), 'Unsupported source filename.')
    return PurePosixPath(name)


def locate_stop(job, logs, *, capture_purge=False):
    """Tie the SD offset to the job's original start request and wall-clock window."""
    offsets = set()
    candidates = set()
    requests, stop, shutdown_clock, clock, finished = set(), None, None, None, False
    expected_start = f'SDCARD_PRINT_FILE FILENAME="{job["filename"]}"'
    purge_by_stop, purge_config, stop_purge = {}, {}, ()
    in_kamp = False

    def finish_dump():
        if stop and shutdown_clock is not None and not finished:
            candidates.update((stop[0], start, stop[1], shutdown_clock) for start in requests)
            if capture_purge:
                for start in requests:
                    purge_by_stop.setdefault((stop[0], start, stop[1], shutdown_clock), set()).add(stop_purge)
        requests.clear()

    for path in logs:
        with path.open('rb') as log:
            for raw in bounded_lines(log):
                if capture_purge:
                    if raw.startswith(b'===== Config file ====='):
                        purge_config.clear()
                        in_kamp = False
                    elif raw.startswith((b'[', b'======')):
                        in_kamp = raw.strip().lower() == b'[gcode_macro _kamp_settings]'
                    elif in_kamp:
                        variable, _, value = raw.partition(b' = ')
                        if variable in KAMP_LOG_KEYS:
                            purge_config[KAMP_LOG_KEYS[variable]] = value.strip()
                if raw.startswith(b'Stats '):
                    match = re.match(rb'Stats (\d+\.\d+):', raw)
                    if match:
                        clock = float(match[1])
                elif raw.startswith(b'Exiting SD card print (position '):
                    match = re.fullmatch(rb'Exiting SD card print \(position (\d+)\)', raw.rstrip())
                    if match and clock is not None:
                        stop = int(match[1]), clock
                        if capture_purge:
                            stop_purge = tuple(purge_config.get(key) for key in KAMP_PURGE_KEYS)
                elif raw.startswith(b'Transition to shutdown state:'):
                    finish_dump()
                    shutdown_clock = clock
                elif raw.startswith(b'Received ') and shutdown_clock is not None and len(raw) < 8192:
                    match = re.fullmatch(rb'Received (\d+\.\d+): (b[\'"].*)', raw.rstrip())
                    if not match or b'SDCARD_PRINT_FILE' not in raw:
                        continue
                    try:
                        message = json.loads(ast.literal_eval(match[2].decode('ascii')))
                        if message.get('method') == 'gcode/script' and message['params']['script'] == expected_start:
                            requests.add(float(match[1]))
                    except (AttributeError, KeyError, SyntaxError, TypeError, ValueError):
                        continue
                elif raw.startswith((b'Start printer at ', b'Starting SD card print', b'Finished SD card print')):
                    finish_dump()
                    stop, shutdown_clock = None, None
                    finished = raw.startswith(b'Finished SD card print')
                    match = re.search(rb'\((\d+\.\d+) (\d+\.\d+)\)\s*$', raw) if raw.startswith(b'Start printer at ') else None
                    if match:
                        offsets.add(float(match[1]) - float(match[2]))
                        clock = None
                        purge_config.clear()
                        in_kamp = False
    finish_dump()
    starts_at, ends_at = job['start_time'], job['end_time']
    valid = {(position, start, stop_time, shutdown) for position, start, stop_time, shutdown in candidates
             if position > 0 and start < stop_time <= shutdown and shutdown - stop_time <= 120
             and any(abs(start + delta - starts_at) <= 8 and abs(shutdown + delta - ends_at) <= 20
                     for delta in offsets)}
    stops = {candidate[:3] for candidate in valid}
    require(len(stops) == 1, 'No unique logged stop matched this shutdown and the original start request.')
    offset, _, _ = stops.pop()
    if not capture_purge:
        return offset
    snapshots = {settings for candidate in valid for settings in purge_by_stop[candidate]}
    if len(snapshots) == 1:
        settings, = snapshots
        if all(settings):
            return offset, dict(zip(KAMP_PURGE_KEYS, settings))
    return offset, None


def command(raw):
    text = raw.partition(b';')[0].strip()
    if not text:
        return b'', b''
    match = COMMAND.fullmatch(text)
    require(match is not None, 'Unsupported G-code syntax.')
    return match[1], match[2] or b''


def axes_for(args):
    values = {}
    for field in args.split():
        match = MOVE_ARG.fullmatch(field)
        require(match is not None and match[1] not in values, 'Unsupported or repeated motion argument.')
        value = float(match[2])
        require(math.isfinite(value), 'Non-finite motion argument.')
        values[match[1]] = value
    return values


def number(value):
    return f'{value:.8f}'.rstrip('0').rstrip('.') if value else '0'


def inspect_gcode(path, offset, *, source_hash=None, before_move=None, checkpoint_only=False, outage_offset=None):
    """Validate the original program and reconstruct modal state at an exact byte."""
    state = {}
    markers = {b'G90', b'M83'}
    modes, fans = set(), {1: 0, 2: 0, 3: 0}
    origin, active, definition, acceleration = None, None, None, None
    prefix_tool, source_start, source_end = None, 0, 0
    layer = total = 0
    debt, nz = 0., None
    feature = b''
    plan = None
    entry = []
    entry_open = True
    stopped = False
    found_outage_boundary = outage_offset is None
    with path.open('rb') as file:
        position = 0
        for row, raw in enumerate(bounded_lines(file), 1):
            if source_hash is not None:
                source_hash.update(raw)
            require(not raw.endswith(b'\r\n'), 'This recovery parser expects the slicer’s LF line endings.')
            before = position < offset
            if position == outage_offset:
                found_outage_boundary = True
            if position == offset:
                require(modes >= markers and source_start == 1 and layer >= 2 and total >= layer
                        and origin is not None and (checkpoint_only or active == origin)
                        and all(axis in state for axis in (b'X', b'Y', b'Z', b'F'))
                        and nz is not None and nz >= .2
                        and (checkpoint_only or (debt < .005 and nz == state[b'Z'])),
                        'Unsupported coordinates or extrusion state at the stop.')
                stopped = True
                plan = {'line': row, 'offset': offset, 'layer': layer, 'total': total, 'xyz': tuple(state[k] for k in b'X Y Z'.split()),
                        'feature': feature.decode('ascii', 'replace'), 'feed': state[b'F'], 'fans': fans.copy(),
                        'object': origin.decode('ascii'), 'definition': definition, 'acceleration': acceleration,
                        'original_tool': prefix_tool.decode('ascii')}
                if checkpoint_only:
                    plan['layer_z'] = nz
                    plan['mode'] = 'checkpoint-preview'
            elif before and position + len(raw) > offset:
                raise RecoveryError('Logged byte is inside a line. Recover the exact uploaded file.')
            position += len(raw)

            if raw.startswith(b';Z:'):
                nz = float(raw[3:].strip())
            if raw.startswith(b';TYPE:'):
                feature = raw[6:].strip()
            op, args = command(raw)
            if not op:
                continue
            if source_end:
                require(op == b'M73', 'Unexpected executable code after PRINT_END.')
            if op in MOVES:
                values = axes_for(args)
                require(modes >= markers, 'Expected absolute XYZ and relative E.')
                require(set(values) <= (set(b'X Y Z E F'.split()) if op in (b'G0', b'G1')
                                        else set(b'X Y Z E F I J P'.split())), 'Unsupported motion arguments.')
                if not before and checkpoint_only and not entry and op != b'G0' and values.get(b'E', 0) > 0 and any(
                        axis in values and values[axis] != state.get(axis) for axis in (b'X', b'Y')):
                    entry.append((raw.strip().decode('utf-8', 'replace'), position))
                if not before and entry_open and not checkpoint_only:
                    entry_open = (op != b'G0' and any(k in values and values[k] != state.get(k) for k in (b'X', b'Y'))
                                  and values.get(b'E', 0) > 0 and b'Z' not in values and b'F' not in values)
                    require(entry_open or entry, 'Stop is not followed by deposition at layer height.')
                    if entry_open:
                        if not entry:
                            plan['feature'] = feature.decode('ascii', 'replace')
                        entry.append((raw.strip().decode('utf-8', 'replace'), position))
                        entry_open = len(entry) < 2
                if before and before_move is not None:
                    before_move(op, state, values)
                state.update({key: value for key, value in values.items() if key in b'X Y Z F'.split()})
                require(all(-2 <= state.get(axis, 0.) <= bound for axis, bound in ((b'X', 256), (b'Y', 265), (b'Z', 258)))
                        and 0 < state.get(b'F', 1.) <= 30000, 'Motion endpoint or feed exceeds COSMOS CC1 limits.')
                debt = max(0., debt - values.get(b'E', 0.))
                continue

            if not before and not checkpoint_only:
                require(entry, 'Stop is not followed by deposition at layer height.')
                entry_open = False
            if op == b'SET_PRINT_STATS_INFO':
                parsed = re.fullmatch(rb'TOTAL_LAYER=(\d+)(?: CURRENT_LAYER=(\d+))?', args)
                require(parsed is not None, 'Unsupported layer marker.')
                total = int(parsed[1])
                if parsed[2]:
                    layer = int(parsed[2])
            elif op in (b'G90', b'M83', b'G17', b'G21'):
                require(not args, 'Unsupported modal command.')
                modes.add(op)
            elif op == b'G92':
                require(set(axes_for(args)) == {b'E'}, 'XYZ coordinate resets are unsupported.')
            elif op == b'M106':
                fan = re.fullmatch(rb'(?:P([123]) )?S(\d+)', args)
                require(fan is not None and 0 <= int(fan[2]) <= 255, 'Unsupported fan command.')
                fans[int(fan[1] or b'1')] = int(fan[2])
            elif op == b'SET_VELOCITY_LIMIT':
                limit = re.fullmatch(rb'ACCEL=(\d+)', args)
                require(limit is not None and 0 < int(limit[1]) <= 20000, 'Unsupported acceleration override.')
                acceleration = int(limit[1])
            elif op == b'EXCLUDE_OBJECT_DEFINE':
                name = re.fullmatch(rb'NAME=(' + OBJECT_NAME + rb') CENTER=[\d.,-]+ POLYGON=\[[\[\]\d.,-]+\]', args)
                require(before and origin is None and name is not None, 'Expected one defined COSMOS print object.')
                origin, definition = name[1], raw.strip()
            elif op in (b'EXCLUDE_OBJECT_START', b'EXCLUDE_OBJECT_END'):
                require(origin is not None and args == b'NAME=' + origin
                        and ((active is None) == (op == b'EXCLUDE_OBJECT_START')), 'Unsupported object sequence.')
                active = origin if op == b'EXCLUDE_OBJECT_START' else None
            elif op == b'PRINT_START':
                start = re.fullmatch(rb'EXTRUDER=\d+ BED=\d+ CHAMBER=0 TOOL=([0-3])', args)
                require(before and not source_start and start is not None, 'Expected a single COSMOS AFC PRINT_START.')
                source_start, prefix_tool = 1, b'T' + start[1]
            elif op in (b'M104', b'M140'):
                require((before or checkpoint_only) and re.fullmatch(rb'S\d+', args),
                        'Tool or temperature changes in the recovery body are unsupported.')
            elif op in (b'T0', b'T1', b'T2', b'T3'):
                require(before and op == prefix_tool and args == b'PURGE_LENGTH=0',
                        'Tool or temperature changes in the recovery body are unsupported.')
            elif op == b'PRINT_END':
                require(stopped and not args and active is None, 'Expected standard COSMOS PRINT_END.')
                source_end = 1
            elif op == b'M73':
                require(re.fullmatch(rb'P\d+ R\d+', args) is not None, 'Unsupported progress command.')
            else:
                raise RecoveryError(f'Unsupported G-code {op.decode()} at line {row}.')
    require(found_outage_boundary, 'The outage cursor is not a G-code line boundary.')
    require(plan is not None and entry and source_end == 1, 'No valid restart boundary or PRINT_END.')
    plan['entry'], plan['suffix_offset'] = [item[0] for item in entry], entry[-1][1]
    return plan


def write_recovery(path, target, plan, lane, nozzle, bed, soak):
    require(plan.get('mode') != 'checkpoint-preview', 'Power-loss checkpoint previews cannot stage G-code.')
    require(1 <= lane <= 4 and 180 <= nozzle <= 260 and 30 <= bed <= 100 and 0 <= soak <= 300,
            'Use a CANVAS lane 1–4, nozzle 180–260 C, bed 30–100 C, and 0–300 seconds of soak.')
    x, y, z = map(number, plan['xyz'])
    header = [f'; COSMOS CC1 recovery from byte {plan["offset"]}',
              f'; Start under supervision with XYZ homed, plate fixed, and CANVAS_{lane} already loaded.',
              '; Confirm the failed job used the same default mesh, Z calibration, and zero XYZ offsets.',
              '; Before homing, verify the full homing travel clears the attached print.',
              'G90', 'M83', 'G17', 'M220 S100', 'M221 S100', 'BED_MESH_PROFILE LOAD=default',
              f'G0 Z{number(plan["xyz"][2] + 7.2)} F1200', 'G0 X202 F6000', 'G0 Y250 F6000', 'G0 Y264 F1200', 'M400',
              f'SET_GCODE_VARIABLE MACRO=_global_var VARIABLE=target_extruder VALUE={nozzle}', f'M190 S{bed}',
              f'G4 P{soak * 1000}', 'M400', f'M109 S{nozzle}', 'M106 P1 S0',
              f'M106 P2 S{plan["fans"][2]}', f'M106 P3 S{plan["fans"][3]}',
              'SET_TEMPERATURE_FAN_TARGET temperature_fan=mainboard TARGET=30', 'G1 E6 F150', 'G1 E-.8 F1800',
              f'CLEAN_NOZZLE TARGET={nozzle} RETRACT=false', f'G0 X{x} Y{y} F6000', f'G0 Z{z} F300',
              'G1 E.8 F1800', 'G92 E0', f'M106 P1 S{plan["fans"][1]}']
    if plan['acceleration']:
        header.append(f'SET_VELOCITY_LIMIT ACCEL={plan["acceleration"]}')
    header.extend((';LAYER_CHANGE', f';Z:{z}', f'SET_PRINT_STATS_INFO TOTAL_LAYER={plan["total"]} CURRENT_LAYER={plan["layer"]}',
                   f'EXCLUDE_OBJECT_START NAME={plan["object"]}',
                   f'G1 F{number(min(plan["feed"], 3600))}'))
    require(plan['xyz'][2] + 7.2 <= 258, 'Insufficient room to lift above this print.')
    with target.open('xb') as result, path.open('rb') as source:
        result.write(plan['definition'] + b'\n' + ('\n'.join(header) + '\n').encode('ascii'))
        source.seek(plan['offset'])
        remaining = plan['suffix_offset'] - plan['offset']
        while remaining:
            chunk = source.read(min(remaining, CHUNK_SIZE))
            require(chunk, 'Source ended before the entry moves were copied.')
            result.write(chunk)
            remaining -= len(chunk)
        result.write(f'G1 F{number(plan["feed"])}\n'.encode('ascii'))
        shutil.copyfileobj(source, result, CHUNK_SIZE)


class Moonraker:
    def __init__(self, url):
        self.url = url.rstrip('/')
        self.address = urlsplit(self.url)
        require(self.address.scheme in ('http', 'https') and self.address.hostname
                and not (self.address.path or self.address.username or self.address.query or self.address.fragment),
                'Use a Moonraker base URL such as http://printer.local.')
        key = os.environ.get('MOONRAKER_API_KEY')
        self.headers = {'X-Api-Key': key} if key else {}

    def get(self, path):
        return urlopen(Request(self.url + path, headers=self.headers), timeout=15)

    def query(self, path, **args):
        with self.get(path + ('?' + urlencode(args) if args else '')) as response:
            return json.load(response)['result']

    def download(self, root, name, target, limit):
        with self.get(f'/server/files/{root}/{quote(str(name), safe="/")}') as response, target.open('xb') as out:
            remaining = limit
            while chunk := response.read(CHUNK_SIZE):
                remaining -= len(chunk)
                require(remaining >= 0, f'{name} exceeds the recovery size limit.')
                out.write(chunk)

    def staged_digest(self, name):
        result = hashlib.sha256()
        with self.get('/server/files/gcodes/' + quote(name)) as response:
            for chunk in iter(lambda: response.read(CHUNK_SIZE), b''):
                result.update(chunk)
        return result.hexdigest()

    def upload(self, file, checksum):
        boundary = uuid4().hex
        parts = {'root': 'gcodes', 'print': 'false', 'checksum': checksum}
        prefix = ''.join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in parts.items())
        prefix += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file.name}"\r\n'
                   'Content-Type: application/octet-stream\r\n\r\n')
        tail = f'\r\n--{boundary}--\r\n'.encode()
        prefix = prefix.encode()
        connection_type = http.client.HTTPSConnection if self.address.scheme == 'https' else http.client.HTTPConnection
        connection = connection_type(self.address.netloc, timeout=90)
        try:
            connection.putrequest('POST', '/server/files/upload')
            for key, value in self.headers.items():
                connection.putheader(key, value)
            connection.putheader('Content-Type', f'multipart/form-data; boundary={boundary}')
            connection.putheader('Content-Length', str(len(prefix) + file.stat().st_size + len(tail)))
            connection.endheaders()
            connection.send(prefix)
            with file.open('rb') as stream:
                connection.send(stream)
            connection.send(tail)
            with connection.getresponse() as response:
                require(response.status == 201, f'Moonraker rejected the upload (HTTP {response.status}).')
                return json.load(response)
        finally:
            connection.close()


def check_live(status, lane):
    require(status['webhooks']['state'] == 'ready' and status['print_stats']['state'] in ('standby', 'complete', 'cancelled', 'error')
            and not status['virtual_sdcard']['is_active'] and not status['pause_resume']['is_paused'],
            'Printer must be idle and ready. Use normal Resume for a paused job.')
    cosmos = status['gcode_macro _COSMOS_SETTINGS']
    config = status['configfile']['settings']
    require(not cosmos['adaptive_mesh'] and not cosmos['nozzle_z_homing']
            and config['stepper_z']['endstop_pin'] == 'PG8'
            and 'bed_mesh default' in config and 'gcode_macro clean_nozzle' in config
            and 'G1 X202 Y264.5 F6000' in config['gcode_macro clean_nozzle']['gcode']
            and not any(key.startswith('skew_correction ') for key in config)
            and not cosmos['unload_after_print'], 'Expected the stock optical-home COSMOS CC1 profile and saved default mesh.')
    loaded = f'CANVAS_{lane}'
    afc, extruder = status['AFC'], status['AFC_extruder extruder']
    require(afc['current_load'] == extruder['lane_loaded'] == loaded and extruder['tool_start_status']
            and not afc['error_state'] and not afc['bypass_state'], f'Load {loaded} and clear AFC errors before staging.')
    require(not any(status['gcode_move']['homing_origin'][:3]), 'Restore the original zero G-code XYZ offsets.')


OBJECT_QUERY = ('?webhooks=state&print_stats=state&virtual_sdcard=is_active&pause_resume=is_paused'
                '&gcode_macro%20_COSMOS_SETTINGS=nozzle_z_homing,adaptive_mesh,unload_after_print&configfile=settings'
                '&AFC=current_load,error_state,bypass_state&AFC_extruder%20extruder=lane_loaded,tool_start_status'
                '&gcode_move=homing_origin')


def match_metadata(original, current):
    require(original['size'] == current['size'] and abs(original['modified'] - current['modified']) < .01,
            'The original G-code changed since this print.')


def plan_recovery(job, source, logs, *, capture_purge=False, before_move=None):
    stop = locate_stop(job, logs, capture_purge=capture_purge)
    offset, purge = stop if capture_purge else (stop, None)
    require(source.stat().st_size == job['metadata']['size'], 'Source size differs from job history.')
    source_hash = hashlib.sha256()
    plan = inspect_gcode(source, offset, source_hash=source_hash, before_move=before_move)
    if capture_purge:
        plan['historical_purge'] = purge
    preview = {key: plan[key] for key in ('line', 'offset', 'layer', 'xyz', 'feature', 'original_tool', 'entry')}
    preview.update(job_id=job['job_id'], file=job['filename'], confirm=f'{job["job_id"]}:{offset}:{source_hash.hexdigest()[:16]}')
    return plan, preview


def assert_confirmation(preview, confirmation):
    require(confirmation == preview['confirm'], 'Confirmation does not match this job, source, and logged byte.')


def recovery_name(preview, lane):
    return f'cc1-recovery-{preview["job_id"]}-L{preview["layer"]}-T{lane - 1}-{uuid4().hex[:12]}.gcode'


def run(client, args):
    job_list = client.query('/server/history/list', limit=1, order='desc')['jobs']
    require(job_list, 'Moonraker has no completed job history.')
    job = job_list[0]
    name = job_source(job)
    match_metadata(job['metadata'], client.query('/server/files/metadata', filename=str(name)))
    with TemporaryDirectory(prefix='cc1-recovery-') as folder:
        directory = Path(folder)
        logs = []
        for log_name in LOG_NAMES:
            path = directory / log_name
            try:
                client.download('logs', log_name, path, LOG_LIMIT)
            except HTTPError as exc:
                if exc.code != 404:
                    raise
            else:
                logs.append(path)
        source = directory / 'source.gcode'
        client.download('gcodes', name, source, FILE_LIMIT)
        match_metadata(job['metadata'], client.query('/server/files/metadata', filename=str(name)))
        plan, preview = plan_recovery(job, source, logs)
        print(json.dumps(preview, indent=2))
        if args.confirm is None:
            return
        assert_confirmation(preview, args.confirm)
        require(None not in (args.lane, args.nozzle, args.bed), 'Specify --lane, --nozzle, and --bed when staging.')
        check_live(client.query('/printer/objects/query' + OBJECT_QUERY)['status'], args.lane)
        new_name = recovery_name(preview, args.lane)
        target = directory / new_name
        write_recovery(source, target, plan, args.lane, args.nozzle, args.bed, args.soak)
        checksum = digest(target)
        latest = client.query('/server/history/list', limit=1, order='desc')['jobs']
        require(latest and latest[0]['job_id'] == job['job_id'], 'Job history changed during preparation.')
        check_live(client.query('/printer/objects/query' + OBJECT_QUERY)['status'], args.lane)
        result = client.upload(target, checksum)
        require(result['item']['path'] == target.name and result.get('print_started') is False
                and result.get('print_queued') is False, 'Unexpected Moonraker upload response.')
        require(client.staged_digest(target.name) == checksum, f'Moonraker changed {target.name} after upload. Review that file before use.')
        print(f'Staged {target.name} (SHA256 {checksum}). Verify XYZ and the plate before starting in Mainsail.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url', help='Moonraker base URL')
    parser.add_argument('--confirm', help='Token from the read-only preview, after checking the part')
    parser.add_argument('--lane', type=int, help='CANVAS lane already loaded (1–4)')
    parser.add_argument('--nozzle', type=int, help='Material nozzle setpoint in C')
    parser.add_argument('--bed', type=int, help='Bed setpoint in C')
    parser.add_argument('--soak', type=int, default=60, help='Seconds at bed setpoint before nozzle heat (default 60)')
    args = parser.parse_args()
    try:
        run(Moonraker(args.url), args)
    except (RecoveryError, URLError, OSError, ValueError, KeyError) as exc:
        parser.exit(1, f'Recovery stopped: {exc}\n')


if __name__ == '__main__':
    main()
