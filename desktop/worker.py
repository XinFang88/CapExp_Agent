"""Run one already validated plan without tying up a desktop conversation."""
import json
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

job = Path(sys.argv[1])
engine = Path(__file__).resolve().parent / 'engine/scripts/plan.py'
state = {'started_utc': datetime.now(timezone.utc).isoformat()}


def publish(status, **fields):
    state.update(status=status, **fields)
    tmp = job / 'state.tmp'
    tmp.write_text(json.dumps(state), encoding='utf-8')
    tmp.replace(job / 'state.json')


publish('running')
try:
    with (job / 'run.log').open('wb') as log:
        p = subprocess.run([sys.executable, '-E', '-s', '-X', 'utf8', str(engine),
                            *sys.argv[2:], '--out', str(job / 'output')],
                           stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    publish('complete' if p.returncode == 0 else 'incomplete', exit_code=p.returncode,
            finished_utc=datetime.now(timezone.utc).isoformat(), log=str(job / 'run.log'))
except Exception as exc:
    publish('error', message=str(exc))
    raise
