"""Rebuild the two one-click packages from an allowlist of source files."""
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
OUT = ROOT / 'downloads'
VERSION = '0.2.4'
PIN = json.loads((SRC/'uv.json').read_text())
FILES = ['server.py','worker.py','probe.py','desktop-skill.md']


def zip_bytes(members):
    out = io.BytesIO()
    with ZipFile(out, 'w') as z:
        for name, raw in sorted(members.items()):
            info = ZipInfo(name, date_time=(2026, 12, 18, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (0o100755 if name.endswith('.command') else 0o100644) << 16
            z.writestr(info, raw, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(out) as z:
        assert z.testzip() is None
    return out.getvalue()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def build():
    OUT.mkdir(exist_ok=True)
    files = {k: (SRC/k).read_bytes() for k in FILES}
    files['__main__.py'] = (SRC/'install.py').read_bytes()
    files['requirements.txt'] = (ROOT/'requirements.txt').read_bytes().rstrip() + b'\nmcp>=1.25,<2\n'
    for k in ['LICENSE','citation.bib','CITATION.cff']:
        files[k] = (ROOT/k).read_bytes()
    for k in ['QuickCheck.json','QuickCheck.andes.json']:
        files['engine/assets/'+k] = (SRC/k).read_bytes()
    for name in (ROOT/'tools/plugin-files.txt').read_text().splitlines():
        if name.startswith('skills/capexp/'):
            files['engine/'+name.removeprefix('skills/capexp/')] = (ROOT/name).read_bytes()
    payload = zip_bytes(files)
    name = 'CapExp-Desktop-' + VERSION + '.zip'
    (OUT/name).write_bytes(payload)
    sha = PIN['sha256']
    config = {'VERSION':VERSION, 'UV':PIN['release'], 'PAYLOAD_SHA':digest(payload),
              'PAYLOAD_URL':'https://raw.githubusercontent.com/XinFang88/CapExp_Agent/main/downloads/'+name,
              'ARM_SHA':sha['uv-aarch64-apple-darwin.tar.gz'],
              'INTEL_SHA':sha['uv-x86_64-apple-darwin.tar.gz'],
              'WIN_SHA':sha['uv-x86_64-pc-windows-msvc.zip']}
    def render(file):
        text = (SRC/file).read_text()
        for key, value in config.items():
            text = text.replace('@'+key+'@', value)
        assert '@' not in text
        return text

    mac = render('mac.command.in').encode()
    ps = ' '.join(x.strip() for x in render('windows.ps1.in').splitlines() if x.strip())
    assert '"' not in ps and '%' not in ps and len(ps) < 7500
    cmd = ('@echo off\nsetlocal DisableDelayedExpansion\n'
           'title CapExp Desktop Setup\n'
           'echo CapExp Desktop '+VERSION+' for 64-bit Windows\n'
           'echo Setting up private Python, ANDES, ChatGPT and Claude integrations.\n'
           'echo Keep this window open until the test finishes.\n'
           '"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoLogo -NoProfile -Command "'
           + ps + '"\nif errorlevel 1 (\n  echo Installation incomplete. Read the message above.\n'
           '  if not defined CAPEXP_TEST_RUN pause\n  exit /b 1\n)\nexit /b 0\n').replace('\n','\r\n').encode('ascii')
    for platform, filename, content in [('macOS','Install CapExp.command',mac),('Windows','Install CapExp.cmd',cmd)]:
        (OUT/f'CapExp-{platform}.zip').write_bytes(zip_bytes({filename:content}))
    sums = [f'{digest(p.read_bytes())}  {p.name}' for p in sorted(OUT.glob('*.zip'))]
    (OUT/'SHA256SUMS.txt').write_bytes(('\n'.join(sums)+'\n').encode())
    print('\n'.join(sums))


if __name__ == '__main__':
    build()
