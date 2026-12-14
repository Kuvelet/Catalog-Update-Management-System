"""Read-only readiness checks, or isolated fake-workflow integration tests."""
import ast
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import zipfile

BACKEND = Path(__file__).resolve().parents[1]

def self_test():
    # Every test uses a new local root and a fake main.py; no PIM, Outlook or production queue.
    with tempfile.TemporaryDirectory(prefix='DeltaDaily-test-') as temp:
        root = Path(temp)
        backend = root / 'Backend'
        for name in ('Workflow', 'Worker'):
            shutil.copytree(BACKEND / name, backend / name, ignore=shutil.ignore_patterns('__pycache__', 'Automation'))
        (backend / 'Config').mkdir()
        project = root / 'FakeProject'; project.mkdir()
        share = root / 'Shared'
        for name in ('Control/Queue', 'Control/Runs', 'Reports'):
            (share / name).mkdir(parents=True)
        settings = {'shared_root': str(share), 'project_folder': str(project),
                    'python_executable': sys.executable, 'worker_computer': socket.gethostname(),
                    'lock_folder': str(root / 'Locks')}
        (backend / 'Config/settings.json').write_text(json.dumps(settings))
        fake = '''import os
FILE_CONFIGS = [{'file_name': name} for name in ['Flip', 'Part', 'Interchange']]
from pathlib import Path
import zipfile
def process_delta_file(config, state):
    mode = (Path(__file__).parent / 'mode.txt').read_text()
    if mode.startswith('PROCESSED') and config['file_name'] != 'Flip':
        from layout_support import REPORTS
        previous = 'Flip' if config['file_name'] == 'Part' else 'Part'
        # This fake workflow checks publication before the next import starts.
        import sys
        request_id = sys.argv[sys.argv.index('--request-id') + 1]
        archives = list(REPORTS.glob('*_' + request_id + '/' + previous + '~Import.zip'))
        assert len(archives) == 1, 'Previous result was not published before the next file'
        assert not list(archives[0].parent.glob('*.partial')), 'Partial report exposed'
        with zipfile.ZipFile(archives[0]) as z: assert z.testzip() is None
    if mode == 'Failed':
        raise RuntimeError('Simulated automation failure')
    result = {'file_name': config['file_name'], 'status': mode}
    if mode.startswith('PROCESSED'):
        path = Path(__file__).parent / (config['file_name'] + '~Import.zip')
        with zipfile.ZipFile(path, 'w') as z: z.writestr(config['file_name'], 'test input')
        result['result_zip_path'] = path
    return result
def main():
    for name in ['Flip', 'Part', 'Interchange']:
        print('SIMULATION live output: ' + name, flush=True)
        process_delta_file({'file_name': name}, {})
'''
        fake += """
COMPLETED_RUN_EMAIL_RECIPIENTS = 'usual@example.com'
AUTOMATION_FAILURE_EMAIL_RECIPIENTS = 'owner@example.com'
workflow_main = main
def main():
    try:
        workflow_main()
    except Exception:
        (Path(__file__).parent / 'sent-to.txt').write_text(AUTOMATION_FAILURE_EMAIL_RECIPIENTS)
        raise
    (Path(__file__).parent / 'sent-to.txt').write_text(COMPLETED_RUN_EMAIL_RECIPIENTS)
"""
        (project / 'main.py').write_text(fake)
        driver = '''import sys,json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / 'Worker'))
from delta_worker import Worker
from layout_support import *
request_id = sys.argv[1]
pending = CONTROL / 'Queue' / request_id
claimed = CONTROL / 'Runs' / request_id
pending.rename(claimed)
Worker().run_request(claimed)
print(json.dumps(read_json(claimed / 'status.json')))
'''
        (backend / 'test_driver.py').write_text(driver)
        cases = [('PROCESSED WITHOUT ERRORS', 'Completed'), ('PROCESSED WITH ERRORS', 'Completed with errors'),
                 ('SKIPPED', 'Completed'), ('Failed', 'Failed'), ('PROCESSED WITHOUT ERRORS', 'Completed'), ('PROCESSED WITH ERRORS', 'Completed with errors'), ('Failed', 'Failed'), ('SKIPPED', 'Completed')]
        for index, (mode, expected) in enumerate(cases, 1):
            request_id = f'{index:032x}'
            (project / 'mode.txt').write_text(mode)
            pending = share / 'Control/Queue' / request_id; pending.mkdir()
            payload = {'version': 1, 'request_id': request_id, 'action': 'run_automation', 'requested_by': 'Isolated test'}
            if index in (5, 6, 7): payload['report_recipients'] = 'chosen@example.com;second@example.com'
            (pending / 'request.json').write_text(json.dumps(payload))
            run = subprocess.run([sys.executable, str(backend / 'test_driver.py'), request_id], capture_output=True, text=True, timeout=30)
            assert run.returncode == 0, run.stderr
            result = json.loads(run.stdout)
            assert result['status'] == expected, result
            assert result['started_utc'] and result['finished_utc'] and result['elapsed_seconds'] >= 0
            assert len(result['files']) == 3
            if mode == 'Failed':
                assert result['files'][0]['status'] == 'FAILED'
                assert all(r['status'] == 'NOT RUN' for r in result['files'][1:])
                assert 'Flip failed:' in result['message']
            else:
                assert all(r['status'] == mode for r in result['files'])
            expected_mail = 'owner@example.com' if mode == 'Failed' else payload.get('report_recipients', 'usual@example.com')
            assert (project / 'sent-to.txt').read_text() == expected_mail
            if index in (5, 6, 7, 8): print('PASS: recipient routing', index, expected_mail)
            log = (share / 'Control/Runs' / request_id / 'workflow.log').read_text()
            assert 'SIMULATION live output' in log
            if mode.startswith('PROCESSED'):
                folder = Path(result['reports_folder'])
                assert len(list(folder.glob('*.zip'))) == 3
                for archive in folder.glob('*.zip'):
                    with zipfile.ZipFile(archive) as z: assert z.testzip() is None
            if mode == 'Failed':
                assert 'live output: Part' not in log
            print('PASS:', mode, '->', expected, '| captured live log')

        summary_probe = '''import sys,io,contextlib,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent/'Workflow'))
sys.path.insert(0,str(Path(__file__).resolve().parent/'Worker'))
from layout_support import *
from run_reporting import RunReporting,mark_stopped
from show_progress import follow
request_id='c'*32
folder=CONTROL/'Runs'/request_id;folder.mkdir()
report=RunReporting(request_id,now())
report.begin_file('Flip.flip')
assert read_json(folder/'status.json')['files'][0]['status']=='Processing'
report.file_result({'file_name':'Flip.flip','status':'SKIPPED'})
report.begin_file('PartAdd.part')
class ErrorReportNotGeneratedError(RuntimeError): pass
error=ErrorReportNotGeneratedError('private path must not appear')
error.matching_zip_path='private'
report.file_result({'file_name':'PartAdd.part','status':'FAILED','exception':error,'failure_reason':'ERROR REPORT NOT GENERATED'})
report.fail(error)
saved=read_json(folder/'status.json')
assert saved['files'][0]['status']=='SKIPPED'
assert saved['files'][1]['detail']=='Required error report was not received within 12 hours.'
assert saved['files'][2]['status']=='NOT RUN'
assert 'private' not in json.dumps(saved)
assert 'PartAdd.part failed:' in saved['message']
(folder/'workflow.log').write_text('Simulated progress log\\n',encoding='utf-8')
for state in ('Completed','Completed with errors','Failed','Interrupted'):
    status(request_id,state,'Simulated final result')
    capture=io.StringIO()
    with contextlib.redirect_stdout(capture):
        assert follow(request_id,control=CONTROL,interval=.01,linger=0)==0
    assert 'Simulated progress log' in capture.getvalue()
    assert state+':' in capture.getvalue()
report.begin_file('Interchange.interchange')
mark_stopped(request_id,'Interrupted','Worker restarted')
assert read_json(folder/'status.json')['files'][2]['status']=='Interrupted'
print('PASS: live per-file summary, named failure, remaining files, privacy, interrupted status, and progress viewer terminal outcomes')
'''
        (backend / 'summary_probe.py').write_text(summary_probe)
        subprocess.run([sys.executable, str(backend / 'summary_probe.py')], check=True, timeout=15)
        probes = '''import subprocess,sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / 'Workflow'))
from layout_support import *
with local_lock('automation'):
    code = "import sys;sys.path.insert(0,sys.argv[1]);from layout_support import run_busy;assert run_busy()"
    subprocess.run([sys.executable,'-c',code,str(BACKEND/'Workflow')],check=True)
assert not run_busy()
bad=CONTROL/'Queue'/('f'*32);bad.mkdir()
atomic_json(bad/'request.json',{'version':1,'request_id':bad.name,'action':'arbitrary_command','requested_by':'test'})
try: read_request(bad)
except ValueError: pass
else: raise AssertionError('Unsupported action accepted')
atomic_json(bad/'request.json',{'version':1,'request_id':bad.name,'action':'run_automation','requested_by':'test','command':'bad'})
try: read_request(bad)
except ValueError: pass
else: raise AssertionError('Extra command accepted')
from email_recipients import normalize_recipients,configured_recipients
assert normalize_recipients('one@example.com, two@example.com;one@example.com') == 'one@example.com;two@example.com'
for bad_value in ('', 'bad', 'one@example.com;','one@example.com\\r\\nBcc: bad@example.com',None):
    try: normalize_recipients(bad_value)
    except ValueError: pass
    else: raise AssertionError('Invalid recipients accepted')
assert configured_recipients(Path(SETTINGS['project_folder'])/'main.py') == 'usual@example.com'
atomic_json(bad/'request.json',{'version':1,'request_id':bad.name,'action':'reset_processing_state','requested_by':'test','report_recipients':'one@example.com'})
try: read_request(bad)
except ValueError: pass
else: raise AssertionError('Recipients accepted for reset')
print('PASS: cross-process lock, fixed-action and recipient validation')
'''
        (backend / 'probes.py').write_text(probes)
        subprocess.run([sys.executable, str(backend / 'probes.py')], check=True, timeout=15)
        scheduled = subprocess.run([sys.executable, str(backend / 'Worker/submit_scheduled.py')],
                                   capture_output=True, text=True, timeout=25)
        assert scheduled.returncode == 0, scheduled.stderr
        queued = [p for p in (share / 'Control/Queue').iterdir() if p.name != 'f' * 32]
        assert len(queued) == 1
        request = json.loads((queued[0] / 'request.json').read_text())
        assert request['requested_by'] == 'Windows Task Scheduler'
        print('PASS: scheduled entry point submits exactly one fixed-workflow request')
        reset_probe = '''import sys,os,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent/'Worker'))
from delta_worker import Worker
from reset_processing_state import reset_processing_state
from layout_support import *
for folder in (CONTROL/'Queue').iterdir():
    (folder/'request.json').unlink()
    folder.rmdir()
logs=Path(SETTINGS['project_folder'])/'logs';logs.mkdir()
state=logs/'delta_daily_file_state.json'
original=b'{"source_files":{"example":{"mtime_ns":123}}}'
state.write_bytes(original)
(logs/'flip_file_state.json').write_bytes(original)
(logs/'existing.log').write_text('preserve this log')
folder=CONTROL/'Runs'/('a'*32);folder.mkdir()
request=folder/'request.json'
atomic_json(request,{'version':1,'request_id':folder.name,'action':'reset_processing_state','requested_by':'test'})
with local_lock('automation'):
    try: reset_processing_state(folder)
    except OSError: pass
    else: raise AssertionError('Reset allowed while automation lock was held')
assert state.read_bytes()==original
os.utime(request,(time.time()-60,time.time()-60))
try: reset_processing_state(folder)
except RuntimeError: pass
else: raise AssertionError('Expired reset accepted')
assert state.read_bytes()==original
os.utime(request,None)
queued=CONTROL/'Queue'/('b'*32);queued.mkdir()
try: reset_processing_state(folder)
except RuntimeError: pass
else: raise AssertionError('Reset accepted with queued requests')
queued.rmdir()
assert state.read_bytes()==original
before=read_json(CONTROL/'latest.json')['automation_request_id']
Worker().run_request(folder)
assert read_json(CONTROL/'latest.json')['automation_request_id']==before
result=read_json(folder/'status.json')
assert result['status']=='State reset',result
assert read_json(state)=={'source_files':{}}
assert Path(result['state_backup']).read_bytes()==original
assert (logs/'existing.log').read_text()=='preserve this log'
assert (logs/'flip_file_state.json').read_bytes()==original
assert 'SIMULATION' not in (folder/'workflow.log').read_text()
print('PASS: reset backup, empty valid state, busy/queued/expired rejection; no import or log deletion')
'''
        (backend / 'reset_probe.py').write_text(reset_probe)
        subprocess.run([sys.executable, str(backend / 'reset_probe.py')], check=True, timeout=15)
    print('All isolated tests passed. No production automation was run.')

def check():
    # The private backup manifest and branded assets stay outside this source release.
    scripts = list((BACKEND / 'Workflow').rglob('*.py')) + list((BACKEND / 'Worker').glob('*.py'))
    for file in scripts:
        if '.venv' not in file.parts:
            ast.parse(file.read_text(encoding='utf-8-sig'), filename=str(file))
    assert (BACKEND / 'Workflow/Automation/main.py').is_file()
    assert (BACKEND / 'AppSource/DeltaDaily.Launcher.csproj').is_file()
    print('PASS: Python syntax and required source files')


if __name__ == '__main__':
    if '--self-test' in sys.argv: self_test()
    else: check()
