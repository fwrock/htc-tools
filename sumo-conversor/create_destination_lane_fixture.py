#!/usr/bin/env python3
"""Create bounded two-destination junction cases for route-aware lane admission."""
import argparse
import json
from pathlib import Path
import random
import subprocess


def create(output, seed, vehicles=30):
    output=Path(output);output.mkdir(parents=True,exist_ok=False)
    (output/'nodes.nod.xml').write_text('''<nodes>
      <node id="a" x="0" y="0"/><node id="b" x="120" y="0" type="priority"/>
      <node id="c" x="180" y="0" type="priority"/>
      <node id="n" x="260" y="80"/><node id="s" x="260" y="-80"/></nodes>''')
    (output/'edges.edg.xml').write_text('''<edges>
      <edge id="west" from="a" to="b" numLanes="1" speed="10"/>
      <edge id="east" from="b" to="c" numLanes="2" speed="10"/>
      <edge id="north" from="c" to="n" numLanes="1" speed="10"/>
      <edge id="south" from="c" to="s" numLanes="1" speed="10"/></edges>''')
    (output/'connections.con.xml').write_text('''<connections>
      <connection from="west" to="east" fromLane="0" toLane="0"/>
      <connection from="west" to="east" fromLane="0" toLane="1"/>
      <connection from="east" to="north" fromLane="1" toLane="0"/>
      <connection from="east" to="south" fromLane="0" toLane="0"/></connections>''')
    command=['netconvert','--node-files',str(output/'nodes.nod.xml'),'--edge-files',str(output/'edges.edg.xml'),
      '--connection-files',str(output/'connections.con.xml'),'--output-file',str(output/'network.net.xml')]
    result=subprocess.run(command,capture_output=True,text=True,check=True)
    rng=random.Random(seed);routes=[]
    for i in range(vehicles):
        # Both directions are guaranteed; the seed only determines order and departure jitter.
        target='north' if (i+seed)%2 else 'south'
        routes.append(f'<vehicle id="v{i:03d}" type="car" depart="{i*3+rng.randint(0,1)}"><route edges="west east {target}"/></vehicle>')
    (output/'demand.rou.xml').write_text('<routes><vType id="car" length="5" accel="2.6" decel="4.5" minGap="2" tau="1" sigma="0" speedFactor="1" speedDev="0"/>'+''.join(routes)+'</routes>')
    (output/'source.sumocfg').write_text('''<configuration><input><net-file value="network.net.xml"/>
      <route-files value="demand.rou.xml"/></input><time><step-length value="0.1"/></time>
      <processing><time-to-teleport value="-1"/></processing></configuration>''')
    (output/'generator.json').write_text(json.dumps({'seed':seed,'vehicles':vehicles,'netconvert_command':command,
      'netconvert_stdout':result.stdout,'netconvert_stderr':result.stderr},indent=2)+'\n')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--seed',type=int,required=True)
    create(**vars(parser.parse_args()))
