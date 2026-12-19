"""Plot custom-grid investment results and write an offline scenario viewer.

Uses only effective system.json and audited solver tables; no benchmark constants.
Run `python topology.py STUDY_FOLDER` to redraw a saved custom study without solving.
"""
import argparse
import base64
import json
from pathlib import Path

import numpy as np
import pandas as pd


def layout(data):
    """Deterministic schematic positions, independent of scenario capacities."""
    ids = [b['bus_id'] for b in data['Buses']]
    n = len(ids)
    angle = np.linspace(np.pi / 2, np.pi / 2 + 2 * np.pi, n, endpoint=False)
    xy = np.column_stack((np.cos(angle), np.sin(angle))) if n > 1 else np.zeros((1, 2))
    if 2 < n <= 200:
        index = {b: i for i, b in enumerate(ids)}
        adjacency = np.zeros((n, n))
        for line in data['Lines']:
            u, v = index[line['from_bus']], index[line['to_bus']]
            adjacency[u, v] = adjacency[v, u] = 1
        k = np.sqrt(4 / n)
        for step in range(160):
            delta = xy[:, None, :] - xy[None, :, :]
            distance = np.maximum(np.linalg.norm(delta, axis=2), .01)
            force = (delta * (k*k / distance**2 - adjacency * distance/k)[:, :, None]).sum(axis=1)
            length = np.maximum(np.linalg.norm(force, axis=1), .01)
            xy += force / length[:, None] * np.minimum(length, .12 * (1-step/160))[:, None]
            xy -= xy.mean(axis=0)
    xy /= max(1e-9, np.abs(xy).max())
    # The force layout can collapse short branches in a tight triangle.
    # Separate nearby markers before selecting any scenario-specific labels.
    if 10 < n <= 200:
        spacing = min(.17, 1.25/np.sqrt(n))
        for _ in range(24):
            delta = xy[:, None, :] - xy[None, :, :]
            distance = np.maximum(np.linalg.norm(delta, axis=2), 1e-9)
            separation = np.maximum(0., spacing/distance - 1)
            xy += .48 * (delta*separation[:, :, None]).sum(axis=1)
    return {b: xy[i].tolist() for i, b in enumerate(ids)}


def payload(data, scenario, frames, output, positions):
    assets, lines, loads = frames['assets'], frames['lines'], frames['loads']
    stores = {r['unit_id'] for r in data['Storage']}
    units = []
    for uid, r in assets.iterrows():
        units.append(dict(unit_id=str(uid), bus=str(r['bus']), technology=str(r['carrier']),
                          storage=uid in stores, **{k: float(r[k]) for k in
                          ('existing_mw', 'new_mw', 'capacity_mw', 'energy_mwh')}))
    buses = []
    for bus in data['Buses']:
        bid = bus['bus_id']
        row = dict(bus_id=bid, position=positions[bid], peak_load_mw=float(loads[bid].max()))
        for kind, storage in [('generation', False), ('storage', True)]:
            group = [r for r in units if r['bus'] == bid and r['storage'] == storage]
            row[kind] = {k: sum(r[k] for r in group) for k in
                         ('existing_mw', 'new_mw', 'capacity_mw', 'energy_mwh')}
        buses.append(row)
    branches = [dict(line_id=str(lid), from_bus=str(r['from_bus']), to_bus=str(r['to_bus']),
                     **{k: float(r[k]) for k in ('existing_mw', 'new_mw', 'capacity_mw')})
                for lid, r in lines.iterrows()]
    return dict(system_id=data['Study'][0]['system_id'], scenario=scenario,
                solver_status=output['solver']['status'], units=units, buses=buses, lines=branches,
                hours=len(data['Profiles']), hour_weight=data['Study'][0]['annual_hours']/len(data['Profiles']),
                summary=output.get('summary', {}),
                scope='Capacity planning schematic. Positions are not geographic; lines are not power-flow arrows.',
                power_unit='MW', energy_unit='MWh', generation_excludes_storage=True)


def compact_buses(ax, buses, xy, key, lines):
    """Keep the network legible by labelling only nonzero investments or ratings."""
    from matplotlib.transforms import Bbox
    for dim, setter in enumerate((ax.set_xlim, ax.set_ylim)):
        vals = [p[dim] for p in xy.values()]
        pad = max(.18, (max(vals)-min(vals)) * (.16 if dim == 0 else .10))
        setter(min(vals)-pad, max(vals)+pad)

    # Reserve space for bus IDs and choose a nearby callout away from branches.
    scale = ax.figure.dpi / 72
    centers = {bid: ax.transData.transform(p)/scale for bid, p in xy.items()}
    occupied = []
    for row in buses:
        bid = row['bus_id']
        x, y = centers[bid]
        w = max(11, 3.5*len(bid)+4)
        occupied.append(Bbox.from_extents(x-w, y-11, x+w, y+11))
        active = any(row[t][key] > 1e-6 for t in ('generation', 'storage'))
        ax.text(*xy[bid], bid, ha='center', va='center', weight='bold', color='white',
                fontsize=9, zorder=5, bbox=dict(boxstyle='round,pad=.36',
                facecolor='#007067' if active else '#18384e', edgecolor='white', linewidth=1))
    paths = np.vstack([np.linspace(centers[l['from_bus']], centers[l['to_bus']], 30)
                       for l in lines])
    bounds = ax.bbox.extents / scale
    for row in buses:
        bid = row['bus_id']
        parts = [f"{label} {row[t][key]:,.1f} MW" for label, t in
                 [('Gen', 'generation'), ('BESS', 'storage')] if row[t][key] > 1e-6]
        if not parts:
            continue
        x, y = centers[bid]
        w, h = 2.35*max(map(len, parts))+4, 5*len(parts)+3
        best = None
        for dy in (0, h+14, -h-14, h+34, -h-34):
            for dx in (0, w+14, -w-14):
                box = Bbox.from_extents(x+dx-w, y+dy-h, x+dx+w, y+dy+h)
                overflow = not (bounds[0] <= box.x0 and box.x1 <= bounds[2] and
                                bounds[1] <= box.y0 and box.y1 <= bounds[3])
                crossed = np.sum(np.all(abs(paths-[x+dx, y+dy]) < [w, h], axis=1))
                score = 10000*overflow + 1000*box.count_overlaps(occupied) + 15*crossed + np.hypot(dx, dy)
                if best is None or score < best[0]:
                    best = score, dx, dy, box
        score, dx, dy, box = best
        if score >= 1000:
            continue  # Full precision by bus remains in the adjacent table.
        occupied.append(box)
        ax.annotate('\n'.join(parts), xy[bid], xytext=(dx, dy), textcoords='offset points',
                    ha='center', va='center', fontsize=8, color='#005e55', zorder=4,
                    bbox=dict(boxstyle='round,pad=.26', facecolor='white', edgecolor='#bfdad6'),
                    arrowprops=dict(arrowstyle='-', color='#007067', shrinkB=8))


def figure(item, mode='added'):
    # Import lazily so validation remains usable without a plotting environment.
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.patches import FancyArrowPatch
    from matplotlib import patheffects

    key = 'new_mw' if mode == 'added' else 'capacity_mw'
    label = 'New capacity' if mode == 'added' else 'Total installed capacity'
    buses, lines = item['buses'], item['lines']
    height = max(7.2, .25 * len(buses) + 2.8)
    fig = Figure(figsize=(15, height), facecolor='#f5f8fa')
    FigureCanvasAgg(fig)
    ax = fig.add_axes([.025, .14, .59, .69])
    tab = fig.add_axes([.655, .17, .33, .64])
    ax.set_axis_off()
    tab.set_axis_off()
    xy = {r['bus_id']: np.array(r['position']) for r in buses}
    grouped = {}
    for line in lines:
        grouped.setdefault(tuple(sorted((line['from_bus'], line['to_bus']))), []).append(line)
    for (u, v), group in grouped.items():
        a, b = xy[u], xy[v]
        for i, line in enumerate(group):
            rad = (i - (len(group)-1)/2) * .24
            upgraded = line['new_mw'] > 1e-6
            color = '#007c72' if upgraded else '#9aa9b4'
            ax.add_patch(FancyArrowPatch(a, b, arrowstyle='-', connectionstyle=f'arc3,rad={rad}',
                         linewidth=2.5 if upgraded else 1.5, color=color, zorder=1))
            if len(lines) <= 18:
                delta = b-a
                mid = (a+b)/2 + rad*.5*np.array([delta[1], -delta[0]])
                if len(group) == 1:
                    normal = np.array([delta[1], -delta[0]]) / max(1e-9, np.linalg.norm(delta))
                    mid += normal * (.14 if mid @ normal >= 0 else -.14)
                text = f"{line['line_id']}  +{line['new_mw']:.1f} / {line['capacity_mw']:.1f} MW"
                ax.text(*mid, text, fontsize=8, ha='center', va='center', color='#476073', zorder=2,
                        bbox=dict(facecolor='#f5f8fa', edgecolor='none', pad=2))
    compact = len(buses) > 10
    if compact:
        compact_buses(ax, buses, xy, key, lines)
    for row in ([] if compact else buses):
        bid = row['bus_id']
        x, y = xy[bid]
        ax.plot([x-.055, x+.055], [y, y], color='#18384e', linewidth=6, solid_capstyle='round', zorder=4)
        title = ax.annotate(bid, (x, y), xytext=(0, 12), textcoords='offset points',
                            ha='center', fontsize=10, weight='bold', color='#18384e', zorder=5)
        text = f"Gen {'+' if mode == 'added' else ''}{row['generation'][key]:.1f} MW"
        for unit in item['units']:
            if unit['bus'] == bid:
                if mode == 'added' and abs(unit[key]) < 1e-6:
                    continue
                tech = 'BESS' if unit['storage'] else unit['technology']
                text += f"\n{unit['unit_id']} · {tech} {'+' if mode == 'added' else ''}{unit[key]:.1f} MW"
        artist = ax.annotate(text, (x, y), xytext=(0, -14), textcoords='offset points',
                             ha='center', va='top', fontsize=8, color='#007067', zorder=5,
                             bbox=dict(facecolor='#f5f8fa', edgecolor='none', pad=1))
        for t in (title, artist):
            t.set_path_effects([patheffects.withStroke(linewidth=3, foreground='#f5f8fa')])
    if not compact:
        ax.set_xlim(-1.45, 1.45)
        ax.set_ylim(-1.4, 1.4)
        ax.set_aspect('equal')
    rows = [[r['bus_id'], f"{r['generation'][key]:.2f}", f"{r['storage'][key]:.2f}",
             f"{r['peak_load_mw']:.2f}"] for r in buses]
    prefix = 'Added' if mode == 'added' else 'Installed'
    table = tab.table(cellText=rows, colLabels=['Bus', prefix+'\nGen MW', prefix+'\nBESS MW', 'Peak load MW'],
                      cellLoc='right', colLoc='right', loc='upper center', colWidths=[.31, .21, .22, .26],
                      bbox=[0, 0, 1, 1] if compact else None)
    table.auto_set_font_size(False)
    table.set_fontsize(8)
    table.scale(1, 1.6)
    for (i, j), cell in table.get_celld().items():
        if compact and i == 0:
            cell.set_height(1.6*cell.get_height())
        cell.set_edgecolor('#d9e3e8')
        cell.set_facecolor('#e5eff2' if i == 0 else 'white')
        if j == 0:
            cell.get_text().set_ha('left')
    gen = sum(r['generation'][key] for r in buses)
    storage = sum(r['storage'][key] for r in buses)
    fig.text(.035, .945, f"{item['system_id']}  /  {item['scenario']['name']}",
             fontsize=20, weight='bold', color='#18384e')
    fig.text(.035, .9, f"{label}  |  Generation {gen:.2f} MW  |  Battery power {storage:.2f} MW",
             fontsize=12, color='#007067')
    fig.text(.035, .855, f"Economic solver: {item['solver_status']}   ·   Demand factor {item['scenario']['load_factor']:g}"
             f"   ·   {item['hours']} hourly rows × {item['hour_weight']:g} weight",
             fontsize=10, color='#476073')
    legend = ('Teal buses show generation or storage capacity. Teal lines show added ratings.'
              if compact else 'Teal lines show transmission additions. Line labels give added / installed MW.')
    fig.text(.035, .085, legend+' Generation excludes batteries.', fontsize=10, color='#476073')
    fig.text(.035, .045, item['scope'], fontsize=9, color='#476073')
    return fig


def write_topology_scenario(data, scenario, frames, output, target, positions=None):
    target = Path(target)
    item = payload(data, scenario, frames, output, positions if positions is not None else layout(data))
    (target/'topology.json').write_text(json.dumps(item, indent=2, allow_nan=False), encoding='utf-8')
    files = ['topology.json']
    for mode, stem in [('added', 'topology'), ('installed', 'topology_installed')]:
        fig = figure(item, mode)
        try:
            for ext in ('svg', 'png', 'pdf'):
                name = stem+'.'+ext
                fig.savefig(target/name, dpi=150, facecolor=fig.get_facecolor())
                files.append(name)
        finally:
            fig.clear()
    return dict(status='complete', files=files, **{k: item[k] for k in
                ('power_unit', 'energy_unit', 'generation_excludes_storage', 'scope')})


def write_topology_report(root, data):
    from matplotlib.backends.backend_pdf import PdfPages
    root = Path(root)
    entries = []
    errors = json.loads((root/'errors.json').read_text()) if (root/'errors.json').exists() else {}
    for scenario in data['Scenarios']:
        folder = root/scenario['name']
        result = folder/'result.json'
        meta = json.loads(result.read_text()) if result.is_file() else {}
        entry = dict(name=scenario['name'], status='unavailable',
                     error=meta.get('topology_error') or errors.get(scenario['name']) or 'No solved capacity results.')
        if meta.get('topology', {}).get('status') == 'complete':
            entry.update(status='complete', data=json.loads((folder/'topology.json').read_text()), images={})
            for mode, stem in [('added', 'topology'), ('installed', 'topology_installed')]:
                entry['images'][mode] = base64.b64encode((folder/(stem+'.svg')).read_bytes()).decode('ascii')
        entries.append(entry)
    complete = [e for e in entries if e['status'] == 'complete']
    if complete:
        with PdfPages(root/'CapExp_Topologies.pdf') as pdf:
            for entry in complete:
                for mode in ('added', 'installed'):
                    fig = figure(entry['data'], mode)
                    try:
                        pdf.savefig(fig, facecolor=fig.get_facecolor())
                    finally:
                        fig.clear()
    encoded = json.dumps(dict(system_id=data['Study'][0]['system_id'], scenarios=entries), allow_nan=False)
    (root/'CapExp_Topology.html').write_text(TOPOLOGY_PAGE.replace('@@DATA@@', encoded.replace('<', r'\u003c')),
                                           encoding='utf-8')


def regenerate(root):
    """Regenerate figures without changing inputs, dispatch, economic or dynamic status."""
    root = Path(root)
    data = json.loads((root/'system.json').read_text(encoding='utf-8'))
    positions = layout(data)
    for s in data['Scenarios']:
        folder = root/s['name']
        if not (folder/'result.json').is_file():
            continue
        output = json.loads((folder/'result.json').read_text(encoding='utf-8'))
        frames = {k: pd.read_csv(folder/(k+'.csv'), index_col=0,
                                converters={0: str, 'bus': str, 'from_bus': str, 'to_bus': str})
                  for k in ('assets', 'lines', 'loads')}
        output['topology'] = write_topology_scenario(data, s, frames, output, folder, positions)
        output.pop('topology_error', None)
        (folder/'result.json').write_text(json.dumps(output, indent=2, allow_nan=False), encoding='utf-8')
    write_topology_report(root, data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('study', type=Path, help='Custom study output folder containing system.json')
    args = parser.parse_args()
    regenerate(args.study)
    print(args.study/'CapExp_Topology.html')


TOPOLOGY_PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CapExp | Network expansion</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f6f7;color:#18384e;font:15px/1.5 system-ui,sans-serif}
main{max-width:1350px;margin:auto;padding:28px}header{background:#123248;color:white;padding:25px;border-radius:12px}
h1{margin:0 0 8px;font-size:30px}h2{font-size:19px}p{margin:6px 0}section{margin-top:18px;padding:20px;background:white;border:1px solid #d9e3e8;border-radius:12px}
.controls{display:flex;gap:16px;flex-wrap:wrap;align-items:center}select,a{font:inherit}select{padding:8px;border-radius:6px;border:1px solid #a6bdc8}a{color:#007067;margin-right:14px}
img{display:block;width:100%;min-width:800px}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;white-space:nowrap;font-variant-numeric:tabular-nums}td,th{padding:9px;text-align:right;border-bottom:1px solid #d9e3e8}td:first-child,th:first-child{text-align:left}th{background:#edf4f6}
#message{padding:12px;background:#edf6f4;border-left:4px solid #007c72}small{color:#476073}[hidden]{display:none!important}@media print{select,.links{display:none}section{break-inside:avoid}main{padding:0}img{min-width:0}}
</style></head><body><main><header><h1>Where to add generation and storage</h1><p id="system"></p><p>Network topology and capacity at each bus, from saved planning results.</p></header>
<section><div class="controls"><label>Scenario <select id="scenario"></select></label><label>Show <select id="mode"><option value="added">New capacity · MW</option><option value="installed">Total installed capacity · MW</option></select></label>
<span class="links"><a href="CapExp_Topologies.pdf">All figures · PDF</a><a id="download" download>Current figure · SVG</a></span></div><p id="message" role="status"></p>
<div id="content"><div class="scroll"><img id="network" alt="Network with generation and battery capacity associated with buses"></div><p><small>Generation excludes batteries. MW denotes power and MWh denotes energy. Positions are schematic; line capacities do not represent power flow. Planning output does not establish dynamic security.</small></p></div></section>
<div id="tables"><section><h2>Resources at each bus</h2><div class="scroll" id="assets"></div></section><section><h2>Transmission corridors</h2><div class="scroll" id="lines"></div></section></div>
<noscript><p>Enable JavaScript to select scenarios, or open CapExp_Topologies.pdf.</p></noscript></main>
<script>
const study=@@DATA@@,el=id=>document.getElementById(id),fmt=x=>Number(x).toFixed(2);
el('system').textContent=study.system_id;
study.scenarios.forEach((s,i)=>el('scenario').add(new Option(s.name,i)));
function table(id,headers,rows){const t=document.createElement('table');for(const [i,row] of [headers,...rows].entries()){const tr=t.insertRow();for(const value of row){const td=document.createElement(i?'td':'th');td.textContent=value;tr.append(td)}}el(id).replaceChildren(t)}
function render(){const entry=study.scenarios[Number(el('scenario').value)],mode=el('mode').value,ok=entry.status==='complete';el('content').hidden=!ok;el('tables').hidden=!ok;el('download').hidden=!ok;
if(!ok){el('message').textContent=entry.name+' · Figures unavailable: '+entry.error;return}
const d=entry.data,s=d.scenario,policies=['renewable','solar','wind'].filter(k=>s[k]!=null).map(k=>k+' '+(100*s[k]).toFixed(2)+'%');
el('message').textContent=entry.name+' · Economic solver: '+d.solver_status+' · Demand factor '+s.load_factor+' · '+d.hours+' hourly rows × '+fmt(d.hour_weight)+' weight'+(policies.length?' · '+s.relation+' '+s.basis+': '+policies.join(', '):'')+(d.summary.total_usd_year!=null?' · Annual cost $'+Number(d.summary.total_usd_year).toLocaleString(undefined,{maximumFractionDigits:0}):'')+' · Same bus positions in every scenario.';
const uri='data:image/svg+xml;base64,'+entry.images[mode];el('network').src=uri;el('download').href=uri;el('download').download=entry.name+'_'+mode+'.svg';
table('assets',['Bus','Resource','Technology','Existing MW','Added MW','Installed MW','Battery MWh'],d.units.map(u=>[u.bus,u.unit_id,u.storage?'battery':u.technology,fmt(u.existing_mw),fmt(u.new_mw),fmt(u.capacity_mw),u.storage?fmt(u.energy_mwh):'—']));
table('lines',['Line','From','To','Existing MW','Added MW','Installed MW'],d.lines.map(l=>[l.line_id,l.from_bus,l.to_bus,fmt(l.existing_mw),fmt(l.new_mw),fmt(l.capacity_mw)]));}
el('scenario').onchange=render;el('mode').onchange=render;render();
</script></body></html>'''


if __name__ == '__main__':
    main()
