"""Paired, boundary-aware event accounting. Keep all selected IDs in coverage."""
from collections import Counter,defaultdict
import gzip
import json
import math
from pathlib import Path
import statistics as st
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'sumo-conversor'))
from compare_outputs import event_records,input_files,normalize


def initial(trips):
    return {t['id']:dict(id=t['id'],scheduled_departure=t['depart'],departure=None,traffic_entry=None,arrival=None,
        traffic_exit=None,status='not_departed',distance_m=0.0,entries=[],exits=[],entry_events=[],intervals=[],errors=[]) for t in trips}

def matsim(path,trips,lengths):
    records=initial(trips);pending={};vehicle_map={};origin_departures=set();origins={t['id']:t['roads'][0] for t in trips}
    open_file=gzip.open if str(path).endswith('.gz') else open
    with open_file(path,'rb') as stream:
        context=ET.iterparse(stream,events=('start','end'));_,root=next(context)
        for event,e in context:
            if event!='end' or e.tag!='event':continue
            d=e.attrib;kind=d['type'];time=float(d['time']);person=d.get('person');vehicle=d.get('vehicle')
            if kind=='departure' and d.get('legMode')=='car':
                if person not in records:raise ValueError('Unexpected reference car trip')
                r=records[person]
                if r['departure'] is not None:raise ValueError('Duplicate reference departure')
                r.update(departure=time,status='unfinished')
            elif kind=='vehicle enters traffic' and d.get('networkMode')=='car':
                if person not in records or vehicle!=person:raise ValueError('Reference vehicle/person identity mismatch')
                if d['link']!=origins[person]:raise ValueError('Reference origin road mismatch')
                vehicle_map[vehicle]=person;r=records[person]
                r['traffic_entry']=time
                if float(d.get('relativePosition','nan'))!=1:raise ValueError('Unverified reference origin boundary')
                origin_departures.add(vehicle)
            elif kind in ('entered link','left link','vehicle leaves traffic') and vehicle in vehicle_map:
                r=records[vehicle_map[vehicle]];link=d['link']
                if kind=='entered link':
                    if vehicle in pending:raise ValueError('Overlapping reference link traversals')
                    pending[vehicle]=(link,time);r['entries'].append(link);r['entry_events'].append(dict(link=link,time=time))
                elif kind=='left link' and vehicle in origin_departures:
                    # The first departure-link leave follows vehicle entry at relative position one.
                    if link!=origins[vehicle_map[vehicle]]:raise ValueError('Reference origin exit mismatch')
                    r['origin_exit']=time
                    origin_departures.remove(vehicle)
                    if vehicle in pending:raise ValueError('Origin departure unexpectedly overlaps a traversal')
                else:
                    if vehicle in pending:
                        current,start=pending.pop(vehicle)
                        if link!=current or time<start:raise ValueError('Reference link exit mismatch')
                        r['exits'].append(link);r['intervals'].append(dict(link=link,entry=start,exit=time,duration=time-start))
                        r['distance_m']+=lengths[link]
                    elif kind=='left link':raise ValueError('Reference exit without entry')
                    if kind=='vehicle leaves traffic':
                        if float(d.get('relativePosition','nan'))!=1:raise ValueError('Unverified reference destination boundary')
                        r['traffic_exit']=time
            elif kind=='arrival' and d.get('legMode')=='car':
                if person not in records:raise ValueError('Unexpected reference arrival')
                r=records[person]
                if r['arrival'] is not None:raise ValueError('Duplicate reference arrival')
                r.update(arrival=time,status='completed')
            elif kind=='stuckAndAbort' and person in records:records[person]['status']='failed'
            e.clear();root.clear()
    expected={t['id']:t['roads'][1:] for t in trips}
    for ident,r in records.items():
        if r['status']=='completed' and (r['entries']!=expected[ident] or r['exits']!=expected[ident]):r['errors'].append('completed_reference_route_mismatch')
        if r['entries']!=expected[ident][:len(r['entries'])] or r['exits']!=expected[ident][:len(r['exits'])]:r['errors'].append('reference_route_prefix_mismatch')
        if r['departure'] is not None and r['departure']!=r['scheduled_departure']:r['errors'].append('reference_scheduled_departure_mismatch')
    return records

def native_events(files, fmt):
    """Merge parallel writer outputs by modeled clock and causal clock before auditing.

    Positive-length MESO traversals take at least one tick; leave precedes the next
    entry at an equal clock. Origin boundaries are zero-distance and handled first.
    """
    labels={'enter_link','leave_link','sumo_tripinfo','meso_origin_admitted','meso_origin_left'}
    def records():
        for row in event_records(files,fmt,parquet_event_types=labels):
            if row['event_type'] not in labels:continue
            data=json.loads(row['data']) if isinstance(row['data'],str) else row['data']
            yield row,data
    if len(files)==1:
        yield from records()
    else:
        priority={'meso_origin_admitted':0,'meso_origin_left':1,'leave_link':2,'enter_link':3,'sumo_tripinfo':4}
        yield from sorted(records(),key=lambda pair:(float(pair[1]['tick']),pair[0].get('lamport_tick',0) or 0,priority[pair[0]['event_type']]))

def htc(path,trips,mapping,id_map):
    records=initial(trips);origin_roads={v['id']:v.get('htc_origin_road') for v in mapping};by_native={str(v['htc_id']):v['id'] for v in mapping};link_map={str(v):k for k,v in id_map['links'].items()};pending={};trip_records=set();simulations=set()
    files,fmt=input_files(path,'auto')
    for row,d in native_events(files,fmt):
        if row['event_type'] not in {'enter_link','leave_link','sumo_tripinfo','meso_origin_admitted','meso_origin_left'}:continue
        simulations.add(row.get('simulation_id',''))
        kind=row['event_type']
        native=str(d.get('car_id',d.get('vehicle_id'))).removeprefix('htcaid_car_')
        if native not in by_native:raise ValueError('Unexpected HTC car')
        ident=by_native[native];r=records[ident];time=float(d['tick'])
        if kind in ('meso_origin_admitted','meso_origin_left'):
            expected_origin=origin_roads[ident]
            if expected_origin is None or link_map[str(d['link_id'])]!=expected_origin:
                raise ValueError('Unexpected native origin boundary')
            if float(d['link_length'])!=0:raise ValueError('Origin boundary added physical distance')
            if kind=='meso_origin_admitted':
                if r['traffic_entry'] is not None:raise ValueError('Duplicate native origin admission')
                r.update(traffic_entry=time,departure=r['scheduled_departure'],status='unfinished')
            continue
        if kind in ('enter_link','leave_link'):
            if d.get('mode')!='MESO':raise ValueError('Comparison contains a non-MESO traversal')
            link=link_map[str(d['link_id'])]
            if kind=='enter_link':
                if ident in pending:raise ValueError('Overlapping native link traversals')
                pending[ident]=(link,time);r['entries'].append(link);r['entry_events'].append(dict(link=link,time=time));r['status']='unfinished'
                if r['traffic_entry'] is None:r.update(traffic_entry=time,departure=r['scheduled_departure'])
            else:
                if ident not in pending:raise ValueError('Native exit without entry')
                previous,start=pending.pop(ident)
                if previous!=link or time<start:raise ValueError('Native link exit mismatch')
                r['exits'].append(link);r['intervals'].append(dict(link=link,entry=start,exit=time,duration=time-start))
                r['distance_m']+=d['link_length'];r['traffic_exit']=time
        else:
            if ident in trip_records:raise ValueError('Duplicate native trip summary')
            trip_records.add(ident);trip=normalize(d,ident)
            r['status']=trip['status']
            if r['status']=='completed':r['arrival']=trip['arrival']
            r['reported_distance_m']=trip['routeLength']
            if not math.isclose(r['distance_m'],trip['routeLength'],abs_tol=1e-6):r['errors'].append('native_completed_link_distance_accounting_mismatch')
    if len(simulations)!=1:raise ValueError('Mixed native simulations')
    expected={v['id']:v['htc_roads'] for v in mapping}
    for ident,r in records.items():
        if ident not in trip_records:r['errors'].append('missing_native_trip_summary')
        if r['status']=='completed' and (r['entries']!=expected[ident] or r['exits']!=expected[ident]):r['errors'].append('completed_native_route_mismatch')
        if r['entries']!=expected[ident][:len(r['entries'])] or r['exits']!=expected[ident][:len(r['exits'])]:r['errors'].append('native_route_prefix_mismatch')
    return records

def stats(values):
    if not values:return dict(n=0,mean=None,median=None,p95=None)
    values=sorted(values);return dict(n=len(values),mean=st.fmean(values),median=st.median(values),p95=values[math.ceil(.95*len(values))-1])

def compare(trips,reference,candidate):
    if set(reference)!=set(candidate) or set(reference)!={t['id'] for t in trips}:raise ValueError('Paired identity mismatch')
    rows=[];counts={};metrics={}
    for name,records in [('MATSim',reference),('HTC MESO',candidate)]:
        counts[name]={k:sum(r['status']==k for r in records.values()) for k in ('completed','unfinished','failed','not_departed')}
        counts[name]['selected']=len(trips);counts[name]['alignment_errors']=sum(bool(r['errors']) for r in records.values())
    for t in trips:
        a,b=reference[t['id']],candidate[t['id']];complete=a['status']==b['status']=='completed'
        row=dict(id=t['id'],source_person=t['source_person'],source_plan_element=t['source_plan_element'],scheduled_departure=t['depart'],
            matsim_status=a['status'],htc_status=b['status'],matsim_errors=';'.join(a['errors']),htc_errors=';'.join(b['errors']),
            route_links=len(t['roads'])-1,paired_complete=complete)
        for prefix,r in [('matsim',a),('htc',b)]:
            row.update({prefix+'_arrival':r['arrival'],prefix+'_journey_time_s':None if r['arrival'] is None else r['arrival']-t['depart'],
                prefix+'_traffic_time_s':None if r['traffic_entry'] is None or r['traffic_exit'] is None or r['status']!='completed' else r['traffic_exit']-r['traffic_entry'],
                prefix+'_entry_delay_s':None if r['traffic_entry'] is None else r['traffic_entry']-t['depart'],prefix+'_distance_m':r['distance_m']})
        for key in ('journey_time_s','traffic_time_s','entry_delay_s','distance_m'):
            x,y=row['matsim_'+key],row['htc_'+key]
            row['delta_'+key]=y-x if complete and x is not None and y is not None else None
        rows.append(row)
    for key in ('journey_time_s','traffic_time_s','entry_delay_s','distance_m'):
        valid=[r for r in rows if r['delta_'+key] is not None];d=[r['delta_'+key] for r in valid]
        metrics[key]=dict(n=len(d),matsim=stats([r['matsim_'+key] for r in valid]),htc=stats([r['htc_'+key] for r in valid]),
            bias=st.fmean(d) if d else None,mae=st.fmean(abs(v) for v in d) if d else None,
            rmse=math.sqrt(st.fmean(v*v for v in d)) if d else None,p95_absolute=stats([abs(v) for v in d])['p95'])
    # Link counts use every traversal, including completed segments of censored journeys.
    by_link=defaultdict(lambda:dict(MATSim=[],HTC=[]))
    for model,records in [('MATSim',reference),('HTC',candidate)]:
        for r in records.values():
            for i in r['intervals']:by_link[i['link']][model].append(i['duration'])
    entry_counts={m:Counter(x for r in records.values() for x in r['entries']) for m,records in [('MATSim',reference),('HTC',candidate)]}
    links=[]
    for ident,group in sorted(by_link.items()):
        a,b=group['MATSim'],group['HTC'];links.append(dict(link=ident,matsim_entries=entry_counts['MATSim'][ident],htc_entries=entry_counts['HTC'][ident],matsim_traversals=len(a),htc_traversals=len(b),
            matsim_mean_time_s=st.fmean(a) if a else None,htc_mean_time_s=st.fmean(b) if b else None))
    result=dict(selected=len(trips),paired_complete=sum(r['paired_complete'] for r in rows),counts=counts,metrics=metrics,
        route_alignment_passed=all(not r['errors'] for records in (reference,candidate) for r in records.values()))
    return result,rows,links
