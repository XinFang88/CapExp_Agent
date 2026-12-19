"""Exercise installed package layout, configuration merges, and the MCP client."""
import asyncio
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

import install
from probe import call, finished, probe, ClientSession, StdioServerParameters, stdio_client

DIST = Path(__file__).resolve().parents[1] / 'downloads'
PAYLOAD = DIST / ('CapExp-Desktop-' + install.VERSION + '.zip')


class DesktopTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='CapExp test ')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.app = self.home / '.capexp/releases' / install.VERSION
        self.study = self.home / 'CapExp'
        self.claude = self.home / 'Library/Application Support/Claude'
        self.claude.mkdir(parents=True)
        self.cfg = self.claude / 'claude_desktop_config.json'
        self.catalog = self.home / '.agents/plugins/marketplace.json'
        self.catalog.parent.mkdir(parents=True)
        install.unpack(PAYLOAD, self.app)
        install.copy_grids(self.app, self.study / 'Inputs')
        self.bridge = install.bridge(Path(sys.executable), self.app, self.study)

    def test_launchers(self):
        sha = hashlib.sha256(PAYLOAD.read_bytes()).hexdigest()
        for osname in ('macOS','Windows'):
            with ZipFile(DIST / f'CapExp-{osname}.zip') as z:
                entry, = z.infolist()
                launch = z.read(entry)
                self.assertIn(sha.encode(), launch)
                self.assertIn(PAYLOAD.name.encode(), launch)
                if osname == 'macOS':
                    self.assertTrue(entry.external_attr >> 16 & 0o111)
                    if shutil.which('bash'):
                        subprocess.run(['bash','-n'], input=launch, check=True)
                else:
                    self.assertLess(max(map(len,launch.splitlines())),8191)
                    self.assertIn(b'\r\n', launch)
                    self.assertNotIn(b'ExecutionPolicy', launch)

    def test_merge(self):
        self.cfg.write_text('{"preferences":{"other":true},"mcpServers":{"existing":{"command":"other"}}}')
        self.catalog.write_text('{"name":"custom","plugins":[{"name":"other"}]}')
        for _ in range(2):
            install.connect_claude(self.claude, self.bridge, self.home)
            install.connect_chatgpt(self.home, self.app, self.bridge)
        cfg = json.loads(self.cfg.read_text())
        self.assertTrue(cfg['preferences']['other'])
        self.assertIn('existing', cfg['mcpServers'])
        catalog = json.loads(self.catalog.read_text())
        self.assertEqual(catalog['name'], 'custom')
        self.assertEqual(len(catalog['plugins']), 2)
        self.assertEqual(len(list(self.claude.glob('*.before-capexp-*'))), 1)
        self.assertEqual(len(list(self.catalog.parent.glob('*.before-capexp-*'))), 1)
        for os_path in (self.home / 'Roaming/Claude',
                        self.home / 'Local/Packages/Claude_pzs8sxrjxfjjc/LocalCache/Roaming/Claude'):
            os_path.mkdir(parents=True)
            self.assertEqual(install.claude_location(self.home,'win32',
                {'LOCALAPPDATA':str(self.home/'Local'), 'APPDATA':str(self.home/'Roaming')}),os_path)

    def test_existing_data(self):
        for raw in ['{bad', '{"a":1,"a":0}', '{"mcpServers":{"capexp-desktop":{"command":"other"}}}']:
            self.cfg.write_text(raw)
            with self.assertRaises(ValueError):
                install.connect_claude(self.claude,self.bridge,self.home)
            self.assertEqual(self.cfg.read_text(),raw)
        path = self.study/'Inputs/QuickCheck.json'
        path.write_text('local edits')
        book = path.parent / 'CapExp_IEEE39_Template.xlsx'
        original = book.read_bytes()
        book.write_bytes(b'edited workbook')
        install.copy_grids(self.app, self.study/'Inputs')
        self.assertEqual(path.read_text(),'local edits')
        self.assertEqual(book.read_bytes(), b'edited workbook')
        updated = path.parent / f'CapExp_IEEE39_{install.VERSION}.xlsx'
        self.assertEqual(updated.read_bytes(), original)
        updated.write_bytes(b'more edits')
        install.copy_grids(self.app, self.study/'Inputs')
        self.assertEqual(updated.read_bytes(), b'more edits')
        solar = path.parent / 'IEEE39_SolarE50_Open.xlsx'
        original = solar.read_bytes()
        solar.write_bytes(b'custom limits')
        install.copy_grids(self.app, self.study/'Inputs')
        self.assertEqual(solar.read_bytes(), b'custom limits')
        self.assertEqual((path.parent/f'IEEE39_SolarE50_Open_{install.VERSION}.xlsx').read_bytes(), original)

    def test_update(self):
        old = self.app.parent / '0.2.0'
        install.unpack(DIST / 'CapExp-Desktop-0.2.0.zip', old)
        py = old / '.venv' / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
        prev = install.bridge(py, old, self.study)
        install.connect_claude(self.claude, prev, self.home)
        install.connect_chatgpt(self.home, old, prev)
        install.connect_claude(self.claude, self.bridge, self.home)
        install.connect_chatgpt(self.home, self.app, self.bridge)
        self.assertEqual(json.loads(self.cfg.read_text())['mcpServers'][install.PLUGIN], self.bridge)
        plugin, = json.loads(self.catalog.read_text())['plugins']
        self.assertEqual(plugin['source']['path'], './.capexp/releases/'+install.VERSION+'/plugin')

    def test_communication(self):
        install.connect_claude(self.claude,self.bridge,self.home)
        install.connect_chatgpt(self.home,self.app,self.bridge)
        a = json.loads(self.cfg.read_text())['mcpServers'][install.PLUGIN]
        b = json.loads((self.app/'plugin/mcp.json').read_text())['mcpServers']['capexp']
        self.assertEqual(dict(type='stdio',**a),b)
        asyncio.run(self.client(a))
        b.pop('type')
        asyncio.run(self.client(b, check_goals=True))

    async def client(self, config, check_goals=False):
        async with stdio_client(StdioServerParameters(**config)) as (r,w), ClientSession(r,w) as s:
            await s.initialize()
            for filename in ('../bad.json','CON.xlsx','a:abc.json','folder\\test.json'):
                result = await s.call_tool('capexp_validate', {'system':filename})
                self.assertTrue(result.isError)
            if check_goals:
                book = 'CapExp_IEEE39_Template.xlsx'
                grids = await call(s, 'capexp_systems')
                self.assertIn({'file':book, 'andes_file_present':False}, grids['systems'])
                check = await call(s, 'capexp_validate', system=book)
                self.assertEqual(check['rows']['Buses'],39)
                self.assertEqual(check['rows']['Profiles'],8760)
                self.assertEqual(check['scenarios'],['PV50','PV40','PV30'])
                solar = 'IEEE39_SolarE50_Open.xlsx'
                self.assertIn({'file':solar, 'andes_file_present':False}, grids['systems'])
                goal = await call(s, 'capexp_validate', system=solar, primary_response=True, andes='off')
                self.assertEqual(goal['scenarios'],['SolarE50'])
                self.assertEqual(goal['uncapped_solar_buses'],['30','32','34','37'])
                self.assertEqual(goal['targets'][0]['solar'],.5)
                self.assertEqual(goal['targets'][0]['basis'],'energy')
                self.assertTrue(goal['primary_response'])
                study = await call(s, 'capexp_run',system='CapExp_System_Template.xlsx',
                    andes='off',scenarios=[dict(name='Request',renewable=.68,wind=.15,solar=.20,
                    storage_min_mw=15,load_factor=1,basis='energy',relation='at_least')])
                data = await finished(s,study['job_id'])
                self.assertEqual(data['status'],'complete')
                row = data['comparison'][0]
                self.assertGreaterEqual(float(row['renewable_energy_pct']), 67.9999)
                self.assertGreaterEqual(float(row['storage_mw']), 14.9999)
                self.assertNotIn('andes',row)
                self.assertTrue(Path(data['topology_report']).is_file())
                self.assertTrue(Path(data['topology_pdf']).is_file())
                for name in ('topology.png','topology.svg','topology.pdf','topology_installed.png'):
                    self.assertTrue(Path(row['topology'][name]).is_file())
                loads = await call(s, 'capexp_table', job_id=study['job_id'], scenario='Request', table='loads')
                self.assertTrue(loads['rows'])
                args = dict(system='CapExp_System_Template.xlsx', primary_response=True)
                check = await call(s, 'capexp_validate', **args)
                self.assertTrue(check['primary_response'])
                task = await call(s, 'capexp_run', **args)
                self.assertFalse(task['simulation_requested'])
                secured = await finished(s,task['job_id'])
                self.assertEqual(secured['status'],'complete')
                self.assertEqual(secured['comparison'][0]['primary']['failed_outages'],0)
                reserve = await call(s,'capexp_table',job_id=task['job_id'],scenario='Reference',table='reserve')
                self.assertTrue(reserve['rows'])
                for table in ('inverter_limits','controller_check','minimum_ibr_reserve'):
                    answer=await call(s,'capexp_table',job_id=task['job_id'],scenario='Reference',table=table)
                    self.assertTrue(answer['rows'])
                grid = self.study/'Inputs/Example.json'
                shutil.copyfile(self.study/'Inputs/QuickCheck.json',grid)
                await call(s,'capexp_parameters',system=grid.name)
                self.assertTrue(grid.with_suffix('.andes.json').exists())
                self.assertTrue((await s.call_tool('capexp_parameters', {'system':grid.name})).isError)
            else:
                data=await call(s,'capexp_validate',system='QuickCheck.json',andes='required')
                self.assertEqual(data['system']['nominal_hz'],50)

    def test_real_trip(self):
        proc = subprocess.run([sys.executable,'-I','-X','utf8',self.app / 'probe.py',self.study],
                              capture_output=True,text=True,encoding='utf-8',timeout=1000)
        self.assertEqual(proc.returncode,0,proc.stderr[-2000:])
        self.assertEqual(json.loads(proc.stdout)['status'],'PASS')


if __name__ == '__main__':
    unittest.main(verbosity=2)
