#!/usr/bin/env python3
"""Run predeclared MESO flow/storage cases in the real HTC and pinned MATSim engines."""
import argparse,json,math,shutil,subprocess,sys
from collections import defaultdict
from pathlib import Path

from prepare import WORKSPACE,htc_inputs,matsim_inputs,matsim_config,sha,write
from measure import matsim,htc,compare
sys.path.insert(0,str(WORKSPACE/'tools/sumo-conversor'))
from run_experiment import reporting_configuration
from compare_outputs import event_records,input_files

HERE=Path(__file__).resolve().parent


def run(jar,output,protocol=None):
    output=output.resolve();output.mkdir(parents=True,exist_ok=False)
    protocol_path=Path(protocol).resolve() if protocol else HERE/'protocols/native-meso-flow-storage-v1.json'
    protocol=json.loads(protocol_path.read_text());write(output/'protocol.json',protocol)
    binaries=output/'executables';binaries.mkdir()
    shutil.copyfile(jar,binaries/'htc.jar')
    shutil.copyfile(HERE/'runner/target/matsim-fixed-route-runner-1.0.jar',binaries/'runner.jar')
    shutil.copytree(HERE/'runner/target/lib',binaries/'lib')
    write(output/'provenance.json',dict(protocol_sha256=sha(protocol_path),htc_sha256=sha(binaries/'htc.jar'),
        sources={str(p.relative_to(WORKSPACE)):sha(p) for p in [Path(__file__),HERE/'prepare.py',HERE/'measure.py']},
        jars={str(p.relative_to(output)):sha(p) for p in binaries.rglob('*.jar')}))
    cases=[]
    for seed in protocol['reservedSeeds']:
        for case in protocol['cases']:
            name=f"{case['name']}-{seed}";root=output/name;root.mkdir();print(name,flush=True)
            config=dict(seed=seed,horizon_seconds=case['horizonSeconds'],capacity_factor=1,storage_factor=1,
                origin_link_position='end',native_capacity_model='separate',effective_cell_size_m=7.5,processors=2)
            trips=[dict(id=f'trip{i:04d}',source_person=f'person{i:04d}',source_plan_element=1,
                depart=100,roads=['a','b','c']) for i in range(case['vehicles'])]
            nodes={str(i):dict(id=str(i),x=str(390000+i*500),y='5820000') for i in range(4)}
            lengths=[100,case['middleLengthMeters'],case.get('destinationLengthMeters',100)]
            flows=[case['originFlowVehiclesPerHour'],case['otherFlowVehiclesPerHour'],case.get('destinationFlowVehiclesPerHour',case['otherFlowVehiclesPerHour'])]
            links={edge:dict(id=edge,**{'from':str(i),'to':str(i+1)},length=str(lengths[i]),
                capacity=str(flows[i]),freespeed='10',permlanes='1',modes='car') for i,edge in enumerate(['a','b','c'])}
            settings=dict(capperiod='01:00:00',effectivecellsize='7.5',effectivelanewidth='3.75')
            vehicle_types=HERE/'input/matsim-berlin/input/v6.4/berlin-v6.4-vehicleTypes.xml'
            matsim_inputs(root/'matsim-input',trips,nodes,links,settings,vehicle_types)
            matsim_config(root/'matsim-input',root/'matsim-output',config)
            mapping=htc_inputs(root/'htc-input',trips,nodes,links,config)
            write(root/'selection.json',dict(trips=trips));write(root/'protocol.json',config)
            native=root/'htc-process';conf=root/'reporting.conf'
            conf.write_text(reporting_configuration(dict(compression='zstd',zstd_level=3,batch_size=2000,row_group_size_mb=8),native/'reports'))
            commands=[('matsim',['java','-XX:ActiveProcessorCount=2','-Xmx2g','-cp',str(binaries/'runner.jar')+':'+str(binaries/'lib/*'),
                'org.interscity.validation.FixedRouteRunner',str(root/'matsim-input/config.xml')]),
                ('htc',[sys.executable,str(WORKSPACE/'htc-scenarios/scripts/scenario/run_cluster_validation.py'),
                '--jar',str(binaries/'htc.jar'),'--simulation',str(root/'htc-input/simulation.json'),'--output',str(native),
                '--base-port','26200','--nodes','1','--timeout','180','--measure','--extra-config',str(conf)])]
            write(root/'commands.json',dict(commands))
            for engine,argv in commands:
                with (root/f'{engine}.log').open('w') as log:
                    subprocess.run(argv,cwd=WORKSPACE,stdout=log,stderr=subprocess.STDOUT,check=True)
            reference=matsim(root/'matsim-output/output_events.xml.gz',trips,{k:float(v['length']) for k,v in links.items()})
            id_map=json.loads((root/'htc-input/id-map.json').read_text())
            candidate=htc(native/'reports',trips,mapping,id_map)
            comparison,rows,_=compare(trips,reference,candidate)
            write(root/'comparison.json',comparison);write(root/'trips.json',rows)
            if not comparison['route_alignment_passed']:raise ValueError(f'{name}: route/distance audit failed')
            censored=case['name']=='horizon'
            if not censored and comparison['paired_complete']!=case['vehicles']:raise ValueError(f'{name}: incomplete trips')
            if case['name']=='origin-flow':
                for side in ['matsim','htc']:
                    if not any((r[side+'_entry_delay_s'] or 0)>0 for r in rows):raise ValueError(f'{name}: no measured origin delay in {side}')
            if censored and comparison['counts']['HTC MESO']['not_departed']!=case['vehicles']-1:
                raise ValueError(f'{name}: missing queued-origin horizon records')
            # Audit actual Link commits, rather than inferring occupancy from same-tick Car report order.
            files,fmt=input_files(native/'reports','auto');debits=defaultdict(list);peak=0;destination_releases=0
            for event in event_records(files,fmt,parquet_event_types={'meso_capacity_admitted','meso_capacity_released'}):
                data=event['data'];data=json.loads(data) if isinstance(data,str) else data
                if not 0<=data['physical_occupancy']<=data['storage_vehicles']:raise ValueError(f'{name}: storage overflow')
                peak=max(peak,data['physical_occupancy'])
                if data['flow_debit']:debits[data['link_id']].append(data['tick'])
                if protocol.get('destination_arrival_unmetered',False) and event['event_type']=='meso_capacity_released' and data['link_id']==id_map['links']['c']:
                    if not data.get('destination_arrival') or data['flow_debit']:raise ValueError(f'{name}: destination used through-flow credit')
                    destination_releases+=1
            for link,ticks in debits.items():
                source=next(k for k,v in id_map['links'].items() if v==link);rate=float(links[source]['capacity'])/3600
                for tick in set(ticks):
                    for end in set(ticks):
                        if end<tick:continue
                        if sum(tick<=x<=end for x in ticks)>math.ceil(rate*(end-tick+1)-1e-9):
                            raise ValueError(f'{name}: flow budget exceeded')
            if protocol.get('destination_arrival_unmetered',False) and not censored and destination_releases!=case['vehicles']:
                raise ValueError(f'{name}: missing destination-release accounting')
            if case['name']=='destination-arrival' and protocol.get('destination_oracle','throughput-envelope')=='throughput-envelope':
                for side in ['matsim','htc']:
                    arrivals=[r[side+'_arrival'] for r in rows]
                    metered_limit=math.ceil(float(links['c']['capacity'])/3600*(max(arrivals)-min(arrivals)+1)-1e-9)
                    if len(arrivals)<=metered_limit:raise ValueError(f'{name}: {side} still fits the terminal discharge envelope')
            terminal_waits=[]
            if protocol.get('destination_oracle')=='ready-time' and not censored:
                ready={};c_id=id_map['links']['c']
                for event in event_records(files,fmt,parquet_event_types={'enter_link','leave_link'}):
                    data=event['data'];data=json.loads(data) if isinstance(data,str) else data
                    if data['link_id']!=c_id:continue
                    if event['event_type']=='enter_link':ready[str(data['car_id'])]=data['tick']+math.ceil(data['travel_time'])
                    else:terminal_waits.append(data['tick']-ready[str(data['car_id'])])
                if len(terminal_waits)!=case['vehicles'] or any(t!=0 for t in terminal_waits):
                    raise ValueError(f'{name}: destination waited after completing physical travel')
                max_reference_time=math.ceil(float(links['c']['length'])/float(links['c']['freespeed']))+1
                for trip in reference.values():
                    for interval in trip['intervals']:
                        if interval['link']=='c' and interval['duration']>max_reference_time:
                            raise ValueError(f'{name}: reference destination exceeded its free-travel scheduling bound')
            outcome=dict(name=name,passed=True,destination_releases_checked=destination_releases,terminal_wait_max_seconds=max(terminal_waits) if terminal_waits else None,counts=comparison['counts'],paired_complete=comparison['paired_complete'],
                route_alignment_passed=True,peak_physical_occupancy=peak,storage_budget_passed=True,flow_budget_passed=True,
                departure_delay=comparison['metrics']['entry_delay_s'])
            cases.append(outcome);write(output/'acceptance.json',dict(passed=False,state='running',cases=cases))
    result=dict(passed=True,state='complete',protocol=protocol['id'],engine_sha256=sha(binaries/'htc.jar'),cases=cases,
        interpretation=protocol['interpretation'])
    write(output/'acceptance.json',result);print(json.dumps(result,indent=2),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--jar',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--protocol',type=Path)
    args=parser.parse_args();existed=args.output.exists()
    try:run(**vars(args))
    except Exception as error:
        if not existed and args.output.is_dir():
            receipt=args.output/'acceptance.json'
            result=json.loads(receipt.read_text()) if receipt.exists() else {}
            result.update(passed=False,state='failed',error=str(error));write(receipt,result)
        raise
