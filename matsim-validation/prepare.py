"""Create identical fixed-route car demand for a bounded MATSim / HTC MESO study."""
from collections import Counter,defaultdict
import gzip
import hashlib
import json
import math
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

WORKSPACE=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(WORKSPACE/'tools/scenario-db-converter'))
sys.path.insert(0,str(WORKSPACE/'tools'))
from scenario_output_writer import (shard_and_write_actors,write_city_map_json,build_simulation_json,
 write_simulation_json,build_scenario_metadata,write_scenario_metadata,write_generation_report)
from scenario_common.streets import write_streets_csv
from pyproj import Transformer


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def write(path,data):Path(path).write_text(json.dumps(data,indent=2,allow_nan=False)+'\n')

def seconds(value):
    if value is None or value in ('undefined','NaN','Infinity'):raise ValueError('Undefined departure')
    parts=value.split(':')
    t=sum(float(x)*scale for x,scale in zip(parts,(3600,60,1))) if len(parts)==3 else float(value)
    if not math.isfinite(t) or t<0 or t!=int(t):raise ValueError('Departure is not on the common one-second grid')
    return int(t)

def select_trips(path,limit,begin=0,end=86400):
    trips=[];counts=Counter()
    with gzip.open(path,'rb') as f:
        context=ET.iterparse(f,events=('start','end'));_,root=next(context)
        for event,person in context:
            if event!='end' or person.tag!='person':continue
            counts['persons']+=1
            plans=person.findall('plan');selected=[p for p in plans if p.get('selected')=='yes']
            if len(selected)!=1:
                counts['persons_without_exactly_one_selected_plan']+=1;person.clear();root.clear();continue
            for index,leg in enumerate(list(selected[0])):
                if leg.tag!='leg':continue
                counts['legs']+=1
                if leg.get('mode')!='car':counts['non_car_legs']+=1;continue
                route=leg.find('route')
                if route is None or route.get('type')!='links':counts['car_legs_without_network_route']+=1;continue
                try:depart=seconds(leg.get('dep_time'))
                except ValueError:counts['car_legs_with_unsupported_departure']+=1;continue
                if not begin<=depart<end:counts['car_legs_outside_departure_window']+=1;continue
                links=(route.text or '').split()
                if len(links)<2 or route.get('start_link')==route.get('end_link'):
                    counts['same_link_or_empty_car_routes']+=1;continue
                if links[0]!=route.get('start_link') or links[-1]!=route.get('end_link'):
                    raise ValueError('Unsupported route boundary encoding; never silently substitute routes')
                counts['eligible_car_trips']+=1
                trips.append(dict(source_person=person.get('id'),source_plan_element=index,
                    original_vehicle=route.get('vehicleRefId'),depart=depart,roads=links,
                    source_declared_distance_m=float(route.get('distance','nan'))))
            person.clear();root.clear()
    trips.sort(key=lambda t:(t['depart'],t['source_person'],t['source_plan_element']))
    if len(trips)<limit:raise ValueError(f'Only {len(trips)} eligible trips, requested {limit}')
    selected=trips[:limit]
    for i,t in enumerate(selected):t['id']=f'trip{i:06d}'
    counts['selected_car_trips']=len(selected);counts['eligible_trips_outside_bounded_cohort']=len(trips)-limit
    return selected,dict(counts)

def read_network(path,used):
    nodes={};links={};settings={}
    with gzip.open(path,'rb') as f:
        for event,e in ET.iterparse(f,events=('start','end')):
            if event=='start' and e.tag=='links':settings=dict(e.attrib)
            if event!='end':continue
            if e.tag=='node':nodes[e.get('id')]=dict(e.attrib);e.clear()
            elif e.tag=='link':
                if e.get('id') in used:
                    a=dict(e.attrib)
                    if 'car' not in a.get('modes','car').split(','):raise ValueError('Selected route uses non-car road')
                    if float(a['length'])<=0 or float(a['freespeed'])<=0 or float(a['capacity'])<=0:raise ValueError('Invalid source road')
                    links[a['id']]=a
                e.clear()
    if set(links)!=used:raise ValueError('Selected route has missing network roads')
    needed={a[k] for a in links.values() for k in ('from','to')}
    return {k:nodes[k] for k in sorted(needed)},links,settings

def xml_file(path,root,doctype=None):
    body=ET.tostring(root,encoding='unicode')
    prefix='<?xml version="1.0" encoding="utf-8"?>\n'+(doctype+'\n' if doctype else '')
    Path(path).write_text(prefix+body+'\n')

def matsim_inputs(root,trips,nodes,links,settings,vehicle_types):
    root.mkdir(exist_ok=False)
    network=ET.Element('network');ns=ET.SubElement(network,'nodes')
    for a in nodes.values():ET.SubElement(ns,'node',a)
    ls=ET.SubElement(network,'links',settings)
    for ident in sorted(links):ET.SubElement(ls,'link',links[ident])
    xml_file(root/'network.xml',network,'<!DOCTYPE network SYSTEM "http://www.matsim.org/files/dtd/network_v2.dtd">')
    population=ET.Element('population');vehicles=ET.parse(vehicle_types).getroot()
    # Preserve the source car type, including access and egress times. Other modes are excluded explicitly.
    for child in list(vehicles):
        if child.tag.split('}')[-1]!='vehicleType' or child.get('id')!='car':vehicles.remove(child)
    nsuri='{http://www.matsim.org/files/dtd}'
    for t in trips:
        person=ET.SubElement(population,'person',id=t['id']);plan=ET.SubElement(person,'plan',selected='yes')
        ET.SubElement(plan,'activity',type='origin',link=t['roads'][0],end_time=str(t['depart']))
        leg=ET.SubElement(plan,'leg',mode='car',dep_time=str(t['depart']))
        route=ET.SubElement(leg,'route',type='links',start_link=t['roads'][0],end_link=t['roads'][-1],vehicleRefId=t['id'])
        route.text=' '.join(t['roads'])
        ET.SubElement(plan,'activity',type='destination',link=t['roads'][-1])
        ET.SubElement(vehicles,nsuri+'vehicle',id=t['id'],type='car')
    xml_file(root/'plans.xml',population,'<!DOCTYPE population SYSTEM "http://www.matsim.org/files/dtd/population_v6.dtd">')
    xml_file(root/'vehicles.xml',vehicles)

def matsim_config(root,output,protocol):
    config=ET.Element('config')
    def module(name,values):
        e=ET.SubElement(config,'module',name=name)
        for k,v in values.items():ET.SubElement(e,'param',name=k,value=str(v))
        return e
    module('global',dict(randomSeed=protocol['seed'],numberOfThreads=protocol.get('processors',4),coordinateSystem='EPSG:25832'))
    module('controller',dict(firstIteration=0,lastIteration=0,outputDirectory=output,overwriteFiles='failIfDirectoryExists',
        writeEventsInterval=1,writePlansInterval=0))
    module('network',dict(inputNetworkFile=root/'network.xml'))
    module('plans',dict(inputPlansFile=root/'plans.xml'))
    module('vehicles',dict(vehiclesFile=root/'vehicles.xml'))
    module('qsim',dict(startTime=0,endTime=protocol['horizon_seconds'],flowCapacityFactor=protocol['capacity_factor'],
        storageCapacityFactor=protocol['storage_factor'],numberOfThreads=protocol.get('processors',4),mainMode='car',trafficDynamics='kinematicWaves',
        linkDynamics='PassingQ',stuckTime=30.0,removeStuckVehicles='false',vehiclesSource='fromVehiclesData',
        insertingWaitingVehiclesBeforeDrivingVehicles='true',usePersonIdForMissingVehicleId='false'))
    module('routing',dict(networkModes='car',networkRouteConsistencyCheck='disable'))
    module('transit',dict(useTransit='false'))
    score=module('scoring',{})
    for kind in ['origin','destination']:
        params=ET.SubElement(score,'parameterset',type='activityParams')
        for k,v in dict(activityType=kind,typicalDuration='24:00:00').items():ET.SubElement(params,'param',name=k,value=v)
    xml_file(root/'config.xml',config,'<!DOCTYPE config SYSTEM "http://www.matsim.org/files/dtd/config_v2.dtd">')

def htc_inputs(root,trips,nodes,links,protocol):
    root.mkdir(exist_ok=False);actors=[];city_nodes=[];city_edges=[]
    separate=protocol.get('native_capacity_model','legacy')=='separate'
    if protocol.get('native_capacity_model','legacy') not in ('legacy','separate'):
        raise ValueError('Unsupported native MESO capacity model')
    cell=float(protocol.get('effective_cell_size_m',7.5))
    if not math.isfinite(cell) or cell<=0:raise ValueError('Storage cell size must be positive metres')
    node_ids={n:i+1 for i,n in enumerate(sorted(nodes))};link_ids={n:i+len(node_ids)+1 for i,n in enumerate(sorted(links))}
    outgoing=defaultdict(list)
    for source,l in links.items():outgoing[l['from']].append(link_ids[source])
    project=Transformer.from_crs('EPSG:25832','EPSG:4326',always_xy=True)
    def actor(ident,kind,data,dependencies=None):
        return dict(id=ident,typeActor='hybrid.actor.'+kind,data=dict(dataType='model.hybrid.entity.state.'+kind+'State',content=data),dependencies=dependencies or {})
    for source,ident in node_ids.items():
        a=nodes[source];lon,lat=project.transform(float(a['x']),float(a['y']))
        actors.append(actor(ident,'Node',dict(startTick=0,scheduleOnTimeManager=False,latitude=lat,longitude=lon,links=outgoing[source],connections={},signals={},busStops={},subwayStations={})))
        city_nodes.append(dict(id=ident,resourceId=ident,classType='hybrid.actor.Node',latitude=lat,longitude=lon))
    for source,ident in link_ids.items():
        a=links[source];speed=float(a['freespeed'])*3.6;length=float(a['length'])
        reference=protocol.get('native_capacity_reference','historical-flow-number')
        if reference=='geometric-storage':
            # capacity is an occupancy reference S [vehicles], not source hourly flow F.
            capacity=float(max(1,math.ceil(length*float(a['permlanes'])/cell*protocol['storage_factor'])))
        elif reference=='historical-flow-number':
            capacity=max(1.0,float(a['capacity'])*protocol['capacity_factor'])
        else:
            raise ValueError('Unknown native_capacity_reference')
        content=dict(startTick=0,scheduleOnTimeManager=False,**{'from':node_ids[a['from']],'to':node_ids[a['to']]},length=length,
            lanes=max(1,round(float(a['permlanes']))),speedLimit=speed,freeSpeed=speed,currentSpeed=speed,capacity=capacity,
            registered=[],simulationMode='MESO')
        if separate:
            content['mesoCapacity']=dict(flowVehiclesPerHour=float(a['capacity'])*protocol['capacity_factor'],
                storageVehicles=max(1,math.ceil(length*float(a['permlanes'])/cell*protocol['storage_factor'])))
        actors.append(actor(ident,'Link',content,{'from_node':dict(id=node_ids[a['from']],classType='hybrid.actor.Node'),
            'to_node':dict(id=node_ids[a['to']],classType='hybrid.actor.Node')}))
        city_edges.append(dict(source_id=node_ids[a['from']],target_id=node_ids[a['to']],weight=length,
            label=dict(id=ident,resourceId=ident,classType='hybrid.actor.Link',length=length)))
    car_base=len(node_ids)+len(link_ids)+1;mapping=[]
    for i,t in enumerate(trips):
        # MATSim inserts a departing car at the end of its activity link. Verify against the toy fixture before Berlin replay.
        route=t['roads'][1:] if protocol['origin_link_position']=='end' else t['roads']
        car_id=car_base+i
        actor_route=t['roads'] if separate and protocol['origin_link_position']=='end' else route
        origin=node_ids[links[route[0]]['from']];dest=node_ids[links[route[-1]]['to']]
        actors.append(actor(car_id,'Car',dict(startTick=t['depart'],scheduleOnTimeManager=True,origin=origin,destination=dest,
            actorType='Car',size=7.5,distance=0,currentSimulationMode='MESO',microState=None,
            precomputedRoute=[dict(linkId=link_ids[x],nodeId=node_ids[links[x]['to']]) for x in actor_route],
            **(dict(mesoOriginLinkId=link_ids[t['roads'][0]]) if separate and protocol['origin_link_position']=='end' else {})),
            {'from_node':dict(id=origin,classType='hybrid.actor.Node'),'to_node':dict(id=dest,classType='hybrid.actor.Node')}))
        mapping.append(dict(id=t['id'],htc_id=car_id,htc_roads=route,planned_departure=t['depart'],
            **(dict(htc_origin_road=t['roads'][0]) if separate and protocol['origin_link_position']=='end' else {}),
            effective_distance_m=sum(float(links[x]['length']) for x in route)))
    groups=shard_and_write_actors(actors,root/'data')
    write_city_map_json(dict(directed=True,nodes=city_nodes,edges=city_edges),root/'data')
    sim=build_simulation_json(root.name,'MATSim Berlin fixed-route car comparison','Derived car-only benchmark; see parity.json',groups,
        str(root.parent),end_tick=protocol['horizon_seconds'],random_seed=protocol['seed'],settings=protocol.get('htc_settings'))
    write_simulation_json(root,sim)
    write_scenario_metadata(root,build_scenario_metadata('MATSim Berlin MESO','Fixed source routes, independent car-trip agents',
        dict(format='MATSim XML',license='CC-BY-4.0'),dict(format='HTC',simulation_mode='MESO'),
        dict(cars=len(trips),nodes=len(node_ids),links=len(link_ids)),protocol))
    write_generation_report(root,'MATSim Berlin MESO','../input','MATSim XML',root.name,groups)
    write_streets_csv(root)
    write(root/'id-map.json',dict(nodes=node_ids,links=link_ids));write(root/'vehicle-map.json',mapping)
    differences=['MATSim queue flow and storage capacity versus native HTC occupancy-threshold speed and admission semantics',
         'Scaled source flow-capacity numbers are imported, clamped to at least one for native integer admission; units and behavior are not equivalent in HTC']
    if protocol.get('native_capacity_reference')=='geometric-storage':
        differences=['Native capacity S = max(1, ceil(length_m * source_lanes / cell_m * storage_factor)) vehicles; hourly source flow is never used as occupancy',
            'Original mixed-mode HTC MESO uses occupancy-based admission and density speed, without an independent hourly discharge limit',
            'Integer geometric storage is not QSim effective storage: buffer/free-flow/kinematic-wave floors can differ']
    if separate:
        differences=['Explicit native flow (vehicles/hour) and integer geometric storage (vehicles); native storage uses ceiling and minimum one, not all QSim kinematic-wave storage floors',
            'Native density speed retains its legacy capacity reference; separate flow and storage do not replace it with QSim queue travel',
            'Native shared flow-credit controls discharge and zero-distance origin-end admission; QSim exit-buffer processing/order is not fully reproduced',
            'Native entry holding queues release upstream space before downstream physical admission; full upstream spillback and merge priorities remain unsupported']
    write(root/'parity.json',dict(scope='Fixed-route car-only derived scenario, not the full calibrated multimodal Berlin simulation',
        matched=['Selected source car trips','Scheduled departure times','Fixed source road sequence','Road lengths and free speeds','One-second clock','Same reduced route-union graph'],
        differences=differences+[
         'MATSim kinematicWaves/PassingQ versus native density-speed law and per-link ceiling of travel duration',
         'MATSim access/egress attributes and origin/end-link timing versus native Car/Node handoff',
         'HTC rounds fractional source lane counts to integer lanes',
         'Separate car-trip agents remove source person/vehicle activity-chain dependencies and background non-car traffic']))
    return mapping

def prepare(root,protocol):
    input_dir=WORKSPACE/'tools/matsim-validation/input'
    trips,counts=select_trips(input_dir/'berlin-v6.4-1pct.plans.xml.gz',protocol['vehicles'],*protocol['departure_window'])
    used={x for t in trips for x in t['roads']};nodes,links,settings=read_network(input_dir/'berlin-v6.4-network-with-pt.xml.gz',used)
    if settings['capperiod']!='01:00:00':raise ValueError('Unsupported source capacity period')
    if protocol.get('native_capacity_model')=='separate' and not math.isclose(float(settings.get('effectivecellsize',7.5)),float(protocol.get('effective_cell_size_m',7.5))):raise ValueError('Native storage cell size differs from source network')
    for t in trips:
        for a,b in zip(t['roads'],t['roads'][1:]):
            if links[a]['to']!=links[b]['from']:raise ValueError('Disconnected source route')
    write(root/'selection.json',dict(trips=trips,counts=counts,departure_range=[trips[0]['depart'],trips[-1]['depart']],network=dict(nodes=len(nodes),links=len(links),source_attributes=settings)))
    write(root/'selection-seal.json',dict(sha256=sha(root/'selection.json')))
    types=input_dir/'matsim-berlin/input/v6.4/berlin-v6.4-vehicleTypes.xml'
    matsim_inputs(root/'matsim-input',trips,nodes,links,settings,types)
    matsim_config(root/'matsim-input',root/'matsim-output',protocol)
    mapping=htc_inputs(root/'htc-input',trips,nodes,links,protocol)
    return trips,mapping,links
