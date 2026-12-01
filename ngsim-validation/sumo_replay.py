"""Run conditional NGSIM replay in real SUMO; only the observed head is controlled."""
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

from dataset import WORKSPACE


def load_traci(binary):
    sys.path.insert(0,str(WORKSPACE/'tools/sumo-conversor'))
    from audit_detector_geometry import load_traci as load
    return load(binary)


def build_network(root,physics):
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    (root/'nodes.xml').write_text('<nodes><node id="a" x="0" y="0"/><node id="b" x="100000" y="0"/></nodes>')
    (root/'edges.xml').write_text(f'<edges><edge id="e" from="a" to="b" numLanes="1" speed="{physics["speedLimitKmh"]/3.6}"/></edges>')
    with (root/'netconvert.log').open('w') as log:
        subprocess.run(['netconvert','--node-files',str(root/'nodes.xml'),'--edge-files',str(root/'edges.xml'),
            '--output-file',str(root/'network.net.xml'),'--no-turnarounds'],check=True,stdout=log,stderr=subprocess.STDOUT)


def replay(episodes,root,network,physics,sigma,seed,cpu=None,binary='sumo'):
    root=Path(root);root.mkdir(parents=True,exist_ok=False)
    routes=ET.Element('routes')
    for ei,e in enumerate(episodes):
        for index,vehicle in enumerate([dict(length=e['leader'][0]['length']),*e['followers']]):
            ET.SubElement(routes,'vType',id=f't{ei}_{index}',vClass='passenger',carFollowModel='Krauss',
                length=str(vehicle['length']),accel=str(physics['maxAcceleration']),decel=str(physics['maxDeceleration']),
                emergencyDecel='9',minGap=str(physics['minGap']),tau=str(physics['reactionTime']),
                sigma=str(sigma if index else 0),sigmaStep=str(physics['stepSeconds']),
                maxSpeed=str(physics['speedLimitKmh']/3.6 if index else 100),speedFactor='1',speedDev='0')
    ET.SubElement(routes,'route',id='route',edges='e')
    ET.ElementTree(routes).write(root/'routes.xml',encoding='utf-8',xml_declaration=True)
    command=[binary,'--net-file',str(network),'--route-files',str(root/'routes.xml'),
        '--step-length',str(physics['stepSeconds']),'--step-method.ballistic','false','--seed',str(seed),
        '--threads','1','--time-to-teleport','-1','--collision.action','warn','--no-step-log','true',
        '--duration-log.statistics','true','--statistic-output',str(root/'statistics.xml'),'--precision','12']
    if cpu is not None:command=['taskset','-c',str(cpu),*command]
    (root/'command.json').write_text(json.dumps(command,indent=2)+'\n')
    traci=load_traci(binary);label=f'ngsim-{seed}-{sigma}-{root.name}'
    samples=[];actual_parameters=[];episode_timings=[];collisions=[];previous=[]
    started=time.perf_counter();stepping_seconds=0;control_seconds=0
    with (root/'sumo.log').open('w') as log:
        traci.start(command,label=label,stdout=log)
        conn=traci.getConnection(label)
        startup=time.perf_counter()-started
        try:
            for ei,e in enumerate(episodes):
                begin=time.perf_counter()
                for ident in previous:conn.vehicle.remove(ident)
                ids=[f'episode{ei}_vehicle{index}' for index in range(len(e['followers'])+1)]
                initial=[dict(position=e['leader'][0]['position'],velocity=e['leader'][0]['velocity']),*e['followers']]
                for index,ident in enumerate(ids):
                    conn.vehicle.add(ident,'route',typeID=f't{ei}_{index}',depart='now',
                        departPos=str(10000-index*1000),departSpeed=str(initial[index]['velocity']))
                conn.simulationStep()
                if set(ids)!=set(conn.vehicle.getIDList()):raise ValueError('SUMO insertion coverage failed')
                for index,ident in enumerate(ids):
                    conn.vehicle.moveTo(ident,'e_0',initial[index]['position'])
                    conn.vehicle.setPreviousSpeed(ident,initial[index]['velocity'])
                    conn.vehicle.setLaneChangeMode(ident,0)
                    if abs(conn.vehicle.getLanePosition(ident)-initial[index]['position'])>1e-8 or abs(conn.vehicle.getSpeed(ident)-initial[index]['velocity'])>1e-8:
                        raise ValueError('SUMO initial state differs from shared input')
                    actual_parameters.append(dict(episode=e['id'],vehicle=index,accel=conn.vehicle.getAccel(ident),
                        decel=conn.vehicle.getDecel(ident),emergencyDecel=conn.vehicle.getEmergencyDecel(ident),
                        tau=conn.vehicle.getTau(ident),minGap=conn.vehicle.getMinGap(ident),sigma=conn.vehicle.getImperfection(ident),
                        speedFactor=conn.vehicle.getSpeedFactor(ident),maxSpeed=conn.vehicle.getMaxSpeed(ident)))
                    if index:
                        samples.append(dict(episode=e['id'],vehicle=e['ids'][index],tick=0,
                            position=initial[index]['position'],velocity=initial[index]['velocity'],acceleration=0.0))
                conn.vehicle.setSpeedMode(ids[0],0)
                for tick in range(1,len(e['leader'])):
                    head=e['leader'][tick-1]
                    start=time.perf_counter()
                    conn.vehicle.moveTo(ids[0],'e_0',head['position'])
                    conn.vehicle.setPreviousSpeed(ids[0],head['velocity'])
                    conn.vehicle.setSpeed(ids[0],head['velocity'])
                    control_seconds+=time.perf_counter()-start
                    start=time.perf_counter();conn.simulationStep();stepping_seconds+=time.perf_counter()-start
                    incident=conn.simulation.getCollidingVehiclesIDList()
                    if incident:collisions.append(dict(episode=e['id'],tick=tick,vehicles=list(incident)))
                    for index,ident in enumerate(ids[1:],1):
                        samples.append(dict(episode=e['id'],vehicle=e['ids'][index],tick=tick,
                            position=conn.vehicle.getLanePosition(ident),velocity=conn.vehicle.getSpeed(ident),
                            acceleration=conn.vehicle.getAcceleration(ident)))
                episode_timings.append(dict(episode=e['id'],wall_seconds=time.perf_counter()-begin,
                    unscored_setup_steps=1,followers_repositioned_after_initialization=0))
                previous=ids
        finally:
            conn.close()
    elapsed=time.perf_counter()-started
    statistics=ET.parse(root/'statistics.xml').getroot()
    receipt=dict(wall_seconds=elapsed,startup_seconds=startup,simulation_step_rpc_seconds=stepping_seconds,
        boundary_control_rpc_seconds=control_seconds,episodes=episode_timings,actual_parameters=actual_parameters,
        performance=statistics.find('performance').attrib,safety=statistics.find('safety').attrib,
        teleports=statistics.find('teleports').attrib,collisions=collisions,
        interpretation='Single-CPU conditional replay with observed head control via TraCI. RPC/setup overhead is included; not a whole-network speed benchmark.')
    (root/'samples.json').write_text(json.dumps(samples,allow_nan=False)+'\n')
    (root/'execution.json').write_text(json.dumps(receipt,indent=2,allow_nan=False)+'\n')
    return samples,receipt
