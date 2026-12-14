"""Reset skip history only; never import or execute main.py."""
from pathlib import Path
import time
from layout_support import BACKEND, SETTINGS, CONTROL, IDS, local_lock, atomic_json

def reset_processing_state(request_folder):
    with local_lock('automation'):
        # Do not apply an old reset after an import, outage, or worker restart.
        if time.time() - (request_folder / 'request.json').stat().st_mtime > 30:
            raise RuntimeError('Reset request expired. Nothing was reset; try again while idle.')
        if any(p.is_dir() and IDS.fullmatch(p.name) for p in (CONTROL / 'Queue').iterdir()):
            raise RuntimeError('Other requests are waiting. Nothing was reset; try again when the queue is empty.')
        state_file = Path(SETTINGS['project_folder']) / 'logs/delta_daily_file_state.json'
        backup = BACKEND / 'Backups/StateResets' / (request_folder.name + '.json')
        if state_file.exists():
            backup.parent.mkdir(parents=True, exist_ok=True)
            # Exclusive creation prevents replay of an already-applied reset request.
            with backup.open('xb') as output:
                output.write(state_file.read_bytes())
        # Keep an empty valid state file so legacy state cannot be loaded instead.
        atomic_json(state_file, {'source_files': {}})
        return str(backup) if backup.exists() else None
