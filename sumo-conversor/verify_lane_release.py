#!/usr/bin/env python3
"""Execute the v10 paired operational gate before the full Berlin development rerun."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys

from compare_outputs import event_records,input_files
from run_reference import sha256
from run_experiment import reporting_configuration

HERE=Path(__file__).resolve().parent
WORKSPACE=HERE.parents[1]
PROTOCOL=WORKSPACE/'htc-scenarios/scripts/scenario/native_traffic_controls_protocol_v10.json'

def write(path,value):path.write_text(json.dumps(value,indent=2,allow_nan=False)+'\n')

def verify(root,jar):
    root=root.resolve();root.mkdir(parents=True,exist_ok=False)
    protocol=json.loads(PROTOCOL.read_text());shutil.copy2(PROTOCOL,root/'protocol.json');shutil.copy2(jar,root/'engine.jar')
    jar=root/'engine.jar';commands=[];results=[]
    def run(label,args,allowed=(0,)):
        argv=[str(a) for a in args];commands.append(dict(stage=label,argv=argv));write(root/'commands.json',commands)
        write(root/'status.json',dict(state='running',stage=label));print(label,flush=True)
        with (root/f'{label}.log').open('w') as log:result=subprocess.run(argv,cwd=WORKSPACE,stdout=log,stderr=subprocess.STDOUT)
        if result.returncode not in allowed:raise RuntimeError(f'{label} failed: {result.returncode}; see {root/f"{label}.log"}')
    def htc(tag,scenario,port):
        output=root/tag
        conf=root/f'{tag}.conf'
        conf.write_text(reporting_configuration(dict(compression='zstd',zstd_level=3,batch_size=2000,row_group_size_mb=8),output/'reports').replace('micro-update-report-every=0','micro-update-report-every=1'))
        run(tag,[sys.executable,WORKSPACE/'htc-scenarios/scripts/scenario/run_cluster_validation.py',
            '--jar',jar,'--simulation',scenario/'simulation.json','--output',output,'--nodes','1','--base-port',port,
            '--timeout','240','--measure','--extra-config',conf])
        outcome=json.loads((output/'result.json').read_text())
        if not outcome['engineCompleted'] or any(outcome['engineErrors']) or outcome['measurement']['error'] is not None:raise ValueError('Native engine or measurement failed')
        # Parse incrementally retained monitoring output as an end-to-end monitor check.
        metrics=json.loads((output/'prometheus-samples.json').read_text())
        if not metrics:raise ValueError('No runtime metrics retained')
        return output
    def observations(output,scenario):
        cars={};links={}
        for glob,dest in [('cars_*.json',cars),('links_*.json',links)]:
            for p in (scenario/'data').glob(glob):
                for a in json.loads(p.read_text()):dest[str(a['id'])]=a['data']['content']
        files,fmt=input_files(output/'reports','auto');normalized=[];entries=0;updates=0
        fields={'min_gap':'microMinGap','reaction_time':'microReactionTime','speed_factor':'microSpeedFactor',
                'driver_sigma':'microSigma','driver_random_seed':'microRandomSeed'}
        for row in event_records(files,fmt,parquet_event_types={'enter_micro_link','micro_update'}):
            d=json.loads(row['data']) if isinstance(row['data'],str) else row['data'];car=cars[str(d['car_id'])]
            if row['event_type']=='enter_micro_link':
                entries+=1
                for key,source in fields.items():
                    if not math.isclose(d[key],car[source],abs_tol=1e-9,rel_tol=0):raise ValueError(f'Driver setting mismatch: {key}')
                for key in ('strategic','cooperative','speedGain','keepRight'):
                    report={'speedGain':'speed_gain','keepRight':'keep_right'}.get(key,key)
                    if d[f'lc2013_{report}']!=car['microLc2013'][key]:raise ValueError('LC2013 parameter mismatch')
            else:
                updates+=1;link=links[str(d['link_id'])]
                cap=min(car['microMaxSpeed'],car['microSpeedFactor']*min(link['speedLimit']/3.6,car['microDesiredMaxSpeed']))
                if not -.00000001<=d['velocity']<=cap+1e-8:raise ValueError('Driver speed cap violated')
                normalized.append([str(d['car_id']),str(d['link_id']),d['tick'],d['position'],d['velocity'],d['acceleration'],d['lane']])
        if not entries or not updates:raise ValueError('Missing native entry/physics observations')
        normalized.sort();return normalized,entries,updates
    for index,seed in enumerate(protocol['reservedSeeds']):
        base=root/f'case-{seed}';scenario=base/'paired';tag=f'seed-{seed}'
        run(tag+'-generate',[sys.executable,HERE/'create_control_fixture.py','--output',base,'--seed',seed,'--tick-duration','.1',
            '--short-approach','--crowded-departures','--heterogeneous-vehicles','--variable-speeds','--stochastic-drivers','--lane-changing','lc2013'])
        demand=scenario/'sumo/selected.rou.xml';initial=sha256(demand)
        run(tag+'-sumo',[sys.executable,HERE/'run_reference.py','--scenario',scenario])
        run(tag+'-factors',[sys.executable,HERE/'resolve_speed_factors.py','--scenario',scenario])
        run(tag+'-geometry',[sys.executable,HERE/'audit_detector_geometry.py','--scenario',scenario,'--output',base/'geometry.json'])
        output=htc(tag+'-htc',scenario,24800+index*100)
        run(tag+'-route',[sys.executable,HERE/'audit_import.py','--scenario',scenario,'--htc',output/'reports','--output',base/'route.json'])
        run(tag+'-control',[sys.executable,HERE/'audit_traffic_controls.py','--scenario',scenario,'--htc',output/'reports','--output',base/'control.json'])
        run(tag+'-comparison',[sys.executable,HERE/'compare_outputs.py','--scenario',scenario,'--sumo',scenario/'sumo/tripinfo.xml',
            '--htc',output/'reports','--output',base/'report','--route-audit',base/'route.json','--traffic-control-audit',base/'control.json',
            '--detector-geometry-audit',base/'geometry.json','--note','Fresh bounded v10 lane-release operational case. No SUMO trajectory or empirical equivalence claim.'])
        comparison=json.loads((base/'report/comparison.json').read_text());control=json.loads((base/'control.json').read_text());source=json.loads((scenario/'sumo/reference_run.json').read_text())['results']
        checks=dict(all_60_complete=comparison['paired_completed_vehicles']==60,
            no_source_collisions_or_teleports=all(int(source['final_summary_step'][k])==0 for k in ('collisions','teleports')),
            route=json.loads((base/'route.json').read_text())['passed'],control=control['passed'],geometry=json.loads((base/'geometry.json').read_text())['passed'],
            strategic_changes=control['lane_change_reasons'].get('strategic',0)>=1,queued_entries=control['queued_micro_entries']>=1,
            actuated_extensions=control['actuated_intervals_extended_beyond_minimum']>=1,source_demand_unchanged=initial==sha256(demand))
        normal,entries,updates=observations(output,scenario)
        checks['driver_parameters_and_speed_caps']=True
        if index==0:
            repeated=htc(tag+'-repeat',scenario,25000)
            again,_,_=observations(repeated,scenario);checks['exact_replay']=normal==again
        if not all(checks.values()):raise ValueError(f'Operational checks failed: {checks}')
        results.append(dict(seed=seed,passed=True,checks=checks,entries_checked=entries,updates_checked=updates,
            normalized_trajectory_sha256=hashlib.sha256(json.dumps(normal,separators=(',',':')).encode()).hexdigest()))
    receipt=dict(passed=True,protocol_sha256=sha256(PROTOCOL),engine_sha256=sha256(jar),cases=results)
    write(root/'acceptance.json',receipt);write(root/'status.json',dict(state='passed',receipt=str(root/'acceptance.json')))
    print(json.dumps(receipt,indent=2),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);parser.add_argument('--jar',type=Path,required=True)
    args=parser.parse_args()
    try:verify(args.output,args.jar)
    except Exception as error:
        if args.output.exists():write(args.output/'status.json',dict(state='failed',error=str(error)))
        raise
