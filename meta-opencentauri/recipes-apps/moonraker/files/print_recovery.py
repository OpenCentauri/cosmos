"""Optional native Moonraker endpoints for the COSMOS CC1 recovery tool."""

from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory


class PrintRecovery:
    def __init__(self, config):
        self.server = config.get_server()
        self.busy = False
        self.server.register_endpoint('/server/print_recovery', ['GET'], self.preview)
        self.server.register_endpoint('/server/print_recovery/stage', ['POST'], self.stage)

    async def preview(self, request):
        source = request.get_str('source', 'auto') if request is not None else 'auto'
        if source not in ('auto', 'shutdown-log'):
            raise self.server.error('Recovery source must be auto or shutdown-log.', 400)
        return await self.run(None, request, source=source)

    async def stage(self, request):
        options = (request.get_str('confirm'), request.get_int('lane'), request.get_int('nozzle'),
                   request.get_int('bed'), request.get_int('soak', 60))
        return await self.run(options, request)

    async def run(self, options, request, *, source='auto'):
        from . import moonraker_print_recovery as core

        if self.busy:
            raise self.server.error('Recovery is already preparing a file.', 409)
        self.busy = True
        try:
            api = self.server.lookup_component('internal_transport')
            file_manager = self.server.lookup_component('file_manager')
            klipper = self.server.lookup_component('klippy_apis')
            event_loop = self.server.get_event_loop()
            objects = self.status_objects(core.OBJECT_QUERY)
            if options is None:
                objects['cosmos_recovery_z'] = ['optical_reference', 'bare_bed_tap']
            status = await klipper.query_objects(objects)
            self.require_idle(core, status)
            jobs = (await api.call_method('server.history.list', limit=1, order='desc'))['jobs']
            core.require(jobs, 'Moonraker has no completed job history.')
            job = jobs[0]
            meta = None
            if options is None:
                from . import recovery_clearance as geometry

            if options is None and source == 'auto':
                from . import recovery_checkpoint as checkpoint

                failure = None
                if job['status'] in checkpoint.NATIVE_ERROR_STATES:
                    capture = await klipper.query_objects({'cosmos_recovery_capture': ['failure']})
                    failure = capture.get('cosmos_recovery_capture', {}).get('failure')
                path = (checkpoint.configured_native_path(status['configfile']['settings'])
                        if job['status'] in checkpoint.NATIVE_OUTAGE_STATES else None)
                community = job['status'] in checkpoint.INTERRUPTED_STATES
                if failure is not None or path is not None or community:
                    name = core.source_name(job)
                    root = file_manager.get_directory('gcodes')
                    core.require(root, 'Missing Moonraker G-code directory.')
                    gcodes = Path(root).resolve(strict=True)
                    meta = await api.call_method('server.files.metadata', filename=str(name))
                    result = None
                    live_capture = False
                    if failure is not None:
                        result = await event_loop.run_in_thread(checkpoint.preview_native_error, job, gcodes, failure, meta)
                        live_capture = True
                    elif path is not None:
                        result = await event_loop.run_in_thread(checkpoint.preview_native_outage, job, gcodes, path, meta)
                    if result is None and community:
                        path = checkpoint.configured_path(status['configfile']['settings'])
                        result = await event_loop.run_in_thread(checkpoint.preview, job, gcodes, path, meta)
                    if result is not None:
                        latest = (await api.call_method('server.history.list', limit=1, order='desc'))['jobs']
                        core.require(latest and (latest[0]['job_id'], latest[0]['status']) == (job['job_id'], job['status']),
                                     'Job history changed during preparation.')
                        final_objects = dict(objects, cosmos_recovery_capture=['failure']) if live_capture else objects
                        current = await klipper.query_objects(final_objects)
                        self.require_idle(core, current)
                        if live_capture:
                            core.require(current.get('cosmos_recovery_capture', {}).get('failure') == failure,
                                         'Native recovery capture changed during preparation.')
                        return dict(result, g28_clearance=geometry.UNKNOWN_Z,
                                    live_z_reference=current.get('cosmos_recovery_z'))
            name = core.job_source(job)
            if meta is None:
                meta = await api.call_method('server.files.metadata', filename=str(name))
            core.match_metadata(job['metadata'], meta)
            roots = [file_manager.get_directory(name) for name in ('gcodes', 'logs')]
            core.require(all(roots), 'Missing Moonraker G-code or log directory.')
            gcodes, logs = (Path(root).resolve(strict=True) for root in roots)
            read_args = (core, job, gcodes, logs, name)
            if options is None:
                bounds = geometry.DepositionBounds(.5)
                prepare = partial(self.prepare, before_move=bounds.add_move)
                result = await event_loop.run_in_thread(prepare, *read_args)
                try:
                    result['printed_envelope_mm'] = bounds.finish().as_json()
                except ValueError as exc:
                    result['clearance_unavailable'] = str(exc)
                return dict(result, g28_clearance=geometry.UNKNOWN_Z,
                            live_z_reference=status.get('cosmos_recovery_z'))

            _, lane, _, _, _ = options
            core.check_live(status, lane)
            # Stage on the print volume even when the G-code root is its own mount.
            with TemporaryDirectory(prefix='.cc1-recovery-', dir=gcodes) as temp_dir:
                result, target, filename = await event_loop.run_in_thread(self.prepare, *read_args, options, Path(temp_dir))
                latest = (await api.call_method('server.history.list', limit=1, order='desc'))['jobs']
                core.require(latest and latest[0]['job_id'] == job['job_id'], 'Job history changed during preparation.')
                core.check_live(await klipper.query_objects(objects), lane)
                uploaded = await file_manager.finalize_upload({'root': 'gcodes', 'filename': filename,
                                                               'tmp_file_path': str(target), 'print': 'false',
                                                               'current_user': request.get_current_user()})
                core.require(uploaded['item']['path'] == filename and uploaded.get('print_started') is False
                             and uploaded.get('print_queued') is False, 'Unexpected Moonraker upload response.')
                uploaded_hash = await event_loop.run_in_thread(core.digest, gcodes / filename)
                core.require(uploaded_hash == result['sha256'], f'Moonraker changed {filename} after upload. Review that file before use.')
                return dict(result, staged=filename, print_started=False, print_queued=False)
        except (core.RecoveryError, OSError, ValueError, KeyError) as exc:
            raise self.server.error(str(exc), 409) from exc
        finally:
            self.busy = False

    @staticmethod
    def require_idle(core, status):
        core.require(status['webhooks']['state'] == 'ready' and not status['virtual_sdcard']['is_active']
                     and status['print_stats']['state'] not in ('printing', 'paused') and not status['pause_resume']['is_paused'],
                     'The printer must be idle and ready.')

    @staticmethod
    def status_objects(query):
        from urllib.parse import parse_qsl

        return {name: fields.split(',') for name, fields in parse_qsl(query.removeprefix('?'))}

    @staticmethod
    def prepare(core, job, gcodes, logs, name, options=None, destination=None, *, preview_extra=None, before_move=None):
        source = gcodes.joinpath(*name.parts).resolve(strict=True)
        core.require(gcodes in source.parents and source.is_file(), 'Source file is outside the G-code directory.')
        snapshot = source.stat()
        identity = (snapshot.st_dev, snapshot.st_ino, snapshot.st_size, snapshot.st_mtime_ns, snapshot.st_ctime_ns)
        core.require(snapshot.st_size <= core.FILE_LIMIT, 'Source exceeds the recovery size limit.')
        core.match_metadata(job['metadata'], {'size': snapshot.st_size, 'modified': snapshot.st_mtime})
        retained = [(logs / entry).resolve() for entry in core.LOG_NAMES if (logs / entry).is_file()]
        core.require(all(logs in entry.parents and entry.stat().st_size <= core.LOG_LIMIT for entry in retained),
                     'A log is outside the registered directory or exceeds the recovery size limit.')
        plan, preview = core.plan_recovery(job, source, retained, capture_purge=preview_extra is not None, before_move=before_move)
        if options is not None:
            confirmation, lane, nozzle, bed, soak = options
            core.assert_confirmation(preview, confirmation)
            filename = core.recovery_name(preview, lane)
            target = destination / 'upload.mru'
            core.write_recovery(source, target, plan, lane, nozzle, bed, soak)
        elif preview_extra is not None:
            preview.update(preview_extra(source, plan))
        current = source.stat()
        core.require((current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns) == identity,
                     'Source changed while preparing recovery.')
        if options is None:
            return preview
        return dict(preview, sha256=core.digest(target)), target, filename


def load_component(config):
    return PrintRecovery(config)
