"""Shared layout and atomic status files. Does not import the automation."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time
from uuid import uuid4
from email_recipients import normalize_recipients

BACKEND = Path(__file__).resolve().parents[1]
def load_settings():
    path = BACKEND / 'Config/settings.json'
    if not path.is_file():
        raise RuntimeError('Private deployment settings are missing.')
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    for key in ('shared_root', 'project_folder', 'lock_folder', 'python_executable'):
        if not data.get(key) or not Path(data[key]).is_absolute():
            raise ValueError(f'An absolute path is required for {key}.')
    if not data.get('worker_computer'):
        raise ValueError('A worker host is required.')
    return data


SETTINGS = load_settings()
ROOT = Path(SETTINGS['shared_root'])
CONTROL = ROOT / 'Control'
REPORTS = ROOT / 'Reports'
IDS = re.compile(r'[0-9a-f]{32}\Z')
TERMINAL = {'Completed', 'Completed with errors', 'State reset', 'Failed', 'Interrupted'}

def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))

def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
        for attempt in range(8):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(.1 * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)

def status(request_id, state, message, **extra):
    path = CONTROL / 'Runs' / request_id / 'status.json'
    previous = read_json(path) if path.exists() else {}
    atomic_json(path, {**previous, 'request_id': request_id, 'status': state,
                      'message': message, 'updated_utc': now(), **extra})

@contextmanager
def local_lock(name):
    import msvcrt
    folder = Path(SETTINGS['lock_folder'])
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / (name + '.lock')).open('a+b') as handle:
        if handle.seek(0, 2) == 0:
            handle.write(b'0'); handle.flush()
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

def run_busy():
    try:
        with local_lock('automation'):
            return False
    except OSError:
        return True

def read_request(folder):
    if not IDS.fullmatch(folder.name) or folder.is_symlink():
        raise ValueError('Invalid request folder')
    path = folder / 'request.json'
    if path.is_symlink() or path.stat().st_size > 4096:
        raise ValueError('Invalid request file')
    request = read_json(path)
    fields = {'version', 'request_id', 'action', 'requested_by'}
    if 'report_recipients' in request:
        fields.add('report_recipients')
    if set(request) != fields:
        raise ValueError('Unexpected request fields')
    if type(request['version']) is not int or request['version'] != 1 or request['request_id'] != folder.name or request['action'] not in ('run_automation', 'reset_processing_state'):
        raise ValueError('Unsupported request')
    if not isinstance(request['requested_by'], str) or not 1 <= len(request['requested_by']) <= 256:
        raise ValueError('Invalid requester')
    if 'report_recipients' in request:
        if request['action'] != 'run_automation':
            raise ValueError('Recipient selection is only valid for automation runs.')
        request['report_recipients'] = normalize_recipients(request['report_recipients'])
    return request
