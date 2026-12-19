"""Regression checks for user grids. Run beside verify.py with python3 verify_system.py."""
from pathlib import Path
import unittest
from copy import deepcopy
import numpy as np
from system_input import read_file, validate
from network_lp import optimize_system
from frequency import evaluate, Controls

assets=Path(__file__).resolve().parents[1]/'assets'


def single(hours=1):
    return dict(Study=[dict(system_id='ISLAND',base_mva=50,annual_hours=8760,nominal_hz=50)],
                Buses=[dict(bus_id=77,load_mw=10)],
                Generators=[dict(unit_id='a',bus_id='77',technology='gas',kind='sync',renewable='no',
                            existing_mw=3,min_new_mw=0,max_new_mw=10,annual_usd_mw=100,variable_usd_mwh=40)],
                Profiles=[dict(hour=i+1) for i in range(hours)],
                Scenarios=[dict(name='Ref',load_factor=1,basis='capacity',relation='at_least')])


def solve(obj,i=0):
    obj=validate(obj)
    return optimize_system(obj,obj['Scenarios'][i])


class Checks(unittest.TestCase):
    def setUp(self):
        self.obj=read_file(assets/'CapExp_System_Example.json')[0]

    def test_same_templates(self):
        wb=read_file(assets/'CapExp_System_Template.xlsx')[0]
        self.assertEqual(validate(self.obj),validate(wb))

    def test_year(self):
        summary,f,checks,solver,op=solve(single(8760))
        self.assertEqual(summary['new_generation_mw'],7.)
        self.assertAlmostEqual(summary['total_usd_year'],10*8760*40+700)
        self.assertEqual(summary['hour_weight'],1.)
        self.assertEqual(f['flows'].shape,(8760,0))
        self.assertEqual(f['loads'].columns.tolist(),['77'])
        self.assertLess(max(checks.values()),1e-5)

    def test_optional_solar_ceiling(self):
        grid=single(2)
        grid['Buses'][0]['load_mw']=3000
        grid['Generators'][0].update(existing_mw=3000,max_new_mw=0)
        grid['Generators'].append(dict(grid['Generators'][0],unit_id='pv',technology='solar',
            kind='ibr',renewable='yes',availability='sun',existing_mw=0,max_new_mw=None,variable_usd_mwh=0))
        grid['Profiles'][0]['sun']=0
        grid['Profiles'][1]['sun']=1
        grid['Scenarios'][0].update(basis='energy',relation='exact',solar=.5)
        with np.errstate(invalid='raise'):
            result,frames,*_=solve(grid)
        self.assertAlmostEqual(result['solar_mw'],3000)
        self.assertEqual(result['solar_sites_without_max'],1)
        self.assertEqual(frames['dispatch'].loc[1,'pv'],0)
        grid['Generators'][1]['max_new_mw']=2500
        grid['Scenarios'][0]['solar']=.4
        self.assertAlmostEqual(solve(grid)[0]['solar_mw'],2400)
        grid['Scenarios'][0].update(solar=0,relation='at_least')
        self.assertAlmostEqual(solve(grid)[0]['solar_mw'],2500)
        grid['Generators'][1]['max_new_mw']=0
        self.assertEqual(solve(grid)[0]['solar_mw'],0)
        grid['Generators'][0]['max_new_mw']=None
        with self.assertRaisesRegex(ValueError,'max_new_mw'):
            validate(grid)

    def test_line(self):
        obj=single(2)
        obj['Buses'].append(dict(bus_id=200,load_mw=0))
        obj['Generators'][0]['bus_id']=200
        obj['Lines']=[dict(line_id='LX',from_bus=77,to_bus=200,x_pu=.22,existing_mw=6,
                           max_new_mw=10,annual_usd_mw=2500)]
        summary,f,*_=solve(obj)
        self.assertAlmostEqual(summary['line_additions_mw'],4)
        self.assertAlmostEqual(summary['line_investment_usd_year'],10000)
        np.testing.assert_allclose(f['flows']['LX'],-10)
        obj['Lines'][0]['max_new_mw']=3
        with self.assertRaisesRegex(RuntimeError,'infeasible'): solve(obj)

    def test_distinct_sites(self):
        obj=self.obj
        obj['Buses'].extend([dict(bus_id='upstream',load_mw=0),dict(bus_id='East',load_mw=6)])
        for u,v in [('Metro','upstream'),('upstream','East')]:
            obj['Lines'].append(dict(line_id='via_'+v,from_bus=u,to_bus=v,
                x_pu=.05,existing_mw=4,max_new_mw=10,annual_usd_mw=1200))
        ss,f,checks,*_=solve(obj,1)
        self.assertEqual(f['loads'].shape,(24,5))
        self.assertAlmostEqual(ss['renewable_energy_pct'],68.)
        self.assertAlmostEqual(ss['hour_weight'],365)
        self.assertEqual(f['soc'].shape,(24,2))
        np.testing.assert_allclose(f['flows']['via_East'],6.)
        for b in obj['Storage']:
            key=b['unit_id']
            first=b['start_soc']*b['duration_h']*f['assets'].at[key,'capacity_mw']
            self.assertAlmostEqual(f['soc'][key].iloc[-1],first)
            np.testing.assert_allclose(np.diff(np.r_[first,f['soc'][key]]),
                f['charge'][key]*b['charge_eff']-f['discharge'][key]/b['discharge_eff'],atol=1e-6)
        self.assertLess(max(checks.values()),1e-4)

    def test_target(self):
        obj=single()
        obj['Profiles'][0]['sun']=1.
        obj['Generators'].append(dict(obj['Generators'][0],unit_id='sun',technology='solar',
                      availability='sun',existing_mw=0,renewable='yes',kind='ibr',variable_usd_mwh=0))
        obj['Scenarios'][0].update(relation='exact',solar=.5)
        obj['Generators'][0]['max_new_mw']=2
        result=solve(obj)[0]
        self.assertAlmostEqual(result['solar_capacity_pct'],50.)
        self.assertAlmostEqual(result['solar_mw'],5.)
        obj['Scenarios'][0].update(solar=0)
        with self.assertRaisesRegex(RuntimeError,'infeasible'): solve(obj)

    def test_no_ibr(self):
        obj=single()
        obj['Generators'][0]['max_new_mw']=1
        obj['Generators'].append(dict(obj['Generators'][0],unit_id='b',existing_mw=8,variable_usd_mwh=60))
        op=solve(obj)[-1]
        detail,trace,frame=evaluate(op,Controls(nominal_hz=50))
        self.assertEqual(detail['trip'],'b')
        self.assertIsNone(detail['applied_machine_m_s'])
        self.assertEqual(trace.iloc[0]['limited_hz'],50)
        self.assertFalse(all(detail['limited_checks'].values()))

    def test_validation(self):
        for t,row,field,value,error in [
            ('Generators',2,'bus_id','Imaginary','Generators row 10 bus_id'),
            ('Profiles',4,'hour',9,'Profiles row 12'),
            ('Profiles',8,'PV_metro',1.1,'Profiles row 16 PV_metro'),
            ('Buses',2,'bus_id','North','duplicate bus_id'),
            ('Buses',1,'load_profile','bogus','missing Profiles'),
            ('Storage',1,'charge_eff',0,'charge_eff'),
            ('Scenarios',1,'renewable',68,'fractions'),
            ('Scenarios',1,'name','reference','distinct scenario'),
            ('Scenarios',0,'name','system.json','distinct scenario'),
            ('Lines',0,'x_pu',0,'x_pu'),
            ('Frequency',0,'hour',25,'hour')]:
            with self.subTest(field=field):
                d=deepcopy(self.obj)
                d[t][row][field]=value
                with self.assertRaisesRegex(ValueError,error): validate(d)
        self.obj['Lines']=[]
        with self.assertRaisesRegex(ValueError,'disconnected'): validate(self.obj)

    def test_mixed_integer_exclusivity(self):
        obj=single(2)
        for row in obj['Profiles']: row['sun']=1
        obj['Generators']=[dict(obj['Generators'][0],unit_id=tech,technology=tech,renewable='yes',
                                kind='ibr',availability='sun',existing_mw=20) for tech in ('solar','wind')]
        obj['Storage']=[dict(self.obj['Storage'][0],bus_id=77,existing_mw=1,max_new_mw=100,
                             charge_eff=.5,discharge_eff=.5,soc_floor=0,annual_usd_mw=100)]
        obj['Scenarios'][0].update(basis='energy',solar=.6,wind=.6)
        obj=validate(obj)
        summary,frames,checks,solver,_=optimize_system(obj,obj['Scenarios'][0],gap=0)
        self.assertIn('MILP',solver['engine'])
        self.assertAlmostEqual(summary['storage_mw'],16/3)
        self.assertAlmostEqual(summary['investment_usd_year'],100*(16/3-1))
        self.assertAlmostEqual(solver['lower_bound_usd_year'],summary['total_usd_year'])
        self.assertLess(checks['simultaneous_mw'],1e-7)

        obj['Storage'][0]['max_new_mw']=None
        free,_,checks,solver,_=optimize_system(validate(obj),obj['Scenarios'][0],gap=0)
        self.assertAlmostEqual(free['storage_mw'],summary['storage_mw'])
        self.assertLess(checks['simultaneous_mw'],1e-7)
        self.assertIn('branches',solver['engine'])

    def test_no_dissipation_loophole(self):
        obj=single()
        obj['Profiles'][0].update(sun=1)
        obj['Generators']=[dict(obj['Generators'][0],unit_id=tech,technology=tech,renewable='yes',
                                kind='ibr',availability='sun',existing_mw=20) for tech in ('solar','wind')]
        obj['Storage']=[dict(self.obj['Storage'][0],bus_id=77,existing_mw=100,charge_eff=.8,discharge_eff=.8)]
        obj['Scenarios'][0].update(basis='energy',solar=.6,wind=.6)
        with self.assertRaisesRegex(RuntimeError,'MILP.*infeasible'): solve(obj)


if __name__=='__main__': unittest.main()
