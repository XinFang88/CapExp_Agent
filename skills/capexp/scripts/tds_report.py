"""Write an offline report from verified ANDES outputs. No external web requests."""
import json
import csv
from pathlib import Path
import pandas as pd
import numpy as np

def write_dynamic_report(root, data):
    import csv
    root=Path(root)
    def table(path):
        with path.open(encoding='utf8',newline='') as f: return list(csv.DictReader(f))
    items=[]
    for s in data['Scenarios']:
        folder=root/s['name']
        info=folder/'andes_result.json'
        if not info.exists(): continue
        r=json.loads(info.read_text())
        case=dict(name=s['name'],params=s,r=r)
        items.append(case)
        if not r['completed']: continue
        metrics=table(folder/'andes_metrics.csv')
        limits=table(folder/'andes_limits.csv')
        units=table(folder/'andes_machines.csv')
        # Limit embedded traces on large grids. Always include extrema.
        chosen=list(dict.fromkeys([r[k]['bus'] for k in ['worst_nadir','worst_rocof','worst_tail']]+
                                  [m['bus'] for m in metrics]))[:12]
        keys=['seconds']+[f'bus_{b}_hz' for b in chosen]+[f'bus_{b}_rocof_hz_s' for b in chosen]
        f=pd.read_csv(folder/'andes_frequency.csv',usecols=keys)
        case.update(metrics=metrics,units=units,limits=limits,buses=chosen,
                    rows={k:f[k].round(9).tolist() for k in keys},
                    screen=json.loads((folder/'result.json').read_text())['screen'])
    if not items: return
    payload=json.dumps(dict(study=data['Study'][0],items=items),allow_nan=False,separators=(',',':'))
    (root/'CapExp_ANDES_Validation.html').write_text(DYNAMIC_PAGE.replace('@@DATA@@',payload.replace('<',r'\u003c')),encoding='utf8')


DYNAMIC_PAGE=r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CapExp · ANDES frequency validation</title>
<style>
:root{--ink:#142f44;--gray:#52697a;--line:#d7e2e7;--bg:#f3f6f6;--teal:#006e65;--red:#ad3325}
*{box-sizing:border-box}body{font:15px/1.5 system-ui,sans-serif;color:var(--ink);background:var(--bg);margin:0}header{background:#102e43;color:white;padding:26px 0 29px}main,.head{width:min(1160px,93vw);margin:auto}.row{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px}
.brand{letter-spacing:2px;text-transform:uppercase;color:#96e0d1;font-size:12px;font-weight:700}
h1{font-size:clamp(25px,4vw,36px);line-height:1.2;font-weight:650;letter-spacing:-1px;margin:10px 0}h2{font-weight:650;font-size:19px;margin:0}p{margin:5px 0;color:var(--gray)}header p{color:#c3d5de}
button,select{font:inherit;font-weight:550;font-size:14px;padding:8px 13px;color:var(--ink);background:white;border:1px solid #b6c9ce;border-radius:6px;cursor:pointer}
button:hover,button.active{color:white;background:var(--teal);border-color:var(--teal)}button:focus-visible,select:focus-visible{outline:3px solid #f9bb38}
main{padding:23px 0 44px}.group{display:flex;gap:6px;flex-wrap:wrap}section,article{background:#fff;border:1px solid var(--line);padding:18px 20px;border-radius:10px}section{margin-top:16px}
#subject{margin:20px 0 12px}#subject h2{font-size:22px}#summary{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
b.value{display:block;font-size:clamp(21px,2.2vw,30px);letter-spacing:-.6px;line-height:1.45;font-variant-numeric:tabular-nums}
small,.hint{color:var(--gray);font-size:13px}article small{display:block;margin-top:5px}.tag{display:inline-block;font-size:11px;letter-spacing:.7px;font-weight:750;padding:3px 8px;border-radius:4px;background:#fff2d4;color:#825500}.FAIL{background:#ffeae5;color:var(--red)}.PASS{background:#dff6ef;color:#006858}
#plots{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin-top:14px}.chart{min-width:0}.chart h3{font-size:14px;margin:0 0 2px}.chart svg{display:block;width:100%;overflow:visible}svg text{font:11px system-ui;fill:#496377}#key{font-size:13px;min-height:1.7em;display:flex;gap:18px;flex-wrap:wrap;margin:3px 0 5px}
.dot{display:inline-block;height:9px;width:9px;border-radius:50%;margin-right:6px}.scroll{overflow:auto}table{width:100%;font-variant-numeric:tabular-nums;border-collapse:collapse;font-size:13px;margin:12px 0}td,th{text-align:right;border-bottom:1px solid #e5ecee;padding:9px 10px;white-space:nowrap}th{background:#f0f5f6;font-weight:600;color:var(--gray)}td:first-child,th:first-child{text-align:left}td.warn{color:var(--red);font-weight:600}td.issues{white-space:normal;text-align:left;min-width:185px}footer{margin-top:20px;font-size:13px}#note{padding:12px 16px;background:#eef5f6;border-left:3px solid #007e75;margin-top:12px;font-size:14px}
[hidden]{display:none!important}@media(max-width:820px){#summary{grid-template-columns:1fr 1fr}#plots{grid-template-columns:1fr}section,article{padding:12px}.row{align-items:flex-start}#subject h2{font-size:19px}}
@media print{header{background:white;color:#153348}header p,.brand{color:#244}button,select{display:none}section{break-inside:avoid}body{background:white}main,.head{width:100%}}
</style></head>
<body><header><div class="head"><div class="brand">CapExp &nbsp; / &nbsp; ANDES time-domain study</div><h1>Frequency after a generator trip</h1><p id="context"></p></div></header>
<main><p><a href="CapExp_Topology.html">View network topology and expansion capacity for each scenario</a></p>
<div class="row"><div class="group" id="cases"></div><button id="save">Export validation JSON</button></div>
<div id="subject" aria-live="polite"></div>
<div id="body"><div id="summary"></div>
<section><div class="row"><h2>Local bus response</h2><div class="group"><select id="bus" aria-label="Bus"></select><button id="zoom">Full duration</button></div></div>
<div id="plots"><div class="chart"><h3>Frequency · Hz</h3><svg id="freq" viewBox="0 0 518 242"></svg></div><div class="chart"><h3>Rate of change · Hz/s</h3><svg id="rate" viewBox="0 0 518 242"></svg></div></div>
<div id="key"></div><div class="hint" id="readout"></div><div id="note"></div></section>
<section><h2>Frequency criteria by bus</h2><p class="hint" id="method"></p><div class="scroll" id="metrics"></div></section>
<section><h2>Response capability</h2><p class="hint">The audit compares modeled inverter output with available MW, rated MVA and usable battery energy. A post-trip synchronous overload requires review against the short-term rating.</p><div class="scroll" id="limits"></div></section>
<section><h2>Machine settings</h2><p id="basis" class="hint"></p><div class="scroll" id="machines"></div></section>
</div><footer><p>CapExp uses GENCLS synchronous generators, TGOV1 governors where enabled, and REGCV1 virtual synchronous inverters where support is assigned. Changes in inverter output are checked after simulation. A resource violation means the simulated response cannot be credited as deliverable.</p><p>Results cover the selected operating point and contingency. They do not establish voltage, thermal or protection security.</p></footer>
</main>
<script>
const study=@@DATA@@, el=id=>document.getElementById(id),fmt=(x,n=3)=>Number(x).toFixed(n);
const colors=['#087b75','#d5890a','#355bc6','#87359a','#69798e','#c34c7d','#3f873e','#005077','#b23422','#677301','#724228','#444'];
let current,zoomed=true;
function span(s){return '<span class="tag '+s+'">'+s+'</span>'}
function table(id,heads,rows){
 const tbl=document.createElement('table');
 for(const [i,row] of [heads,...rows].entries()){
 const tr=tbl.insertRow();
 for(const cell of row){const td=document.createElement(i?'td':'th');td.textContent=Array.isArray(cell)?cell[0]:cell;
 if(Array.isArray(cell))td.className=cell[1];tr.append(td)}}
 el(id).replaceChildren(tbl)
}
function card(title,value,detail,status){return '<article><div class="row">'+title+(status?span(status):'')+'</div><b class="value">'+value+'</b><small>'+detail+'</small></article>'}
const pass=x=>x?'PASS':'FAIL';
function select(i){
 current=study.items[i];const {name,r,metrics,limits,units,buses,screen}=current;
 [...el('cases').children].forEach((b,j)=>{b.classList.toggle('active',i===j);b.setAttribute('aria-pressed',i===j)});
 el('body').hidden=!r.completed; el('subject').replaceChildren();
 if(!r.completed){el('subject').textContent=name+' · INCONCLUSIVE · '+r.error;return}
 const k=r.thresholds,m=r.method;
 el('subject').innerHTML='<div class="row"><h2>'+r.trip+' disconnected at '+fmt(r.event_s,2)+' s &nbsp; '+span(r.status)+'</h2><b>'+fmt(r.lost_mw,2)+' MW lost</b></div><p>Planning hour '+r.hour+' · Event verified in ANDES '+r.version+' · '+r.samples.toLocaleString()+' samples · '+fmt(1000*m.step_s,2)+' ms requested step</p>';
 const f=r.worst_nadir, v=r.worst_rocof,e=r.worst_tail,unsettled=r.unsettled_buses.length;
 const qstat=metrics.some(x=>x.qss_pass==='False')?'FAIL':unsettled?'INCONCLUSIVE':'PASS';
 el('summary').innerHTML=card('Peak |RoCoF|',fmt(Math.abs(v.selected_rocof_hz_s))+' Hz/s',v.bus+' · limit '+k.abs_rocof_hz_s+' Hz/s',pass(v.rocof_pass))+
 card('Nadir',fmt(f.nadir_hz)+' Hz',f.bus+' · floor '+fmt(k.nadir_hz,2)+' Hz',pass(f.nadir_pass))+
 card('Final deviation',fmt(Math.abs(e.final_mean_hz-k.frequency_hz),4)+' Hz',e.bus+' · limit '+k.steady_deviation_hz+' Hz',qstat)+
 card('Unit limits',r.resource_violations.length+' flags',limits.filter(x=>x.violations).length+' of '+limits.length+' units with violations',pass(!r.resource_violations.length))
 el('bus').replaceChildren(new Option(metrics.length>4?'Compare critical buses':'Compare buses',''));
 for(const b of buses)el('bus').add(new Option(b,b));
 el('method').textContent='The decision uses '+(m.rocof_method==='sampled'?'adjacent-sample':'sliding-window')+' RoCoF. The second estimate uses a '+m.window_s+' s window. The final '+m.tail_s+' s must stay within a '+m.settle_hz+' Hz peak-to-peak range.';
 const cell=(v,ok)=>[v,ok==='False'?'warn':''];
 table('metrics',['Bus','Nadir (Hz)','Time (s)','Sampled (Hz/s)','Window (Hz/s)','Final mean (Hz)','Settled','Result'],metrics.map(a=>[a.bus,cell(fmt(a.nadir_hz),a.nadir_pass),fmt(a.nadir_time_s),cell(fmt(a.sampled_rocof_hz_s),m.rocof_method==='sampled'?a.rocof_pass:'True'),cell(fmt(a.window_rocof_hz_s),m.rocof_method==='window'?a.rocof_pass:'True'),cell(fmt(a.final_mean_hz,4),a.qss_pass),a.settled==='True'?'Yes':'No',[([a.qss_pass,a.nadir_pass,a.rocof_pass].includes('False')?'FAIL':a.qss_pass?'PASS':'INCONCLUSIVE'),[a.qss_pass,a.nadir_pass,a.rocof_pass].includes('False')?'warn':'']]));
 table('limits',['Unit','Initial MW','Peak MW after trip','Available MW','Peak MVA','Rated MVA','Checks'],limits.map(a=>[a.unit_id,fmt(a.ac_mw,2),fmt(a.max_mw,2),fmt(a.available_mw,2),fmt(a.peak_mva,2),fmt(a.sn_mva,2),[a.violations||a.review||'No flag',(a.violations||a.review)?'warn issues':'issues']]));
 el('basis').textContent='Allocation base '+fmt(r.allocation_base_mw,2)+' MW · Network base '+r.network_mva+' MVA · Slack adjustment '+fmt(r.slack_adjustment_mw,4)+' MW at '+r.slack;
 table('machines',['Unit','Bus','Model','Installed MW','M (s) on MW base','1/R on MW base','Network M (s)','Network 1/R'],units.map(a=>[a.unit_id,a.bus,a.model,fmt(a.capacity_mw,2),fmt(a.m_on_mw_base_s),fmt(a.inverse_droop_on_mw_base),fmt(a.m_network_s),fmt(a.gain_network)]));
 el('note').textContent='Frequency criteria · '+r.frequency_status+'     /     Online rotor separation · '+fmt(r.max_online_sg_spread_deg,2)+'°     /     Terminal voltages · '+fmt(r.min_voltage_pu)+'–'+fmt(r.max_voltage_pu)+' pu. '+(r.sg_overload_review?.length?'Review short-term MVA ratings for '+r.sg_overload_review.map(x=>x.unit_id).join(', ')+'. ':'')+(unsettled?unsettled+' buses did not settle. ':'')+(r.resource_violations.length?'Review unit limits before crediting the simulated response.':'');
 plot()
}
function plot(){
 const {buses,rows,r}=current, active=el('bus').value?[el('bus').value]:buses.slice(0,4),t=rows.seconds;
 const start=zoomed?Math.max(0,r.event_s-.16):0, end=zoomed?Math.min(r.end_s,r.event_s+1.45):r.end_s;
 let first=t.findIndex(x=>x>=start),last=t.findIndex(x=>x>end); if(last<0)last=t.length;
 const X=x=>57+446*(x-start)/(end-start),txt=(x,y,s,anchor='middle')=>'<text x="'+x+'" y="'+y+'" text-anchor="'+anchor+'">'+s+'</text>';
 const line=(x,y,a,b,c,d='')=>'<line x1="'+x+'" y1="'+y+'" x2="'+a+'" y2="'+b+'" stroke="'+c+'" stroke-dasharray="'+d+'"/>';
 for(const [id,tail] of [['freq','_hz'],['rate','_rocof_hz_s']]){
 let series=active.map(b=>rows['bus_'+b+tail]),lim=r.thresholds;
 let guides=id==='freq'?[lim.nadir_hz,lim.frequency_hz-lim.steady_deviation_hz,lim.frequency_hz]:[-lim.abs_rocof_hz_s,lim.abs_rocof_hz_s];
 let hi=Math.max(...guides),lo=Math.min(...guides);
 for(const a of series)for(let i=first;i<last;i++){lo=Math.min(lo,a[i]);hi=Math.max(hi,a[i])}
 let pad=(hi-lo)*.09;hi+=pad;lo-=pad;const Y=y=>202-179*(y-lo)/(hi-lo);
 let svg='';
 for(let j=0;j<=4;j++){let v=lo+j*(hi-lo)/4,y=Y(v);svg+=line(57,y,503,y,'#dce5eb')+txt(50,y+4,fmt(v,2),'end')+txt(57+446*j/4,220,fmt(start+j*(end-start)/4,2))}
 for(const g of guides)svg+=line(57,Y(g),503,Y(g),g===lim.frequency_hz?'#839399':'#bc4c3e','5 4');
 svg+=line(X(r.event_s),19,X(r.event_s),202,'#466374','3 4')+txt(X(r.event_s)+4,13,'Trip','start')+txt(275,239,'Seconds');
 for(const [j,a] of series.entries()){
 let pts='';for(let i=first;i<last;i++)pts+=fmt(X(t[i]),2)+','+fmt(Y(a[i]),2)+' ';
 svg+='<polyline fill="none" points="'+pts+'" stroke="'+colors[buses.indexOf(active[j])]+'" stroke-width="1.9" stroke-linejoin="round"/>'}
 el(id).innerHTML=svg+'<line id="cursor'+id+'" y1="18" y2="202" stroke="#43616e" visibility="hidden"/>';
 el(id).onpointermove=ev=>{
 const rect=el(id).getBoundingClientRect(),v=(ev.clientX-rect.left)/rect.width*518;
 const x=start+(end-start)*Math.min(1,Math.max(0,(v-57)/446));
 let l=first,h=last-1;while(l<h){let mid=(l+h)>>1;if(t[mid]<x)l=mid+1;else h=mid}
 for(const n of ['freq','rate']){const z=el('cursor'+n);z.setAttribute('visibility','visible');for(const k of ['x1','x2'])z.setAttribute(k,X(t[l]))}
 el('readout').textContent=fmt(t[l],4)+' s  ·  '+active.map(b=>b+'   '+fmt(rows['bus_'+b+'_hz'][l])+' Hz   /   '+fmt(rows['bus_'+b+'_rocof_hz_s'][l])+' Hz/s').join('   ·   ')
 }
 }
 el('key').innerHTML=active.map(b=>'<span><i class="dot" style="background:'+colors[buses.indexOf(b)]+'"></i>'+b+'</span>').join('')+'<span>Red dashes show limits</span>';
 el('readout').textContent='Move over a curve to read local frequency and sampled RoCoF. '+(current.metrics.length>active.length?'All buses are evaluated in the table.':'');
 el('zoom').textContent=zoomed?'Full duration':'Zoom to trip'
}
el('context').textContent=study.study.system_id+'   ·   '+study.study.nominal_hz+' Hz   ·   '+study.items.length+' scenarios   ·   '+(study.items[0].r.parameters==='illustrative'?'Illustrative network and control settings':'User-provided dynamic settings');
study.items.forEach((a,i)=>{let b=document.createElement('button');b.textContent=a.name;b.onclick=()=>select(i);el('cases').append(b)});
el('zoom').onclick=()=>{zoomed=!zoomed;plot()};el('bus').onchange=plot;
el('save').onclick=()=>{let a=document.createElement('a');let url=URL.createObjectURL(new Blob([JSON.stringify(current,null,2)],{type:'application/json'}));a.href=url;a.download=current.name+'_ANDES.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1500)};
select(0)
</script></body></html>"""
