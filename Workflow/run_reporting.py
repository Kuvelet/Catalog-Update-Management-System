"""Public run summaries; private filesystem paths stay out of the overview."""
import logging
from datetime import datetime
from layout_support import now, status

DEFAULT_FILES = ['Flip.flip', 'PartAdd.part', 'Interchange.interchange']

def failure_reason(error=None, result=None, timeout_seconds=43200):
    result = result or {}
    name = type(error).__name__
    text = str(error).casefold()
    if result.get('failure_reason') == 'ERROR REPORT NOT GENERATED' or name == 'ErrorReportNotGeneratedError':
        hours = timeout_seconds / 3600
        if getattr(error, 'matching_zip_path', None):
            return f'Required error report was not received within {hours:g} hours.'
        return f'Required verified result ZIP and error report were not received within {hours:g} hours.'
    if 'browser automation' in text:
        return 'Browser import submission could not be confirmed.'
    if isinstance(error, FileNotFoundError):
        return 'A required file was not found.'
    if isinstance(error, PermissionError):
        return 'Access to a required file or folder was denied.'
    if 'copied file size' in text:
        return 'The copied file did not match the source size.'
    return 'Processing failed. See Live Log for details.'

class RunReporting:
    def __init__(self, request_id, started):
        self.request_id, self.started = request_id, started
        self.timeout_seconds = 43200
        self.files = [{'file_name': name, 'status': 'Waiting', 'detail': ''} for name in DEFAULT_FILES]

    def configure(self, configs):
        self.files = [{'file_name': c['file_name'], 'status': 'Waiting', 'detail': ''} for c in configs]

    def row(self, name):
        return next(r for r in self.files if r['file_name'] == name)

    def publish(self, state, message, **extra):
        try:
            status(self.request_id, state, message, started_utc=self.started, files=self.files, **extra)
        except OSError:
            logging.exception('App summary unavailable; automation continues.')

    def begin_file(self, name):
        self.row(name).update(status='Processing', detail='')
        self.publish('Processing', 'Processing ' + name)

    def file_result(self, result):
        state = result['status']
        detail = ''
        if result.get('exception') or state == 'FAILED':
            state = 'FAILED'
            detail = failure_reason(result.get('exception'), result, self.timeout_seconds)
        elif state == 'PROCESSED WITH ERRORS':
            count = result.get('error_row_count')
            detail = f'Error report contains {count} rows; exactly one is expected.' if count is not None else 'The error report indicates processing errors.'
        self.row(result['file_name']).update(status=state, detail=detail)
        self.publish('Processing', result['file_name'] + ': ' + state.lower())

    def fail(self, error):
        for row in self.files:
            if row['status'] == 'Processing':
                row.update(status='FAILED', detail=failure_reason(error, timeout_seconds=self.timeout_seconds))
            elif row['status'] == 'Waiting':
                row.update(status='NOT RUN', detail='Not started because the automation failed.')
        failed = next((r for r in self.files if r['status'] == 'FAILED'), None)
        message = (failed['file_name'] + ' failed: ' + failed['detail']) if failed else 'Automation failed after file processing or during setup. See Live Log for details.'
        self.finish('Failed', message)

    def finish(self, state, message, **extra):
        finished = now()
        elapsed = max(0, (datetime.fromisoformat(finished) - datetime.fromisoformat(self.started)).total_seconds())
        self.publish(state, message, finished_utc=finished, elapsed_seconds=elapsed, **extra)

def mark_stopped(request_id, state, message):
    from layout_support import CONTROL, read_json
    path = CONTROL / 'Runs' / request_id / 'status.json'
    saved = read_json(path) if path.exists() else {}
    rows = saved.get('files', [{'file_name': n, 'status': 'Waiting', 'detail': ''} for n in DEFAULT_FILES])
    for row in rows:
        if row['status'] == 'Processing':
            row.update(status='Interrupted', detail='Final file result could not be confirmed. Check Live Log before retrying.')
        elif row['status'] == 'Waiting':
            row.update(status='NOT RUN', detail='Not started because the automation stopped.')
    extra = {'files': rows, 'finished_utc': now()}
    if saved.get('started_utc'):
        extra['elapsed_seconds'] = max(0, (datetime.fromisoformat(extra['finished_utc']) - datetime.fromisoformat(saved['started_utc'])).total_seconds())
    status(request_id, state, message, **extra)
