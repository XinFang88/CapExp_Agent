"""Check topology outputs against solved capacities, including failure isolation and CLI parity."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

import numpy as np

from custom import execute
from network_lp import optimize_system
from system_input import read_file, validate
from topology import layout, payload, regenerate, write_topology_scenario

ASSETS = Path(__file__).resolve().parents[1]/'assets'


class TopologyChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        cls.data = read_file(ASSETS/'CapExp_System_Example.json')[0]
        cls.data['Frequency'] = []
        cls.source = cls.root/'input.json'
        cls.source.write_text(json.dumps(cls.data))
        cls.out = cls.root/'comparison'
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            status = execute(cls.source, cls.out, andes_path='off')
        if status:
            raise AssertionError((cls.out/'errors.json').read_text())

    def test_capacity_and_files(self):
        positions = None
        for scenario in self.data['Scenarios']:
            folder = self.out/scenario['name']
            result = json.loads((folder/'result.json').read_text())
            item = json.loads((folder/'topology.json').read_text())
            self.assertEqual(result['topology']['status'], 'complete')
            self.assertEqual(len(result['topology']['files']), 7)
            for name in result['topology']['files']:
                self.assertGreater((folder/name).stat().st_size, 20)
            ElementTree.parse(folder/'topology.svg')
            self.assertTrue((folder/'topology.png').read_bytes().startswith(b'\x89PNG'))
            self.assertTrue((folder/'topology.pdf').read_bytes().startswith(b'%PDF'))
            for prefix, field in [('generation', 'generation_mw'), ('storage', 'storage_mw')]:
                self.assertAlmostEqual(sum(b[prefix]['capacity_mw'] for b in item['buses']), result['summary'][field])
                self.assertAlmostEqual(sum(b[prefix]['new_mw'] for b in item['buses']), result['summary']['new_'+field])
            for unit in item['units']:
                self.assertAlmostEqual(unit['existing_mw']+unit['new_mw'],unit['capacity_mw'])
            current = [r['position'] for r in item['buses']]
            if positions is not None:
                self.assertEqual(current, positions)
            positions = current
        viewer = (self.out/'CapExp_Topology.html').read_text()
        self.assertIn('data:image/svg+xml;base64,', viewer)
        self.assertNotIn('https://', viewer)
        self.assertGreater((self.out/'CapExp_Topologies.pdf').stat().st_size, 1000)
        ref = json.loads((self.out/'Reference/topology.json').read_text())
        growth = json.loads((self.out/'Growth/topology.json').read_text())
        for a, b in zip(ref['buses'], growth['buses']):
            self.assertAlmostEqual(a['peak_load_mw']*1.1,b['peak_load_mw'])

    def test_regenerate_preserves_economics(self):
        path = self.out/'Growth/assets.csv'
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        regenerate(self.out)
        self.assertEqual(before,hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(json.loads((self.out/'Growth/result.json').read_text())['topology']['status'],'complete')

    def test_arbitrary_ids_single_bus_and_zero_storage(self):
        data = dict(Study=[dict(system_id='Island',base_mva=10,nominal_hz=50,annual_hours=8760)],
                    Buses=[dict(bus_id='001',load_mw=10)],
                    Generators=[dict(unit_id='001',bus_id='001',technology='gas',kind='sync',renewable='no',
                                     existing_mw=3,min_new_mw=0,max_new_mw=10,annual_usd_mw=100,variable_usd_mwh=40)],
                    Profiles=[dict(hour=1)],Scenarios=[dict(name='Ref',load_factor=1,basis='capacity',relation='at_least')])
        data = validate(data)
        summary, frames, _, solver, _ = optimize_system(data,data['Scenarios'][0])
        target = self.root/'island/Ref'
        target.mkdir(parents=True,exist_ok=True)
        (target.parent/'system.json').write_text(json.dumps(data))
        output = dict(summary=summary,solver=solver)
        output['topology'] = write_topology_scenario(data,data['Scenarios'][0],frames,output,target)
        (target/'result.json').write_text(json.dumps(output))
        for key in ('assets','lines','loads'):
            frames[key].to_csv(target/(key+'.csv'))
        regenerate(target.parent)
        item = json.loads((target/'topology.json').read_text())
        self.assertEqual(item['buses'][0]['bus_id'],'001')
        self.assertEqual(item['units'][0]['unit_id'],'001')
        self.assertEqual(item['buses'][0]['storage']['capacity_mw'],0)
        self.assertAlmostEqual(item['buses'][0]['generation']['new_mw'],7)

    def test_parallel_lines_and_more_buses(self):
        data = deepcopy(self.data)
        for bid in ('East','Upstream'):
            data['Buses'].append(dict(bus_id=bid,load_mw=0))
            data['Lines'].append(dict(line_id='To_'+bid,from_bus='Metro',to_bus=bid,x_pu=.1,existing_mw=20,
                                      max_new_mw=0,annual_usd_mw=0))
        data['Lines'].append(dict(data['Lines'][0],line_id='parallel'))
        data=validate(data)
        _, frames, _, solver, _=optimize_system(data,data['Scenarios'][0])
        p=payload(data,data['Scenarios'][0],frames,dict(solver=solver),layout(data))
        self.assertEqual(len(p['buses']),5)
        self.assertEqual(len(p['lines']),6)
        np.testing.assert_allclose(list(layout(data).values()),list(layout(deepcopy(data)).values()))

    def test_plot_failure_preserves_economics(self):
        out = self.root/'badplot'
        with patch('custom.write_topology_scenario',side_effect=RuntimeError('plotting unavailable')):
            with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
                status=execute(self.source,out,andes_path='off')
        self.assertEqual(status,1)
        result=json.loads((out/'Reference/result.json').read_text())
        self.assertEqual(result['solver']['status'],'optimal')
        self.assertIn('topology_error',result)
        self.assertTrue((out/'Reference/assets.csv').is_file())
        self.assertIn('Figures unavailable',(out/'CapExp_Topology.html').read_text())

    def test_infeasible_scenario_keeps_other_figures(self):
        data=deepcopy(self.data)
        data['Scenarios']=data['Scenarios'][:1]+[dict(data['Scenarios'][0],name='Impossible',load_factor=1000)]
        source=self.root/'partial.json'
        source.write_text(json.dumps(data))
        out=self.root/'partial'
        with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
            status=execute(source,out,andes_path='off')
        self.assertEqual(status,1)
        self.assertTrue((out/'Reference/topology.png').is_file())
        self.assertFalse((out/'Impossible/topology.png').exists())
        self.assertTrue('short by at least' in (out/'CapExp_Topology.html').read_text())

    def test_reserved_report_names(self):
        for name in ('CapExp_Topology.html','CAPEXP_TOPOLOGIES.PDF'):
            data=deepcopy(self.data)
            data['Scenarios'][0]['name']=name
            with self.assertRaisesRegex(ValueError,'distinct scenario'):
                validate(data)

    def test_single_file_cli(self):
        root=Path(__file__).resolve().parents[3]
        cli=root/'CapExp.py'
        if not cli.is_file():
            self.skipTest('Single-file distribution is tested in the source repository')
        data=deepcopy(self.data)
        data['Scenarios']=data['Scenarios'][:1]
        source=self.root/'standalone.json'
        source.write_text(json.dumps(data))
        out=self.root/'standalone'
        p=subprocess.run([sys.executable,str(cli),'grid',str(source),'--andes','off','--out',str(out)],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertTrue((out/'Reference/topology.png').is_file())
        p=subprocess.run([sys.executable,str(cli),'topology',str(out)],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr)


if __name__=='__main__':
    unittest.main()
