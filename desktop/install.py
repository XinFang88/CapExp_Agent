"""Installer entry point for the checked desktop archive. Runs inside managed Python."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile

VERSION = '0.2.6'
PLUGIN = 'capexp-desktop'


def atomic(path, data, previous=None):
    """Refuse concurrent changes. Make a private timestamped copy before modifying settings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError(f'Refusing to replace a symbolic link at {path}')
    if previous == data:
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        current = path.read_bytes() if path.exists() else None
        if previous != current:
            raise RuntimeError(f'{path.name} changed. Quit the app and run setup again.')
        if previous is not None:
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]
            backup = path.with_name(path.name + '.before-capexp-' + stamp)
            with os.fdopen(os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as f:
                f.write(previous)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError('Duplicate JSON keys. Existing settings were left unchanged.')
    return obj


def settings(file, default, change):
    if file.is_symlink():
        raise ValueError(f'Cannot merge a linked file at {file}')
    raw = file.read_bytes() if file.exists() else None
    obj = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique) if raw is not None else default
    if not isinstance(obj, dict):
        raise ValueError('Expected an object in ' + str(file))
    before = encode(obj)
    change(obj)
    if raw is None or before != encode(obj):
        atomic(file, encode(obj), raw)
    return obj


def bridge(python, app, work):
    return {'command': str(python), 'args': ['-I', '-X', 'utf8', str(app / 'server.py'), str(work)]}


def claude_location(home, platform, env):
    if platform == 'win32':
        packages = Path(env['LOCALAPPDATA']) / 'Packages'
        msix = packages / 'Claude_pzs8sxrjxfjjc/LocalCache/Roaming/Claude'
        if msix.is_dir():
            return msix
        return Path(env['APPDATA']) / 'Claude'
    return home / 'Library/Application Support/Claude'


def connect_claude(folder, config, home):
    if not folder.is_dir():
        return 'Claude Desktop was not detected. Open Claude once, quit it and rerun setup to connect.'
    path = folder / 'claude_desktop_config.json'

    def update(obj):
        servers = obj.setdefault('mcpServers', {})
        if not isinstance(servers, dict):
            raise ValueError('The existing Claude mcpServers setting needs review.')
        old = servers.get(PLUGIN)
        if PLUGIN in servers and old != config:
            if not isinstance(old, dict):
                raise ValueError('A different entry already uses this name.')
            args = old.get('args')
            expected = home / '.capexp/releases'
            if not isinstance(args, list) or len(args) != 5 or not isinstance(args[3], str):
                raise ValueError('Another Claude server uses the CapExp name.')
            old_app = Path(args[3]).parent
            old_py = old_app / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
            if (old_app.parent != expected or old != bridge(old_py, old_app, home / 'CapExp')):
                raise ValueError('Existing Claude configuration differs. No changes made.')
        servers[PLUGIN] = config

    settings(path, {}, update)
    return 'Local tools registered. Reopen Claude Desktop and allow CapExp when prompted.'


def connect_chatgpt(home, app, config, cli=None):
    source = app / 'plugin'
    components = {'mcp.json': encode({
        '$schema':'https://agent-plugins.org/schemas/1.0.0/mcp.schema.json',
        'mcpServers':{'capexp':{'type':'stdio', **config}}}),
        'plugin.json': encode({
            '$schema':'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json',
            'name':PLUGIN, 'version':VERSION, 'description':'Local capacity planning and ANDES validation.',
            'extensions':{'com.openai':{'requires_local_executor':True,
                'interface':{'displayName':'CapExp Desktop','shortDescription':'Plan grid investments and simulate frequency with ANDES.'}}}}),
        'skills/capexp-desktop/SKILL.md': (app / 'desktop-skill.md').read_bytes()}
    for key, data in components.items():
        file = source / key
        if file.exists() and file.read_bytes() != data:
            raise ValueError(f'Unexpected local plugin file at {file}. Resolve it before setup.')
        if not file.exists():
            atomic(file, data)
    path = home / '.agents/plugins/marketplace.json'
    entry = {'name':PLUGIN, 'source':{'source':'local','path':'./'+source.relative_to(home).as_posix()},
             'policy':{'installation':'INSTALLED_BY_DEFAULT','authentication':'ON_INSTALL'},
             'category':'Productivity'}

    def update(obj):
        if not isinstance(obj.get('name'), str) or not isinstance(obj.get('plugins'), list):
            raise ValueError('Existing plugin catalog needs review.')
        plugins = obj['plugins']
        for i, item in enumerate(plugins):
            if not isinstance(item, dict):
                raise ValueError('Invalid plugin catalog entry.')
            if item.get('name') == PLUGIN:
                src = item.get('source', {})
                if not isinstance(src, dict) or not re.fullmatch(
                        r'\./\.capexp/releases/[0-9.]+/plugin', str(src.get('path',''))):
                    raise ValueError('A different plugin uses the same name.')
                prior = {**entry, 'source':{**entry['source'], 'path':src['path']}}
                if item != prior:
                    raise ValueError('Existing CapExp catalog entry differs. Retained current settings.')
                plugins[i] = entry
                return
        plugins.append(entry)

    market = settings(path, {'name':'capexp-local','plugins':[]}, update)['name']
    if cli and re.fullmatch('[A-Za-z0-9_.-]+', market):
        selector = PLUGIN + '@' + market
        try:
            subprocess.run([cli,'plugin','add',selector,'--json'], cwd=home, capture_output=True,
                           timeout=60, check=True)
            data = subprocess.check_output([cli,'plugin','list','--json'], cwd=home, timeout=60)
            if any(row.get('pluginId') == selector and row.get('installed') and row.get('enabled')
                   for row in json.loads(data)['installed']):
                return 'Enabled in the local Codex catalog. Restart ChatGPT desktop and check CapExp Desktop in Plugins.'
        except (OSError, subprocess.SubprocessError, KeyError, ValueError):
            pass
    return f'Restart ChatGPT desktop. In Plugins, choose {market} and install CapExp Desktop if prompted.'


def install_clients(home, app, python, work, claude, cli):
    config = bridge(python, app, work)
    results = {}
    for label, connect, args in [('ChatGPT', connect_chatgpt, (home, app, config, cli)),
                                 ('Claude', connect_claude, (claude, config, home))]:
        try:
            results[label] = connect(*args)
        except (ValueError, TypeError, RuntimeError, OSError) as exc:
            results[label] = 'Needs attention. ' + str(exc)
        print(label, results[label], flush=True)
    return results


def unpack(archive, app):
    with zipfile.ZipFile(archive) as package:
        for name in package.namelist():
            if name == '__main__.py':
                continue
            path = app / name
            if not path.resolve().is_relative_to(app.resolve()) or path.is_symlink():
                raise ValueError('Unexpected installation path.')
            data = package.read(name)
            if not path.exists():
                atomic(path, data)
            elif path.read_bytes() != data:
                raise RuntimeError(f'Existing files differ in {app}. Move that release folder aside and rerun setup.')


def copy_grids(app, folder):
    folder.mkdir(parents=True, exist_ok=True)
    ieee = {'CapExp_IEEE39_Template.xlsx': 'CapExp_IEEE39',
            'IEEE39_SolarE50_Open.xlsx': 'IEEE39_SolarE50_Open'}
    for src in (app / 'engine/assets').iterdir():
        if src.name.startswith(('CapExp_System_', 'QuickCheck.')) or src.name in ieee:
            dest = folder / src.name
            if (src.name in ieee and dest.exists()
                    and (dest.is_symlink() or not dest.is_file() or dest.read_bytes() != src.read_bytes())):
                # Preserve edits and make the revised planning defaults available on upgrade.
                dest = folder / f'{ieee[src.name]}_{VERSION}.xlsx'
            if not dest.exists():
                atomic(dest, src.read_bytes())


def install(home, archive, uv):
    base = home / '.capexp'
    app = base / 'releases' / VERSION
    work = home / 'CapExp'
    app.mkdir(parents=True, exist_ok=True)
    unpack(archive, app)
    venv = app / '.venv'
    python = venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    def run(*args):
        subprocess.run([uv, '--no-config', *args], cwd=app, check=True)
    if not python.exists():
        run('venv', '--managed-python', '--python', '3.12', str(venv))
    print('Installing ANDES and the local tools. This can take several minutes.', flush=True)
    run('pip','install','--python',str(python),'-r',str(app / 'requirements.txt'))
    run('pip','check','--python',str(python))
    print('Checking Excel inputs and running a 50 Hz generator trip. The first run prepares ANDES models.', flush=True)
    with tempfile.TemporaryDirectory(dir=base) as test:
        test = Path(test)
        copy_grids(app, test / 'Inputs')
        probe = subprocess.check_output([python,'-I','-X','utf8',app/'probe.py',test],
                                        cwd=app, text=True, encoding='utf-8', timeout=1000)
        proof = json.loads(probe)
        if proof.get('status') != 'PASS':
            raise RuntimeError('Self-test failed. Desktop connections were not changed.')
        report = Path(proof.pop('report'))
        receipt = work / 'Checks' / (datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:4])
        shutil.copytree(report.parent, receipt)
        proof['report'] = str(receipt / report.name)
    copy_grids(app, work/'Inputs')
    (work/'Runs').mkdir(exist_ok=True)
    print('ANDES test passed. Frequency nadir',proof['nadir_hz'],'Hz.',flush=True)
    clients = install_clients(home, app, python, work, claude_location(home, sys.platform, os.environ),
                              shutil.which('codex'))
    proof['desktop_registration'] = clients
    proof['capexp_desktop'] = VERSION
    proof['archive_sha256'] = hashlib.sha256(archive.read_bytes()).hexdigest()
    atomic(receipt / 'installation.json', encode(proof))
    guide = ('CapExp Desktop ' + VERSION + '\n\nANDES test passed on this computer.\n'
             + 'Report  ' + proof['report'] + '\n\n'
             + '\n\n'.join(k+'  '+v for k,v in clients.items())
             + '\n\nStart a fresh chat and ask\n\nUse CapExp to validate QuickCheck.json, run ANDES and show the nadir and peak RoCoF.'
             + '\n\nUse the Inputs folder for your grid and its matching .andes.json file. Studies are saved in Runs.'
             + '\n\nA local solver does not make the host conversation offline. Only use data approved for your chat service.\n')
    guidefile = receipt / 'Start here.txt'
    atomic(guidefile, guide.encode())
    print('Study folder', work, flush=True)
    if os.environ.get('CAPEXP_TEST_RUN') == '1':
        return
    if sys.platform == 'darwin':
        subprocess.run(['/usr/bin/open', str(work), str(guidefile)], check=False)
    elif os.name == 'nt':
        os.startfile(str(work))
        os.startfile(str(guidefile))


if __name__ == '__main__':
    install(Path.home(), Path(sys.argv[0]).resolve(), str(Path(sys.argv[1]).resolve()))
