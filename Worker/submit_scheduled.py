"""Task Scheduler entry point: ensure worker availability and queue one run."""
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Workflow'))
from layout_support import *

def online():
    try:
        data = read_json(CONTROL / 'worker.json')
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(data['updated_utc'])).total_seconds()
        return -60 < age < 25 and data['state'] == 'Online'
    except (OSError, ValueError, KeyError):
        return False

def main():
    if not online():
        subprocess.Popen([str(Path(SETTINGS['python_executable']).with_name('pythonw.exe')),
            str(BACKEND / 'Worker/delta_worker.py')], creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(20):
            time.sleep(1)
            if online():
                break
        if not online():
            raise RuntimeError('Delta worker unavailable. Scheduled import was not submitted.')
    request_id = uuid4().hex
    temporary = CONTROL / 'Queue' / (request_id + '.pending')
    temporary.mkdir()
    atomic_json(temporary / 'request.json', {'version': 1, 'request_id': request_id,
        'action': 'run_automation', 'requested_by': 'Windows Task Scheduler'})
    temporary.rename(temporary.with_name(request_id))
    print('Queued scheduled Delta automation:', request_id)

if __name__ == '__main__':
    main()
