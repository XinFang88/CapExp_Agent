"""CapExp local MCP tools. The client supplies basenames, never executable commands."""
import csv
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
from typing import Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field
from mcp.types import ToolAnnotations

BASE = Path(__file__).resolve().parent
ENGINE = BASE / 'engine' / 'scripts' / 'plan.py'
WORK = Path(sys.argv[1]).resolve() if __name__ == '__main__' else Path.home() / 'CapExp'
INPUTS = WORK / 'Inputs'
RUNS = WORK / 'Runs'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
TOOLS = FastMCP('CapExp', instructions=(
    'Use capexp_systems to find a grid, then validate before planning. Do not substitute an example '
    'for missing data. Call capexp_results on the returned job ID. Distinguish simulation completion '
    'from frequency and resource assessments. Never report a pass for missing or incomplete ANDES runs.'))
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
CREATE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)


class Goal(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    name: str = Field(pattern=r'^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}$')
    basis: Literal['energy', 'capacity']
    relation: Literal['at_least', 'exact']
    load_factor: float = Field(gt=0)
    renewable: float | None = Field(default=None, ge=0, le=1)
    wind: float | None = Field(default=None, ge=0, le=1)
    solar: float | None = Field(default=None, ge=0, le=1)
    storage_min_mw: float | None = Field(default=None, ge=0)
    storage_max_mw: float | None = Field(default=None, ge=0)
    trip: str | None = None


def check(ok, message):
    if not ok:
        raise ValueError(message)


def local(folder, name):
    check(name and name not in ('.', '..') and not any(x in name for x in '/\\:\0')
          and name == name.strip() and not name.endswith('.'), 'Use a single local file name.')
    check(not re.match(r'(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.|$)', name),
          'Reserved file name.')
    p = folder / name
    check(not p.is_symlink() and p.resolve().parent == folder.resolve(), 'File outside the study folder.')
    return p


def source(system):
    p = local(INPUTS, system)
    check(p.suffix.lower() in ('.xlsx', '.json') and not p.name.lower().endswith('.andes.json')
          and p.is_file(), 'Choose a grid returned by capexp_systems.')
    return p


def command(*args):
    return [sys.executable, '-E', '-s', '-X', 'utf8', str(ENGINE), *map(str, args)]


def invoke(*args):
    # The MCP client owns stdin. A child opening that pipe while the server is
    # reading its next message can block at startup on Windows.
    proc = subprocess.run(command(*args), cwd=BASE, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=90, creationflags=NO_WINDOW)
    check(proc.returncode == 0, proc.stderr[-1200:] or 'Could not validate the study.')
    return proc.stdout


def pair(p, mode):
    sidecar = local(INPUTS, p.stem + '.andes.json')
    if mode == 'required':
        check(sidecar.is_file(), 'ANDES requires the matching .andes.json in Inputs.')
    return None if mode == 'off' or not sidecar.is_file() else sidecar


@TOOLS.tool(annotations=READ)
def capexp_systems() -> dict:
    """List local workbooks and JSON grids in CapExp/Inputs, companion files and recent job IDs.
    QuickCheck is a 50 Hz smoke test. CapExp_System_Template is a synthetic 60 Hz three-bus example.
    CapExp_IEEE39_Template uses three annual nameplate targets. For 50% annual solar energy,
    use IEEE39_SolarE50_Open.xlsx with primary_response=True and andes='off'."""
    systems = []
    for p in sorted(INPUTS.iterdir()):
        if p.name.startswith(('.', '~$')) or not p.is_file() or p.is_symlink():
            continue
        try:
            p = source(p.name)
            systems.append({'file': p.name, 'andes_file_present': bool(pair(p, 'auto'))})
        except ValueError:
            continue
    jobs = sorted((p for p in RUNS.iterdir() if not p.is_symlink() and p.is_dir()
                   and re.fullmatch('[a-f0-9]{16}', p.name)), key=lambda p: p.stat().st_mtime,
                  reverse=True)
    return {'inputs': str(INPUTS), 'systems': systems, 'recent_jobs': [p.name for p in jobs[:10]]}


@TOOLS.tool(annotations=READ)
def capexp_validate(system: str, andes: Literal['auto', 'required', 'off'] = 'auto',
                    primary_response: bool = False) -> dict:
    """Validate the named input, existing planning targets and matching dynamic parameters.
    Reports schema and assumptions only. All shares are fractions."""
    p = source(system)
    check(not (primary_response and andes=='required'),'Use separate reserve and ANDES studies.')
    d = None if primary_response else pair(p, andes)
    return json.loads(invoke('--system', p, '--andes', d or 'off', '--validate',
                             *(['--primary-response'] if primary_response else [])))


@TOOLS.tool(annotations=CREATE)
def capexp_parameters(system: str) -> dict:
    """Create an illustrative ANDES parameter file for this grid's IDs. Never overwrites a file.
    Ask users to review all dynamic assumptions before relying on a study."""
    p = source(system)
    d = local(INPUTS, p.stem + '.andes.json')
    check(not d.exists(), 'Parameter file already exists. Edit a copy instead.')
    invoke('--system', p, '--andes-template', d)
    return {'illustrative': True, 'review_required': str(d)}


def start(args, job):
    with (job / 'launch.log').open('xb') as log:
        proc = subprocess.Popen([sys.executable, '-I', '-X', 'utf8', str(BASE / 'worker.py'),
                                 str(job), *map(str, args)], cwd=BASE, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=log, creationflags=NO_WINDOW)
    return {'job_id': job.name, 'status': 'submitted', 'next': 'Poll capexp_results for this job.',
            'process_id': proc.pid}


def new_job():
    job = RUNS / uuid.uuid4().hex[:16]
    job.mkdir()
    return job


@TOOLS.tool(annotations=CREATE)
def capexp_run(system: str, andes: Literal['auto', 'required', 'off'] = 'auto',
               scenarios: list[Goal] | None = None, trip: str | None = None,
               hour: int | None = None, primary_response: bool = False) -> dict:
    """Schedule expansion planning for an Inputs grid and return a job ID.
    Use primary_response=True for hourly co-optimization of SG and IBR reserve, virtual inertia and droop.
    This mode uses aggregate frequency constraints for all individual injection losses and skips automatic ANDES.
    Default retains the workbook objectives. Optional scenarios REPLACE the entire table.
    Specify 0.75 for 75%, wind/solar as fractions, storage in MW and load_factor=1 for unchanged load.
    Include any original constraints to keep. Optional trip is largest, largest_capacity or an online
    synchronous generator ID. A top-level trip replaces all scenario trips. Hour is one-based. Use required for ANDES, off for planning alone.
    The automatic mode runs ANDES if a companion exists. Inspect parameter_source before interpretation."""
    p = source(system)
    check(not (primary_response and andes=='required'),'Use separate reserve and ANDES studies.')
    d = None if primary_response else pair(p, andes)
    job = new_job()
    snap = job / 'input'
    snap.mkdir()
    grid = snap / ('grid' + p.suffix.lower())
    shutil.copyfile(p, grid)
    opts = ['--system', grid, '--andes', 'off']
    if d:
        params = snap / 'grid.andes.json'
        shutil.copyfile(d, params)
        opts[-1] = params
    if primary_response:
        opts.append('--primary-response')
    patch = {}
    if scenarios is not None:
        check(len(scenarios) > 0, 'Specify one or more scenarios.')
        patch['Scenarios'] = [s.model_dump() for s in scenarios]
    if trip is not None or hour is not None:
        original = json.loads(invoke(*opts, '--validate'))
        freq = original['frequency']
        check(freq, 'Provide a complete Frequency row before changing the trip or hour.')
        if trip is not None:
            freq[0]['trip'] = trip
            targets = patch.get('Scenarios', original['targets'])
            if any(s.get('trip') is not None for s in targets):
                patch['Scenarios'] = [dict(s, trip=None) for s in targets]
        if hour is not None:
            freq[0]['hour'] = hour
        patch['Frequency'] = freq
    if patch:
        changes = snap / 'objectives.json'
        changes.write_text(json.dumps(patch), encoding='utf-8')
        opts.extend(['--config', changes])
    data = json.loads(invoke(*opts, '--validate'))
    for goal in data['targets']:
        local(job, goal['name'])
    return {**start(opts, job), 'grid': system, 'objectives': data['targets'], 'primary_response':primary_response,
            'parameter_source': data.get('parameter_source'), 'simulation_requested': bool(d)}


@TOOLS.tool(annotations=CREATE)
def capexp_benchmark(pv_percent: list[float], hours: int = 168) -> dict:
    """Run the built-in IEEE 39-bus study only when explicitly requested. Give exact solar
    capacity percentages such as [30,40,50]. The separate benchmark retains the original battery limits and uses an aggregate
    frequency screen. Use capexp_run for actual ANDES simulations on custom systems."""
    check(pv_percent and all(0 <= x <= 100 for x in pv_percent) and 1 <= hours <= 8760,
          'Give percentages from 0 to 100 and 1 to 8760 hours.')
    job = new_job()
    config = job / 'benchmark.json'
    config.write_text(json.dumps([{'name':f'PV{i+1}', 'hours':hours, 'target_pct':x, 'screen':{},
                                  'storage_site_limits':'notebook', 'storage_max_mw':2600}
                                  for i,x in enumerate(pv_percent)]), encoding='utf-8')
    return start(['--config', config], job)


def get_job(job_id):
    check(re.fullmatch('[0-9a-f]{16}', job_id), 'Invalid job ID.')
    job = local(RUNS, job_id)
    check(job.is_dir(), 'Unknown job.')
    return job


@TOOLS.tool(annotations=READ)
def capexp_results(job_id: str) -> dict:
    """Poll an existing job. Return economic metrics, ANDES completion and engineering status,
    report location and any failures. A finished job may have failed frequency or device checks.
    Incomplete ANDES is inconclusive. Do not label planning alone a dynamic validation."""
    job = get_job(job_id)
    state = local(job, 'state.json')
    if not state.exists():
        if (job / 'launch.log').is_file() and (job / 'launch.log').stat().st_size:
            return {'status':'launch_error', 'folder':str(job)}
        return {'status':'starting', 'folder':str(job)}
    result = json.loads(state.read_text(encoding='utf-8'))
    root = local(job, 'output')
    result.update(job_id=job_id, folder=str(root))
    if result['status'] == 'running':
        return result
    comp = local(root, 'comparison.csv')
    if comp.is_file():
        with comp.open(encoding='utf-8', newline='') as f:
            result['comparison'] = list(csv.DictReader(f))
        for row in result['comparison']:
            folder = local(root, row['name'])
            metadata = local(folder, 'result.json')
            if metadata.is_file():
                planning = json.loads(metadata.read_text(encoding='utf-8'))
                if 'primary' in planning:
                    row['primary'] = planning['primary']
                if planning.get('topology', {}).get('status') == 'complete':
                    row['topology'] = {name: str(local(folder, name)) for name in planning['topology']['files']}
                if 'topology_error' in planning:
                    row['topology_error'] = planning['topology_error']
            f = local(local(root, row['name']), 'andes_result.json')
            if f.is_file():
                sim = json.loads(f.read_text(encoding='utf-8'))
                row['andes'] = {k:sim[k] for k in (
                    'completed','version','parameters','trip_verified','power_flow_converged',
                    'initialized','status','frequency_status','thresholds','worst_nadir',
                    'worst_rocof','resource_violations','sg_overload_review','error') if k in sim}
    errors = local(root, 'errors.json')
    if errors.is_file():
        result['errors'] = json.loads(errors.read_text(encoding='utf-8'))
    report = local(root, 'CapExp_ANDES_Validation.html')
    if report.is_file():
        result['report'] = str(report)
    for name, key in [('CapExp_Topology.html', 'topology_report'), ('CapExp_Topologies.pdf', 'topology_pdf')]:
        file = local(root, name)
        if file.is_file():
            result[key] = str(file)
    return result


@TOOLS.tool(annotations=READ)
def capexp_table(job_id: str, scenario: str,
                 table: Literal['assets','lines','hourly','flows','dispatch','soc','andes_metrics',
                                'andes_response','andes_frequency','andes_limits','andes_machines','loads','reserve',
                                'virtual_m_s','virtual_inverse_droop','governor_inverse_droop',
                                'outages','frequency','response','controller_check','minimum_ibr_reserve',
                                'inverter_limits'],
                 offset: int = 0, limit: int = 20) -> dict:
    """Read up to 100 rows of one saved planning or ANDES table. Offsets start at zero."""
    from itertools import islice
    check(0 <= offset <= 10000000 and 1 <= limit <= 100, 'Invalid page.')
    root = local(get_job(job_id), 'output')
    file = local(local(root, scenario), table + '.csv')
    with file.open(encoding='utf-8', newline='') as f:
        return {'rows': list(islice(csv.DictReader(f), offset, offset+limit)), 'file': str(file)}


if __name__ == '__main__':
    for path in (INPUTS, RUNS):
        path.mkdir(parents=True, exist_ok=True)
        check(not path.is_symlink() and path.resolve().parent == WORK, 'Invalid workspace.')
    TOOLS.run(transport='stdio')
