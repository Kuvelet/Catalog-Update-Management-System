"""Observe the unchanged automation; its own main() owns imports and email."""
import argparse
from datetime import datetime
import importlib.util
import hashlib
import logging
import os
from pathlib import Path
import shutil
import traceback
from layout_support import SETTINGS, CONTROL, REPORTS, IDS, local_lock, now, status, read_request, read_json
from run_reporting import RunReporting

def execute(request_id):
    results = []
    report_folder = None
    published = set()
    folder = REPORTS / (datetime.now().strftime('%Y-%m-%d_%H%M%S') + '_' + request_id)

    def publish_result(result):
        nonlocal report_folder
        if not result.get('result_zip_path') or not result.get('status', '').startswith('PROCESSED'):
            return True
        source = Path(result['result_zip_path'])
        if source in published:
            return True
        temporary = folder / (source.name + '.partial')
        try:
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, temporary)
            def digest(path):
                with path.open('rb') as stream:
                    return hashlib.file_digest(stream, 'sha256').digest()
            if temporary.stat().st_size != source.stat().st_size or digest(temporary) != digest(source):
                raise OSError('App report copy did not match the verified result ZIP.')
            os.replace(temporary, folder / source.name)
            published.add(source)
            report_folder = str(folder)
            reporting.publish('Processing', result['file_name'] + ': report available.', reports_folder=report_folder)
            return True
        except Exception:
            logging.exception('App report copy unavailable; automation continues and will retry the copy at completion.')
            return False
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    with local_lock('automation'):
        saved = read_json(CONTROL / 'Runs' / request_id / 'status.json')
        reporting = RunReporting(request_id, saved.get('started_utc') or now())
        reporting.publish('Processing', 'Starting the Delta automation.')
        project = Path(SETTINGS['project_folder'])
        os.chdir(project)
        try:
            request = read_request(CONTROL / 'Runs' / request_id)
            if request['action'] != 'run_automation':
                raise ValueError('Not an automation request.')
            spec = importlib.util.spec_from_file_location('delta_existing_automation', project / 'main.py')
            automation = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(automation)
            reporting.configure(automation.FILE_CONFIGS)
            reporting.timeout_seconds = getattr(automation, 'ZIP_SEARCH_TIMEOUT_SECONDS', 43200)
            if 'report_recipients' in request:
                automation.COMPLETED_RUN_EMAIL_RECIPIENTS = request['report_recipients']
            # AUTOMATION_FAILURE_EMAIL_RECIPIENTS stays exactly as defined in main.py.
            original = automation.process_delta_file

            def observed(file_config, file_state):
                reporting.begin_file(file_config['file_name'])
                result = original(file_config, file_state)
                results.append(result)
                reporting.file_result(result)
                publish_result(result)
                return result

            automation.process_delta_file = observed
            automation.main()
        except Exception as error:
            traceback.print_exc()
            reporting.fail(error)
            return 1

        errors = any(r['status'] == 'PROCESSED WITH ERRORS' for r in results)
        skipped = sum(r['status'] == 'SKIPPED' for r in results)
        final_state = 'Completed with errors' if errors else 'Completed'
        message = ('Completed with processing errors; the normal FAILED email was sent.' if errors
                   else f'Completed successfully. {skipped} file(s) skipped; SUCCESS email sent.')
        copies_complete = all([publish_result(result) for result in results])
        if not copies_complete:
            message += ' App report copies are incomplete; see email attachments and the log.'
        reporting.finish(final_state, message, reports_folder=report_folder)
        return 0

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--request-id', required=True)
    args = parser.parse_args()
    if not IDS.fullmatch(args.request_id):
        parser.error('Invalid request identifier')
    raise SystemExit(execute(args.request_id))
