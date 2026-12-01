#!/usr/bin/env python3
"""Create a fresh bounded actuated/required-lane fixture for both simulators."""
import argparse
import json
from pathlib import Path
import random
import subprocess
import xml.etree.ElementTree as ET

from convert_sumo import main as convert


def create(output, seed, tick_duration=1.0, short_approach=False, crowded_departures=False,
           heterogeneous_vehicles=False, variable_speeds=False, stochastic_drivers=False, lane_changing='mobil'):
    if variable_speeds and not heterogeneous_vehicles:
        raise ValueError('Variable speeds require heterogeneous vehicles')
    output = Path(output).resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError('Fixture output must be empty')
    source = output / 'source'
    source.mkdir(parents=True)
    nodes = '''<nodes>
      <node id="q" x="-400" y="0"/><node id="a" x="-200" y="0"/>
      <node id="j" x="0" y="0" type="traffic_light"/>
      <node id="b" x="200" y="0"/><node id="n" x="0" y="200"/>
      <node id="s" x="0" y="-200"/></nodes>'''
    if short_approach:
        nodes=nodes.replace('id="a" x="-200"','id="a" x="-18"')
    (source/'nodes.xml').write_text(nodes)
    (source / 'edges.xml').write_text('''<edges>
      <edge id="up" from="q" to="a" numLanes="1" speed="10"/>
      <edge id="west" from="a" to="j" numLanes="2" speed="10"/>
      <edge id="east" from="j" to="b" numLanes="1" speed="10"/>
      <edge id="north" from="n" to="j" numLanes="1" speed="10"/>
      <edge id="south" from="j" to="s" numLanes="1" speed="10"/></edges>''')
    (source / 'connections.xml').write_text('''<connections>
      <connection from="up" to="west" fromLane="0" toLane="0"/>
      <connection from="west" to="east" fromLane="1" toLane="0"/>
      <connection from="west" to="south" fromLane="0" toLane="0"/>
      <connection from="north" to="south" fromLane="0" toLane="0"/></connections>''')
    command = ['netconvert','--node-files',str(source/'nodes.xml'),'--edge-files',str(source/'edges.xml'),
               '--connection-files',str(source/'connections.xml'),'--output-file',str(source/'network.net.xml'),
               '--tls.default-type','actuated','--no-turnarounds']
    completed = subprocess.run(command,check=True,capture_output=True,text=True)
    (source / 'netconvert.log').write_text(completed.stdout+completed.stderr)
    tree = ET.parse(source/'network.net.xml')
    root = tree.getroot()
    controller = root.find('tlLogic')
    controlled = [c for c in root.findall('connection') if c.get('tl') == controller.get('id')]
    count = max(int(c.get('linkIndex')) for c in controlled)+1
    west = ['r']*count
    north = ['r']*count
    for connection in controlled:
        (west if connection.get('from') == 'west' else north)[int(connection.get('linkIndex'))] = 'G'
    for child in list(controller):
        controller.remove(child)
    controller.set('offset','0')
    for state in (west,north):
        ET.SubElement(controller,'phase',duration='12',minDur='3',maxDur='12',state=''.join(state))
        ET.SubElement(controller,'phase',duration='2',state=''.join('y' if c == 'G' else c for c in state))
    tree.write(source/'network.net.xml',encoding='utf-8',xml_declaration=True)
    rng = random.Random(seed)
    demand = ET.Element('routes')
    ET.SubElement(demand,'vType',id='car',length='5',accel='2.6',decel='4.5',sigma='0',speedFactor='1',speedDev='0',minGap='2',tau='1')
    if heterogeneous_vehicles:
        for ident,gap,tau,speed in (('limited','3','1.2','7'),('cautious','4','1.8','9')):
            ET.SubElement(demand,'vType',id=ident,length='5',accel='2.6',decel='4.5',sigma='0',
                          speedFactor='1',speedDev='0',minGap=gap,tau=tau,maxSpeed=speed)
    if variable_speeds:
        for vehicle_type in demand.findall('vType'):
            ident=vehicle_type.get('id')
            vehicle_type.set('speedFactor',{'car':'normc(1,0.15,0.7,1.3)','limited':'0.85','cautious':'1.15'}[ident])
            vehicle_type.set('speedDev','0.15' if ident=='car' else '0')
            if ident=='cautious':
                vehicle_type.set('desiredMaxSpeed','6')
    if stochastic_drivers:
        if not heterogeneous_vehicles:
            raise ValueError('Stochastic driver fixture requires heterogeneous vehicles')
        for vehicle_type in demand.findall('vType'):
            vehicle_type.set('sigma',{'car':'0.5','limited':'0','cautious':'1'}[vehicle_type.get('id')])
    records = []
    for i in range(40):
        records.append((5*(i//2 if crowded_departures else i)+rng.randrange(2),f'w{i:03}', 'up west east'))
    for i in range(20):
        records.append((10*(i//2 if crowded_departures else i)+rng.randrange(2),f'n{i:03}', 'north south'))
    for depart,ident,route in sorted(records):
        vehicle_type = ('car','limited','cautious')[int(ident[1:]) % 3] if heterogeneous_vehicles else 'car'
        vehicle = ET.SubElement(demand,'vehicle',id=ident,type=vehicle_type,depart=str(depart),departLane='0',departSpeed='0')
        ET.SubElement(vehicle,'route',edges=route)
    ET.ElementTree(demand).write(source/'demand.rou.xml',encoding='utf-8',xml_declaration=True)
    (source/'reference.sumocfg').write_text(f'''<configuration><input><net-file value="network.net.xml"/>
      <route-files value="demand.rou.xml"/></input><time><step-length value="0.1"/></time>
      <random_number><seed value="{seed}"/></random_number><processing><time-to-teleport value="-1"/></processing></configuration>''')
    (output/'fixture.json').write_text(json.dumps(dict(seed=seed,expected_vehicles=60,
        tick_duration=tick_duration,short_approach=short_approach,crowded_departures=crowded_departures,
        heterogeneous_vehicles=heterogeneous_vehicles,
        variable_speeds=variable_speeds,
        stochastic_drivers=stochastic_drivers,
        lane_changing=lane_changing,
        design='The up-to-west connector enters lane 0; continuing east requires west lane 1. Both approaches use gap-actuated control.',
        acceptance='Both complete all vehicles; route and native-control audits pass; strategic changes and demand extensions are observed. No equality of trajectories or travel-time threshold is asserted.'),indent=2)+'\n')
    convert(['--sumocfg',str(source/'reference.sumocfg'),'--output',str(output/'paired'),
             '--end','210','--duration','600','--seed',str(seed),'--sumo-step','0.1','--lane-changing',lane_changing,
             '--tick-duration',str(tick_duration),'--name',f'Native traffic controls fixture seed {seed}'] +
            (['--speed-factors','reference'] if variable_speeds else []) +
            (['--driver-randomness','source'] if stochastic_drivers else []))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--seed',required=True,type=int)
    parser.add_argument('--tick-duration',type=float,default=1.0)
    parser.add_argument('--short-approach',action='store_true')
    parser.add_argument('--crowded-departures',action='store_true')
    parser.add_argument('--heterogeneous-vehicles',action='store_true')
    parser.add_argument('--variable-speeds',action='store_true')
    parser.add_argument('--stochastic-drivers',action='store_true')
    parser.add_argument('--lane-changing',choices=('mobil','lc2013','disabled'),default='mobil')
    args = parser.parse_args()
    create(args.output,args.seed,args.tick_duration,args.short_approach,args.crowded_departures,args.heterogeneous_vehicles,args.variable_speeds,args.stochastic_drivers,args.lane_changing)
