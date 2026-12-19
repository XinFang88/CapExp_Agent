"""Input contract for user-built systems, separate from the paper benchmark."""
import json, math, re, hashlib
from pathlib import Path
from zipfile import BadZipFile

FIELDS={
 'Study':'system_id base_mva annual_hours nominal_hz',
 'Buses':'bus_id load_mw load_profile',
 'Lines':'line_id from_bus to_bus x_pu existing_mw max_new_mw annual_usd_mw',
 'Generators':'unit_id bus_id technology kind renewable existing_mw min_new_mw max_new_mw annual_usd_mw variable_usd_mwh availability',
 'Storage':'unit_id bus_id existing_mw min_new_mw max_new_mw duration_h annual_usd_mw charge_eff discharge_eff soc_floor start_soc',
 'Profiles':'hour',
 'Scenarios':'name load_factor basis relation renewable solar wind storage_min_mw storage_max_mw',
 'Frequency':'trip hour rocof_limit_hz_s nadir_drop_limit_hz steady_limit_hz damping_pu governor_s turbine_fraction sg_m_s sg_inverse_droop ibr_m_s ibr_inverse_droop'
}
FIELDS={k:v.split() for k,v in FIELDS.items()}
OPTIONAL={'Lines','Storage','Frequency'}
IBR_CAPS={'ibr_m_max_s','ibr_inverse_droop_max'}
EXTRA_FIELDS={'Generators':IBR_CAPS,'Storage':{'start_mwh','terminal'}|IBR_CAPS,'Scenarios':{'trip'}}
def require(ok,msg):
    if not ok: raise ValueError(msg)

def read_file(path):
    path=Path(path)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    if path.suffix.lower()=='.json':
        def unique(pairs):
            result={}
            for key,val in pairs:
                require(key not in result,f'Duplicate JSON key {key}')
                result[key]=val
            return result
        return json.loads(path.read_text(encoding='utf-8-sig'),object_pairs_hook=unique),digest
    require(path.suffix.lower()=='.xlsx','Use the .xlsx or .json system template')
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException
    try: book=load_workbook(path,read_only=True,data_only=False,keep_links=False)
    except (BadZipFile,InvalidFileException,KeyError) as exc:
        raise ValueError('Unreadable Excel workbook') from exc
    data={}
    try:
        for sheet in book.worksheets:
            name=sheet.title
            if name in ('Guide','START.HERE'): continue
            require(name in FIELDS,f'Unexpected sheet {name}. Check the template sheet names.')
            # Data start in B8. Read the complete sheet, including appended rows and columns.
            sheet.reset_dimensions()
            # Study uses row 8 for input and rows 10 onward for its workbook map.
            rows=sheet.iter_rows(min_row=7,max_row=9 if name=="Study" else None)
            header=list(next(rows,()))[1:]
            keys=[str(c.value).strip() if c.value is not None else '' for c in header]
            while keys and not keys[-1]: keys.pop()
            require(keys and all(keys) and len(set(keys))==len(keys),f'{name} row 7 needs unique, nonblank headers starting at B7')
            expected=set(FIELDS[name])
            require(expected<=set(keys),f'{name} row 7 missing {sorted(expected-set(keys))}')
            if name!='Profiles':
                extra=set(keys)-expected-EXTRA_FIELDS.get(name,set())
                require(not extra,f'{name} row 7 unknown columns {sorted(extra)}')
            data[name]=[]
            empty=None
            for i,row in enumerate(rows,8):
                if name=='Study' and i==9:
                    require(all(c.value is None for c in row),'Study accepts one record in row 8 only')
                if all(c.value is None for c in row):
                    if empty is None: empty=i
                    continue
                require(empty is None,f'{name} row {empty} is blank before row {i}. Keep records together.')
                require(row[0].value is None and not any(c.value is not None for c in row[len(keys)+1:]),
                        f'{name} row {i} contains an entry outside the labeled columns')
                cells=row[1:len(keys)+1]
                for c in cells:
                    if c.data_type in ('f','e'):
                        raise ValueError(f'{name} {c.coordinate} needs a value. Paste calculated results as values.')
                data[name].append(dict(zip(keys,[c.value for c in cells]+[None]*len(keys))))
    finally: book.close()
    return data,digest

def ident(value,where):
    if type(value) in (int,float) and math.isfinite(value) and value==int(value): value=str(int(value))
    require(isinstance(value,str) and re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}',value),
            f'{where} needs a short ID using letters, digits, dots, underscores or hyphens')
    return value

def number(d,key,where,positive=False,limit=None):
    val=d.get(key)
    require(type(val) in (int,float) and math.isfinite(val) and val>=0 and (not positive or val>0),
            f'{where} {key} must be a finite {"positive" if positive else "nonnegative"} number')
    require(limit is None or val<=limit,f'{where} {key} exceeds {limit}. Use fractions for shares and efficiencies.')
    return val

def check_header(name,record,i):
    msg=f'{name} row {i+8}'
    require(isinstance(record,dict),f'{msg} needs a record')
    if name!='Profiles':
        extra=set(record)-set(FIELDS[name])-EXTRA_FIELDS.get(name,set())
        require(not extra,f'{msg} unknown fields {sorted(extra)}')
    return msg

def validate(data):
    require(isinstance(data,dict),'Use a system object containing named tables.')
    require(not set(data)-set(FIELDS),f'Unknown tables {sorted(set(data)-set(FIELDS))}')
    for name in FIELDS:
        if name in OPTIONAL: data.setdefault(name,[])
        require(isinstance(data.get(name),list) and (data[name] or name in OPTIONAL),f'{name} needs rows')
        for i,row in enumerate(data[name]): check_header(name,row,i)
    require(len(data['Study'])==1,'Study needs exactly one system row')
    study=data['Study'][0]
    study['system_id']=ident(study.get('system_id'),'Study system_id')
    for key in ['base_mva','annual_hours','nominal_hz']: number(study,key,'Study row 8',True)
    require(study['annual_hours']>=len(data['Profiles']),'Study annual_hours is below the number of hourly rows')
    columns=set(data['Profiles'][0])-{'hour'}
    for key in columns: ident(key,'Profiles column')
    used=set()
    def profile(row,key,where):
        if row.get(key) in (None,''):
            row[key]=None
            return
        value=ident(row[key],where+' '+key)
        require(value in columns,f'{where} {key} points to missing Profiles column {value}')
        row[key]=value
        used.add(value)
    def new_id(row,field,where,seen):
        value=ident(row.get(field),where+' '+field)
        require(value not in seen,f'{where} duplicate {field} {value}')
        seen.add(value)
        row[field]=value
        return value
    buses=set()
    for i,row in enumerate(data['Buses']):
        loc=f'Buses row {i+8}'
        new_id(row,'bus_id',loc,buses)
        number(row,'load_mw',loc)
        profile(row,'load_profile',loc)
    def bus(row,key,loc):
        value=ident(row.get(key),loc+' '+key)
        require(value in buses,f'{loc} {key} references unknown bus {value}')
        row[key]=value
        return value
    graph={b:set() for b in buses}
    lines=set()
    for i,row in enumerate(data['Lines']):
        loc=f'Lines row {i+8}'
        new_id(row,'line_id',loc,lines)
        a,b=bus(row,'from_bus',loc),bus(row,'to_bus',loc)
        require(a!=b,f'{loc} cannot connect a bus to itself')
        graph[a].add(b)
        graph[b].add(a)
        for key in ('x_pu','existing_mw','max_new_mw','annual_usd_mw'):
            number(row,key,loc,key=='x_pu')
        require(row['existing_mw']+row['max_new_mw']>0,loc+' needs a positive maximum rating')
    seen=set()
    todo=[data['Buses'][0]['bus_id']]
    while todo:
        u=todo.pop()
        if u not in seen:
            seen.add(u)
            todo.extend(graph[u]-seen)
    require(seen==buses,f'Lines leave disconnected buses {sorted(buses-seen)}. Supply one connected system.')
    units=set()
    avail=set()
    for table in ('Generators','Storage'):
        for i,row in enumerate(data[table]):
            loc=f'{table} row {i+8}'
            new_id(row,'unit_id',loc,units)
            bus(row,'bus_id',loc)
            for key in ('existing_mw','min_new_mw','annual_usd_mw'): number(row,key,loc)
            if (table=='Storage' or str(row.get('technology','')).strip().lower()=='solar') and row.get('max_new_mw') is None:
                row['max_new_mw']=None
            else:
                number(row,'max_new_mw',loc)
                require(row['min_new_mw']<=row['max_new_mw'],loc+' min_new_mw exceeds max_new_mw')
            for key in sorted(IBR_CAPS):
                if row.get(key) is not None:
                    require(table=='Storage' or row.get('kind')=='ibr',loc+f' {key} requires an inverter')
                    number(row,key,loc)
            if table=='Generators':
                row['technology']=ident(row.get('technology'),loc+' technology').lower()
                require(row['technology']!='battery',loc+' use the Storage table for batteries')
                require(row.get('kind') in ('sync','ibr','other'),loc+' kind must be sync, ibr or other')
                require(row.get('renewable') in ('yes','no'),loc+' renewable must be yes or no')
                number(row,'variable_usd_mwh',loc)
                profile(row,'availability',loc)
                if row['technology'] in ('solar','wind'):
                    require(row['renewable']=='yes' and row['availability'],loc+' solar and wind need renewable yes and an availability column')
                if row['availability']: avail.add(row['availability'])
            else:
                number(row,'duration_h',loc,True)
                for key in ('charge_eff','discharge_eff','soc_floor'):
                    number(row,key,loc,key.endswith('_eff'),1)
                require(row.get('terminal') in (None,'free','restore'),loc+' terminal must be free or restore')
                if row.get('start_mwh') is None:
                    require(number(row,'start_soc',loc,limit=1)>=row['soc_floor'],loc+' start_soc below soc_floor')
                else:
                    require(row.get('start_soc') is None,loc+' specify start_mwh or start_soc, not both')
                    initial=number(row,'start_mwh',loc)
                    require(row['max_new_mw'] is None or initial<=row['duration_h']*(row['existing_mw']+row['max_new_mw']),
                            loc+' start_mwh exceeds maximum storage energy')
    require(columns==used,f'Unused profile columns {sorted(columns-used)}. Check the profile links or remove unused columns.')
    for i,row in enumerate(data['Profiles']):
        loc=f'Profiles row {i+8}'
        require(number(row,'hour',loc)==i+1,loc+f' needs consecutive hour {i+1}')
        require(set(row)==columns|{'hour'},loc+' has different profile columns')
        for col in columns: number(row,col,loc,limit=1 if col in avail else None)
    require(any(b['load_mw'] and (not b['load_profile'] or any(r[b['load_profile']]>0 for r in data['Profiles'])) for b in data['Buses']),
            'The supplied system has no positive demand.')
    def check_trip(row,loc):
        row['trip']=ident(row.get('trip'),loc+' trip')
        require(row['trip'] in ('largest','largest_capacity') or any(
            g['kind']=='sync' and g['unit_id']==row['trip'] for g in data['Generators']),
            loc+' trip must be largest, largest_capacity or a synchronous unit ID')
    names=set()
    reserved={'source.json','system.json','errors.json','comparison.csv','andes_parameters.json',
              'capexp_andes_validation.html','capexp_topology.html','capexp_topologies.pdf'}
    for i,row in enumerate(data['Scenarios']):
        loc=f'Scenarios row {i+8}'
        name=new_id(row,'name',loc,names).casefold()
        require(name not in reserved,loc+' use a distinct scenario name, ignoring letter case and output filenames')
        reserved.add(name)
        number(row,'load_factor',loc,True)
        if row.get('trip') is not None: check_trip(row,loc)
        require(row.get('basis') in ('capacity','energy'),loc+' basis must be capacity or energy')
        require(row.get('relation') in ('exact','at_least'),loc+' relation must be exact or at_least')
        for key in ('renewable','wind','solar','storage_min_mw','storage_max_mw'):
            if row.get(key) is None: row[key]=None
            else: number(row,key,loc,limit=None if key.startswith('storage') else 1)
        lo,hi=row['storage_min_mw'],row['storage_max_mw']
        require(hi is None or hi>=(lo or 0),loc+' storage_max_mw below storage_min_mw')
        if row['basis']=='capacity':
            require((row['solar'] or 0)+(row['wind'] or 0)<=1+1e-10,loc+' component shares exceed 100%')
    require(len(data['Frequency'])<=1,'Frequency takes one parameter row or no data')
    if data['Frequency']:
        row=data['Frequency'][0]
        loc='Frequency row 8'
        check_trip(row,loc)
        if row.get('hour') is not None:
            val=number(row,'hour',loc,True,len(data['Profiles']))
            require(int(val)==val,loc+' hour must be an integer')
            row['hour']=int(val)
        for key in FIELDS['Frequency'][2:]:
            if key.startswith('ibr_') and row.get(key) is None: continue
            number(row,key,loc,key not in ['turbine_fraction','sg_inverse_droop','ibr_m_s','ibr_inverse_droop'],1 if key=='turbine_fraction' else None)
        require(row['nadir_drop_limit_hz']>row['steady_limit_hz'],loc+' nadir_drop_limit_hz must exceed steady_limit_hz')
    return data
