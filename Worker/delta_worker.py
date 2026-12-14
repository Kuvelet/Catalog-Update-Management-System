"""Single local worker; accepts only fixed Delta workflow requests."""
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Workflow'))
from layout_support import *
from reset_processing_state import reset_processing_state
from email_recipients import configured_recipients
from run_reporting import mark_stopped

STOP = Path(SETTINGS['lock_folder']) / 'stop'

class Worker:
    def __init__(self):
        self.active = None
        self.latest = None
        self.latest_automation = None
        latest = CONTROL / 'latest.json'
        if latest.exists():
            self.latest = read_json(latest).get('request_id')
            self.latest_automation = read_json(latest).get('automation_request_id')
        if not self.latest_automation:
            # Older runs have no separate pointer. Recover it from request history.
            candidates = []
            for folder in (CONTROL / 'Runs').iterdir():
                try:
                    if read_request(folder)['action'] == 'run_automation':
                        candidates.append(folder)
                except (OSError, ValueError, KeyError):
                    continue
            if candidates:
                self.latest_automation = max(candidates, key=lambda p: (p/'request.json').stat().st_mtime).name

    def heartbeat(self, state='Online'):
        atomic_json(CONTROL / 'worker.json', {'layout': 'compact-v1', 'state': state,
            'computer': socket.gethostname(), 'process_id': os.getpid(), 'updated_utc': now(),
            'active_request': self.active, 'latest_request': self.latest, 'busy': run_busy(),
            'latest_automation_request': self.latest_automation,
            'default_report_recipients': self.default_recipients()})

    def default_recipients(self):
        try:
            return configured_recipients(Path(SETTINGS['project_folder']) / 'main.py')
        except (OSError, ValueError, SyntaxError):
            return ''

    def reconcile(self):
        for folder in (CONTROL / 'Runs').iterdir():
            if folder.is_dir() and IDS.fullmatch(folder.name):
                path = folder / 'status.json'
                saved = read_json(path) if path.exists() else {}
                if saved.get('status') not in TERMINAL:
                    mark_stopped(folder.name, 'Interrupted', 'Worker restarted. This request will not be replayed automatically; check the log before retrying.')

    def run_request(self, folder):
        self.active = self.latest = folder.name
        capture = folder / 'workflow.log'
        try:
            request = read_request(folder)
            if request['action'] == 'run_automation':
                self.latest_automation = self.active
            atomic_json(CONTROL / 'latest.json', {'request_id': self.active, 'automation_request_id': self.latest_automation})
            if request['action'] == 'reset_processing_state':
                backup = reset_processing_state(folder)
                message = 'Processing state reset. The next manual or scheduled run will process all three files. No import was started.'
                capture.write_text(message + '\n', encoding='utf-8')
                status(self.active, 'State reset', message, requested_by=request['requested_by'],
                       finished_utc=now(), state_backup=backup)
                return
            status(self.active, 'Processing', 'Starting on the import worker.', requested_by=request['requested_by'], started_utc=now())
            self.heartbeat()
            with capture.open('w', encoding='utf-8') as output:
                process = subprocess.Popen([SETTINGS['python_executable'], '-u', str(BACKEND / 'Workflow/run_delta_workflow.py'),
                    '--request-id', self.active], cwd=SETTINGS['project_folder'], stdout=output, stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW, env={**os.environ, 'PYTHONUTF8': '1'})
                if SETTINGS.get('show_progress_window', False):
                    try:
                        subprocess.Popen([SETTINGS['python_executable'], '-u', str(BACKEND / 'Worker/show_progress.py'),
                            '--request-id', self.active], creationflags=subprocess.CREATE_NEW_CONSOLE,
                            env={**os.environ, 'PYTHONUTF8': '1'})
                    except OSError:
                        logging.exception('Could not open the progress viewer; automation continues.')
                while process.poll() is None:
                    try:
                        self.heartbeat()
                    except OSError:
                        logging.exception('Status connection lost; waiting for the running automation.')
                    time.sleep(2)
            saved = read_json(folder / 'status.json')
            if process.returncode != 0 and saved.get('status') not in {'Failed', 'Interrupted'}:
                raise RuntimeError(f'Automation exited with code {process.returncode}. Review the log.')
            if saved.get('status') not in TERMINAL:
                raise RuntimeError('Automation exited without confirming its outcome. Do not retry without checking the log.')
        except Exception as error:
            logging.exception('Request failed')
            try:
                import traceback
                with capture.open('a', encoding='utf-8') as output:
                    traceback.print_exception(error, file=output)
            except OSError:
                logging.exception('Could not save request failure output')
            mark_stopped(self.active, 'Failed', 'The request could not complete. See Live Log for details.')
        finally:
            self.active = None

    def serve(self):
        # A surviving child holds its own lock. Never replay it or run concurrently.
        while run_busy():
            self.heartbeat('Recovering')
            time.sleep(2)
        self.reconcile()
        while True:
            try:
                if STOP.exists():
                    STOP.unlink(); self.heartbeat('Offline'); return
                self.heartbeat()
                if not run_busy():
                    for pending in sorted((CONTROL / 'Queue').iterdir(), key=lambda p: p.stat().st_mtime):
                        if pending.is_dir() and IDS.fullmatch(pending.name) and not pending.is_symlink():
                            claimed = CONTROL / 'Runs' / pending.name
                            if claimed.exists():
                                continue
                            pending.rename(claimed)
                            self.run_request(claimed)
                            break
            except Exception:
                logging.exception('Worker cycle failed; retrying')
            time.sleep(2)

def main():
    Path(SETTINGS['lock_folder']).mkdir(parents=True, exist_ok=True)
    if '--stop' in sys.argv:
        STOP.touch(); return
    if socket.gethostname().casefold() != SETTINGS['worker_computer'].casefold():
        raise RuntimeError('The worker must run on the configured host computer.')
    with local_lock('worker'):
        STOP.unlink(missing_ok=True)
        for path in (CONTROL / 'Queue', CONTROL / 'Runs', REPORTS):
            path.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(handlers=[RotatingFileHandler(Path(SETTINGS['lock_folder']) / 'worker.log',
            maxBytes=1000000, backupCount=2, encoding='utf-8')], level=logging.INFO,
            format='%(asctime)s %(levelname)s %(message)s')
        Worker().serve()

if __name__ == '__main__':
    main()
