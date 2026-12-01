#!/usr/bin/env python3
"""Counterbalanced same-build reporting experiment on a saved Berlin case."""
import argparse
from collections import Counter
import gzip
import hashlib
import html
import json
import os
import re
from pathlib import Path
import statistics
import subprocess
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import pyarrow.parquet as pq
from prepare import WORKSPACE
from measure import htc, compare
from report_pdf import export_pdf
sys.path.insert(0, str(WORKSPACE/'tools/sumo-conversor'))
from compare_outputs import input_files, event_records
from run_experiment import reporting_configuration


def audit_report_counts(counts, mapping, observed):
    """Audit input-determined records and sampled emitted counts, not conditional decisions."""
    roads=sum(len(v['htc_roads']) for v in mapping)
    expected={'enter_link':roads,'leave_link':roads,'sumo_tripinfo':len(mapping)}
    if all(v.get('htc_origin_road') is not None for v in mapping):
        expected.update(meso_origin_admitted=len(mapping),meso_origin_left=len(mapping),
                        meso_capacity_admitted=roads+len(mapping),meso_capacity_released=roads+len(mapping))
    for label,count in expected.items():
        if counts.get(label,0)!=count:raise ValueError('Input-determined report count changed: '+label)
    for label,count in observed.items():
        if label not in {'interaction','finish','spontaneous','destruct'} and counts.get(label,0)<count:
            raise ValueError('Fewer persisted records than observed emissions: '+label)
    return expected


def observed_emissions(path):
    maxima={}
    for sample in json.loads(path.read_text()):
        for line in sample['text'].splitlines():
            if line.startswith('htc_events_processed_total{'):
                label=re.search(r'event_type="([^"\\]*)"',line)
                if label:
                    value=float(line.rsplit(None,1)[1]);name=label[1]
                    maxima[name]=max(maxima.get(name,0),value)
    return maxima


def run(args):
    case, jar, output = args.case.resolve(), args.jar.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=getattr(args,"resume",False))
    original = hashlib.sha256(jar.read_bytes()).hexdigest()
    selection = json.loads((case/'selection.json').read_text())
    mapping = json.loads((case/'htc-input/vehicle-map.json').read_text())
    idmap = json.loads((case/'htc-input/id-map.json').read_text())
    with gzip.open(case/'report/trajectories.json.gz', 'rt') as stream:
        reference = json.load(stream)['MATSim']
    variants = {
        'baseline': dict(batch=1, scrape=.25, encoding='json', compression='zstd', writers=1),
        'scrape': dict(batch=1, scrape=2, encoding='json', compression='zstd', writers=1),
        'batched': dict(batch=128, scrape=2, encoding='json', compression='zstd', writers=1),
        'typed': dict(batch=128, scrape=2, encoding='typed-capacity-v1', compression='zstd', writers=1),
        'snappy': dict(batch=128, scrape=2, encoding='typed-capacity-v1', compression='snappy', writers=1),
        'two-writers': dict(batch=128, scrape=2, encoding='typed-capacity-v1', compression='zstd', writers=2),
    }
    names = args.variants.split(',')
    if set(names)-variants.keys(): raise ValueError('Unknown reporting variant')
    record = dict(jar=str(jar), jarSha256=original, case=str(case), cpuIds=args.cpu_ids,
                  javaVersion=subprocess.run(['java','-version'], capture_output=True, text=True, check=True).stderr,
                  selected=len(selection['trips']), variants=variants, attempts=[],
                  sources={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in [Path(__file__), WORKSPACE/'htc-scenarios/scripts/scenario/benchmark_metrics.py', WORKSPACE/'htc-scenarios/scripts/scenario/run_cluster_validation.py']},
                  inputs={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in [case/'selection.json',case/'htc-input/simulation.json']},
                  limitations=['Local diagnostic repeats; do not generalize to city-scale speedups.',
                               'No simulation input or traffic parameter changes between variants.'])
    if getattr(args,'resume',False):
        record=json.loads((output/'results.json').read_text())
        if record['jarSha256']!=original or record['case']!=str(case):raise ValueError('Resume changed executable or input case')
        record.setdefault('validationRevisions',[]).append(dict(
            scriptSha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            reason='Replace cross-run equality of conditional queue decisions with input-derived traversal counts and per-run observed emission reconciliation. Original failed guard outputs retained.'))
    def save(): (output/'results.json').write_text(json.dumps(record, indent=2)+'\n')
    save()
    for repeat in range(args.repetitions):
        for name in names if repeat % 2 == 0 else reversed(names):
            variant = variants[name]; label=f'{repeat+1}-{name}'; directory=output/label
            if any(a['label']==label for a in record['attempts']):continue
            config = reporting_configuration(dict(compression=variant['compression'],zstd_level=3,batch_size=2000,row_group_size_mb=8),directory/'reports')
            config += f'\nhtc.time-manager.conservative-transport="direct"\nhtc.report-manager.delivery-batch-size={variant["batch"]}\nhtc.report-manager.parquet.payload-encoding="{variant["encoding"]}"\n'
            config += f'htc.report-manager.parquet.number-of-instances={variant["writers"]}\nhtc.report-manager.parquet.number-of-instances-per-node={variant["writers"]}\n'
            conf=output/(label+'.conf')
            if conf.exists() and conf.read_text()!=config:raise ValueError('Resume changed reporting configuration')
            conf.write_text(config)
            command=[sys.executable,str(WORKSPACE/'htc-scenarios/scripts/scenario/run_cluster_validation.py'),
                     '--jar',str(jar),'--simulation',str(case/'htc-input/simulation.json'),'--output',str(directory),
                     '--base-port',str(29200+len(record['attempts'])*40),'--nodes','1','--timeout','300','--measure',
                     '--cpu-ids',args.cpu_ids,'--metrics-interval',str(variant['scrape']),'--extra-config',str(conf)]
            print('RUN',label,flush=True)
            env=dict(os.environ,HTC_CONSERVATIVE_TRANSPORT='direct')
            if not (directory/'result.json').exists():
                with (output/(label+'.log')).open('w') as stream:
                    subprocess.run(command,env=env,cwd=WORKSPACE,stdout=stream,stderr=subprocess.STDOUT,check=True)
            engine=json.loads((directory/'result.json').read_text())
            if not engine['engineCompleted'] or engine['runtimeFailed'] or any(engine['engineErrors']):raise ValueError('Engine did not complete cleanly')
            candidate=htc(directory/'reports',selection['trips'],mapping,idmap)
            outcome,_,_=compare(selection['trips'],reference,candidate)
            if outcome['paired_complete']!=len(mapping) or not outcome['route_alignment_passed'] or outcome['metrics']['distance_m']['mae']!=0:
                raise ValueError('Trip, route or distance audit failed: '+label)
            files,fmt=input_files(directory/'reports','auto'); timings={}; snapshots=arrivals=typed=0
            for row in event_records(files,fmt,parquet_event_types={'execution_timing_summary','meso_capacity_admitted','meso_capacity_released'}):
                data=json.loads(row['data']) if isinstance(row['data'],str) else row['data']
                if row['event_type']=='execution_timing_summary': timings[data['operation']]=data
                else:
                    snapshots+=1
                    if not 0<=data['physical_occupancy']<=data['storage_vehicles']:raise ValueError('Storage limit violated')
                    if row['event_type']=='meso_capacity_released' and data['destination_arrival']:
                        arrivals+=1
                        if data['flow_debit']:raise ValueError('Destination arrival consumed flow credit')
            if arrivals!=len(mapping):raise ValueError('Missing destination arrival audits')
            counts=Counter()
            for file in files:
                table=pq.read_table(file,columns=['event_type','capacity_data_v1'])
                counts.update(table.column('event_type').to_pylist())
                typed+=len(table)-table.column('capacity_data_v1').null_count
            attempt=dict(label=label,variant=name,repeat=repeat+1,command=command,configSha256=hashlib.sha256(conf.read_bytes()).hexdigest(),
                         measurement=engine['measurement'],outcomes=outcome,timings=timings,reportCounts=dict(counts),
                         capacitySnapshots=snapshots,destinationArrivals=arrivals,typedRows=typed,
                         bytes=sum(p.stat().st_size for p in files))
            emissions=observed_emissions(directory/'prometheus-samples.json')
            attempt['inputDerivedReportCounts']=audit_report_counts(counts,mapping,emissions)
            attempt['observedEmissionMaxima']={k:v for k,v in emissions.items() if k in counts}
            attempt['emissionSamplesAreExactTerminalTotals']=False
            if record['attempts']:
                previous=record['attempts'][0]['reportCounts']
                attempt['reportCountDifferencesFromFirst']={k:[previous.get(k,0),counts.get(k,0)] for k in set(previous)|set(counts) if previous.get(k,0)!=counts.get(k,0)}
            record['attempts'].append(attempt);save()
            print('PASS',label,'loop',timings['simulation_loop']['total_seconds'],'typed',typed,flush=True)
    record['executableUnchanged']=hashlib.sha256(jar.read_bytes()).hexdigest()==original
    record['summary']={name:dict(loopMedianSeconds=statistics.median(a['timings']['simulation_loop']['total_seconds'] for a in record['attempts'] if a['variant']==name),
                               wallMedianSeconds=statistics.median(a['measurement']['completionSeconds'] for a in record['attempts'] if a['variant']==name)) for name in names}
    save()
    fig,ax=plt.subplots(figsize=(10,4))
    for i,name in enumerate(names):
        values=[a['timings']['simulation_loop']['total_seconds'] for a in record['attempts'] if a['variant']==name]
        ax.scatter([i]*len(values),values);ax.plot([i-.15,i+.15],[statistics.median(values)]*2,color='black')
    ax.set(xticks=range(len(names)),xticklabels=names,ylabel='Simulation loop (s)',title='Same-build reporting experiment')
    fig.tight_layout();fig.savefig(output/'timings.png',dpi=160);plt.close(fig)
    rows=''.join(f'<tr><td>{html.escape(name)}</td><td>{v["loopMedianSeconds"]:.3f}</td><td>{v["wallMedianSeconds"]:.3f}</td></tr>' for name,v in record['summary'].items())
    content='<h1>Reporting experiment</h1><p>Counterbalanced local repeats, same executable and inputs. All trip/route/distance and capacity audits pass. Single-host results do not establish general speedups.</p><h2>Median measured durations</h2><table><tr><th>Variant</th><th>Loop seconds</th><th>Process to completion seconds</th></tr>'+rows+'</table><figure><h3>Same-build reporting experiment</h3><img src="timings.png"><figcaption>Points are individual repeats; lines show medians. Startup and reporting are retained. Configuration details and all receipts are in results.json.</figcaption></figure>'
    (output/'REPORT.html').write_text(content);export_pdf(output/'REPORT.html')
    return record


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case',required=True,type=Path)
    parser.add_argument('--jar',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--cpu-ids',default='0,1,2,3')
    parser.add_argument('--repetitions',type=int,default=2)
    parser.add_argument('--resume',action='store_true',help='Continue a saved experiment with the identical executable and configurations')
    parser.add_argument('--variants',default='baseline,scrape,batched,typed,snappy,two-writers')
    args=parser.parse_args()
    if args.repetitions<1:parser.error('--repetitions must be positive')
    run(args)
