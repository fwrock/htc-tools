#!/usr/bin/env python3
"""Compare instantiated native detector positions with SUMO's actual automatic loops."""
import argparse
from collections import defaultdict
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from run_reference import sha256


def load_traci(binary):
    if importlib.util.find_spec('traci') is None:
        executable = Path(shutil.which(binary) or binary).resolve()
        candidates = [executable.parent.parent/'tools',Path('/usr/share/sumo/tools')]
        if os.environ.get('SUMO_HOME'):
            candidates.insert(0,Path(os.environ['SUMO_HOME'])/'tools')
        for path in candidates:
            if (path/'traci/__init__.py').is_file():
                sys.path.insert(0,str(path));break
    import traci
    return traci


def inspect_geometry(scenario,binary='sumo'):
    scenario=Path(scenario).resolve()
    expected=json.loads((scenario/'detector_map.json').read_text())
    native={}
    for path in (scenario/'data').glob('links_*.json'):
        for actor in json.loads(path.read_text()):
            for detector in actor['data']['content'].get('detectors',[]):
                native.setdefault(str(detector['id']),[]).append(dict(link=actor['id'],**detector))
    cfg=scenario/'sumo/reference.sumocfg'
    source=ET.parse(cfg).getroot()
    traci=load_traci(binary)
    with tempfile.TemporaryDirectory(prefix='htc-detector-audit-') as tmp:
        tmp=Path(tmp)
        command=[binary,'-c',str(cfg),'--begin','0','--end','0.1','--no-step-log','true',
            '--tripinfo-output',str(tmp/'tripinfo.xml'),'--summary-output',str(tmp/'summary.xml')]
        if source.find('output/fcd-output') is not None:
            command+=['--fcd-output',str(tmp/'fcd.xml')]
        with (tmp/'sumo.log').open('w') as log:
            traci.start(command,label='htc-detector-geometry',stdout=log)
            connection=traci.getConnection('htc-detector-geometry')
            try:
                actual={ident:dict(lane=connection.inductionloop.getLaneID(ident),
                    position=connection.inductionloop.getPosition(ident))
                    for ident in connection.inductionloop.getIDList()}
            finally:
                connection.close()
        log_text=(tmp/'sumo.log').read_text()
    groups=defaultdict(list)
    for key,item in expected.items():
        if item['imported']:
            groups[(item['source_controller'],item['source_program'])].append((key,item))
    mismatches=[];matched=0
    for (controller,program),items in groups.items():
        prefix=f'{controller}_{program}_'
        available=[(key,value) for key,value in actual.items() if key.startswith(prefix)]
        for ident,item in items:
            detector=native.get(ident)
            candidates=[(i,value) for i,(_,value) in enumerate(available)
                if value['lane']==item['source_placement_lane'] and abs(value['position']-item['source_position'])<=1e-6]
            declared=item.get('native_placements',[])
            coordinates=lambda entry:(int(entry.get('link',entry.get('linkId'))),entry['laneId'],round(entry['positionMeters'],6))
            correct_native=detector is not None and sorted(map(coordinates,detector))==sorted(map(coordinates,declared))
            if not correct_native or not candidates:
                mismatches.append(dict(detector=ident,expected=item,native=detector,
                    sumo_candidates=[value for _,value in available]))
            else:
                available.pop(candidates[0][0]);matched+=1
    digest=sha256(cfg)
    native_hashes={str(path.relative_to(scenario)):sha256(path)
        for path in [scenario/'detector_map.json',*sorted((scenario/'data').glob('links_*.json'))]}
    result=dict(passed=not mismatches and matched==len(native),native_detectors=len(native),
        matched_detectors=matched,sumo_detectors=len(actual),native_detector_placements=sum(map(len,native.values())),
        omitted_detectors=sum(not item['imported'] for item in expected.values()),
        upstream_native_detectors=sum(item['imported'] and len(item['source_path'])>1 for item in expected.values()),
        mismatches=mismatches,reference_config=str(cfg),reference_config_sha256=digest,native_input_sha256=native_hashes,
        sumo_version=subprocess.run([binary,'--version'],check=True,capture_output=True,text=True).stdout.splitlines()[0],
        interpretation='Checks instantiated native sensor geometry against live SUMO induction-loop positions; controller algorithms and excluded-lane sensors remain outside this check.')
    return result,log_text


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--sumo-binary',default='sumo')
    args=parser.parse_args()
    if args.output.exists():parser.error('Output must not already exist')
    result,log=inspect_geometry(args.scenario,args.sumo_binary)
    args.output.write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
    args.output.with_suffix('.log').write_text(log)
    print(json.dumps({k:v for k,v in result.items() if k!='mismatches'},indent=2))
    return 0 if result['passed'] else 1


if __name__=='__main__':
    raise SystemExit(main())
