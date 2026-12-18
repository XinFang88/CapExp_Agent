"""End-to-end checks. Use Python 3.11+ with andes==2.0.0 for the TDS tests."""
import contextlib
import io
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import numpy as np
import pandas as pd
from custom import execute
from system_input import read_file, validate
from dynamics import dynamics_template, dynamics_config
from verify_system import single

assets=Path(__file__).resolve().parents[1]/'assets'


def small_grid():
    data=single(3)
    data['Study'][0].update(system_id='Two_Bus_50Hz',base_mva=25,nominal_hz=50)
    data['Buses'][0].update(load_mw=20,load_profile='demand')
    data['Buses'].append(dict(bus_id='South',load_mw=0))
    data['Profiles']=[dict(hour=i+1,demand=x) for i,x in enumerate([.8,1.,.92])]
    data['Lines']=[dict(line_id='branch',from_bus=77,to_bus='South',x_pu=.04,
                existing_mw=50,max_new_mw=0,annual_usd_mw=0)]
    g=data['Generators'][0]
    g.update(unit_id='small',existing_mw=.5,max_new_mw=0,variable_usd_mwh=5)
    data['Generators'].append(dict(g,unit_id='big',bus_id='South',existing_mw=100,variable_usd_mwh=12))
    # A synchronous resource derated to 0.5 MW keeps sufficient reactive rating.
    g.update(existing_mw=4,availability='derated')
    for row in data['Profiles']: row['derated']=.125
    sample=read_file(assets/'CapExp_System_Example.json')[0]
    data['Storage']=[dict(sample['Storage'][0],unit_id='store',bus_id='South',existing_mw=10,max_new_mw=0)]
    data['Frequency']=[dict(sample['Frequency'][0],trip='small',sg_m_s=15,governor_s=1.,
                            ibr_m_s=12.,ibr_inverse_droop=20.)]
    return validate(data)


class TestANDES(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp=Path(tmp.name)
        self.grid=small_grid()
        self.d=dynamics_template(self.grid)
        self.d['timing'].update(event_s=.5,end_s=7.,tail_s=2.,step_s=.01)
        self.d['synchronous']['big'].update(m_s=16.,inverse_droop=22.)
        self.d['lines']['branch']['r_pu']=.0005
        self.source=self.tmp/'net.json'
        self.settings=self.tmp/'net.andes.json'
        self.out=self.tmp/'result'

    def run_grid(self):
        self.source.write_text(json.dumps(self.grid))
        self.settings.write_text(json.dumps(self.d))
        with contextlib.redirect_stdout(io.StringIO()):
            return execute(self.source,self.out)

    def test_input_matches_workbook(self):
        data=validate(read_file(assets/'CapExp_System_Template.xlsx')[0])
        params,_=dynamics_config(data,assets/'CapExp_System_Template.andes.json')
        self.assertEqual(params,dynamics_template(data))

    def test_mismatch(self):
        for k,v in [('system_id','wrong'),('lines',{}),('synchronous',{'x':{}})]:
            with self.subTest(k=k):
                cfg=deepcopy(self.d)
                cfg[k]=v
                self.settings.write_text(json.dumps(cfg))
                with self.assertRaisesRegex(ValueError,'ANDES'): dynamics_config(self.grid,self.settings)
        self.d['timing']['step_s']=1.
        with self.assertRaisesRegex(ValueError,'pre-event'): self.run_grid()
        self.assertFalse(self.out.exists())

    def test_distinct_largest_outages(self):
        from network_lp import optimize_system
        from dynamics import event_controls
        from frequency import evaluate, Controls
        self.grid['Generators'][0]['existing_mw']=150.
        for row in self.grid['Profiles']: row['derated']=.5/150.
        oper=optimize_system(self.grid,self.grid['Scenarios'][0])[-1]
        for mode,k,loss,m in [('largest_capacity','small',.5,16.),('largest','big',19.5,8.)]:
            c=Controls(nominal_hz=50,trip=mode)
            c=event_controls(oper,c,self.d)
            self.assertEqual(c.sg_m_s,m)
            result,_,_=evaluate(oper,c)
            self.assertEqual(result['trip'],k)
            self.assertAlmostEqual(result['lost_mw'],loss)

    def test_no_simulator(self):
        with patch('dynamics.load_andes',side_effect=ImportError('missing dependency')):
            self.assertEqual(self.run_grid(),1)
        case=self.out/'Ref'
        self.assertTrue((case/'assets.csv').is_file())
        result=json.loads((case/'result.json').read_text())
        self.assertEqual(result['andes']['status'],'INCONCLUSIVE')
        self.assertFalse(result['andes']['completed'])
        self.assertFalse((case/'andes_frequency.csv').exists())

    def test_real_tds(self):
        self.assertEqual(self.run_grid(),0)
        case=self.out/'Ref'
        result=json.loads((case/'result.json').read_text())
        ans=result['andes']
        self.assertTrue(ans['completed'] and ans['trip_verified'])
        self.assertEqual((ans['hour'],ans['trip']),(2,'small'))
        self.assertAlmostEqual(ans['lost_mw'],.5,places=5)
        self.assertGreater(ans['slack_adjustment_mw'],0)
        self.assertAlmostEqual(result['screen']['controls']['sg_m_s'],16)
        self.assertEqual(ans['status'],'PASS')
        hz=pd.read_csv(case/'andes_frequency.csv')
        resp=pd.read_csv(case/'andes_response.csv')
        self.assertAlmostEqual(hz['bus_South_hz'][0],50.,places=6)
        self.assertTrue(np.allclose(resp['small_mw'][resp.seconds>.5],0.,atol=1e-5))
        self.assertLess(hz.bus_South_hz.min(),50)
        self.assertEqual(hz.seconds.iloc[-1],7)
        self.assertAlmostEqual(ans['worst_nadir']['nadir_hz'],min(hz.bus_South_hz.min(),hz.bus_77_hz.min()))
        self.assertEqual(len(pd.read_csv(case/'andes_metrics.csv')),2)
        self.assertEqual(json.loads((case/'andes_case.json').read_text())['Toggle'][0]['dev'],'small')

    def test_frequency_pass_with_infeasible_reactive_dispatch(self):
        self.grid['Generators'][0]['existing_mw']=.5
        for r in self.grid['Profiles']: r['derated']=1.
        self.assertEqual(self.run_grid(),0)
        ans=json.loads((self.out/'Ref'/'andes_result.json').read_text())
        self.assertEqual(ans['frequency_status'],'PASS')
        self.assertEqual(ans['status'],'FAIL')
        self.assertIn('small pre-trip MVA',ans['resource_violations'])

    def test_no_inverter(self):
        self.grid['Storage']=[]
        self.grid['Frequency'][0].update(ibr_m_s=None,ibr_inverse_droop=None)
        self.d['inverters']={}
        self.assertEqual(self.run_grid(),0)
        r=json.loads((self.out/'Ref'/'andes_result.json').read_text())
        self.assertEqual(r['status'],'PASS')

if __name__=='__main__': unittest.main()
