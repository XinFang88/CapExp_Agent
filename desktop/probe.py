"""Exercise the identical stdio protocol and solver installed for both apps."""
import asyncio
import csv
import json
from pathlib import Path
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def call(session, name, **kwargs):
    response = await session.call_tool(name, kwargs)
    if response.isError:
        raise RuntimeError(response.content[0].text)
    return response.structuredContent or json.loads(response.content[0].text)


async def finished(session, job, timeout=900):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        data = await call(session, 'capexp_results', job_id=job)
        if data['status'] not in ('starting','running'):
            return data
        await asyncio.sleep(1)
    raise TimeoutError(f'Simulation not finished in {timeout} seconds.')


async def probe(workspace):
    server = Path(__file__).with_name('server.py')
    params = StdioServerParameters(command=sys.executable,
                                    args=['-I', '-X', 'utf8', str(server), str(workspace)])
    async with stdio_client(params) as (rx, tx), ClientSession(rx, tx) as session:
        await session.initialize()
        tools = [x.name for x in (await session.list_tools()).tools]
        if not {'capexp_systems','capexp_validate','capexp_parameters','capexp_run',
                'capexp_results','capexp_table','capexp_benchmark'}.issubset(tools):
            raise RuntimeError('Some CapExp tools failed to load.')
        await call(session, 'capexp_systems')
        example = 'CapExp_System_Template.xlsx'
        data = await call(session, 'capexp_validate', system=example, andes='required')
        if data['scenarios'] != ['Reference','Clean68','Growth']:
            raise ValueError('Unexpected workbook.')
        grid = await call(session, 'capexp_validate', system='CapExp_IEEE39_Template.xlsx')
        if grid['rows']['Profiles'] != 8760 or grid['scenarios'] != ['PV50','PV40','PV30']:
            raise ValueError('Unexpected IEEE 39-bus workbook.')
        job = await call(session, 'capexp_run', system='QuickCheck.json', andes='required')
        data = await finished(session, job['job_id'])
        if data['status'] != 'complete':
            raise RuntimeError('Simulation incomplete. ' + str(data))
        row = data['comparison'][0]
        sim = row['andes']
        report = Path(data['report'])
        if (not all(sim[k] for k in ('completed','power_flow_converged','initialized','trip_verified'))
            or sim['status'] != 'PASS' or sim['version'] != '2.0.0'
            or not 49.95 < float(row['andes_min_hz']) < 50
            or not 0 < float(row['andes_peak_abs_rocof_hz_s']) < .5
            or abs(float(row['lost_mw']) - .5) > .0001
            or float(row['total_usd_year']) <= 0 or report.stat().st_size < 1000):
            raise ValueError('Unexpected QuickCheck result. ' + str(data))
        preview = await call(session, 'capexp_table', job_id=job['job_id'], scenario='Ref',
                             table='andes_metrics')
        if len(preview['rows']) != 2:
            raise ValueError('Missing bus results.')
        with (report.parent / 'Ref/andes_response.csv').open(encoding='utf-8') as f:
            response = list(csv.DictReader(f))
        if abs(float(response[0]['small_mw']) - .5) > 1e-5 or any(
                abs(float(x['small_mw'])) > 1e-5 for x in response if float(x['seconds']) > .501):
            raise ValueError('Generator output did not fall to zero.')
        return dict(status='PASS', tools=tools, version=sim['version'], nadir_hz=row['andes_min_hz'],
                    rocof_hz_s=row['andes_peak_abs_rocof_hz_s'], report=str(report))


if __name__ == '__main__':
    print(json.dumps(asyncio.run(probe(Path(sys.argv[1])))))
