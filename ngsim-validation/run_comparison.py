#!/usr/bin/env python3
"""Reproduce the sealed retained-data HTC / SUMO / NGSIM comparison."""
import argparse
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

from dataset import WORKSPACE,prepare,replay_input,sha
from sumo_replay import build_network,replay
from metrics import evaluate,baselines,summaries,paired_intervals

HERE=Path(__file__).resolve().parent

def write(path,value):
    Path(path).write_text(json.dumps(value,indent=2,allow_nan=False)+'\n')

def csv_write(path,rows):
    if not rows:return
    with Path(path).open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)

def run(root,jar):
    root=Path(root).resolve();root.mkdir(parents=True,exist_ok=False)
    protocol_path=HERE/'protocols/retained-three-way-v1.json';protocol=json.loads(protocol_path.read_text())
    shutil.copy2(protocol_path,root/'protocol.json')
    episodes,receipts=prepare(protocol)
    write(root/'episodes.json',episodes);write(root/'data-receipts.json',receipts)
    for source in {c['archive'] for c in protocol['cohorts']}:shutil.copy2(WORKSPACE/source,root/Path(source).name)
    shutil.copy2(jar,root/'engine.jar')
    cpu=min(os.sched_getaffinity(0));versions={}
    for name,command in [('sumo',['sumo','--version']),('java',['java','-version'])]:
        versions[name]=subprocess.run(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,check=True).stdout
    sources=[*HERE.glob('*.py'),WORKSPACE/'hyperbolic-time-chamber/src/main/scala/model/hybrid/validation/MicroFieldReplay.scala',
             *list((WORKSPACE/'hyperbolic-time-chamber/src/main/scala/model/hybrid/micro').rglob('*.scala'))]
    write(root/'provenance.json',dict(created_utc=datetime.now(timezone.utc).isoformat(),cpu=cpu,
        protocol_sha256=sha(root/'protocol.json'),engine_sha256=sha(root/'engine.jar'),versions=versions,
        sources={str(p.relative_to(WORKSPACE)):sha(p) for p in sources}))
    build_network(root/'network',protocol['physics'])
    all_followers=[];all_cases=[];all_series=[];timings=[];reference={}
    started=time.perf_counter()
    def native(folder,sigma,seed):
        folder.mkdir();write(folder/'input.json',replay_input(episodes,sigma,seed,protocol['physics']))
        command=['taskset','-c',str(cpu),'java','-XX:ActiveProcessorCount=1','-Xmx1g','-cp',str(root/'engine.jar'),
            'org.interscity.htc.model.hybrid.validation.MicroFieldReplay',str(folder/'input.json'),str(folder/'samples.json'),str(folder/'timings.json')]
        write(folder/'command.json',command);start=time.perf_counter()
        with (folder/'run.log').open('w') as stream:subprocess.run(command,stdout=stream,stderr=subprocess.STDOUT,check=True)
        elapsed=time.perf_counter()-start;inner=json.loads((folder/'timings.json').read_text())
        receipt=dict(wall_seconds=elapsed,replay_seconds=sum(x['elapsedNanoseconds'] for x in inner)/1e9,episodes=inner)
        write(folder/'execution.json',receipt)
        return json.loads((folder/'samples.json').read_text()),receipt
    for variant in protocol['variants']:
        for seed in variant['seeds']:
            tag=f'{variant["id"]}-seed{seed}'
            write(root/'status.json',dict(stage='running',case=tag,elapsed_seconds=time.perf_counter()-started))
            for model in ('HTC','SUMO'):
                print(f'{model}: {tag}',flush=True)
                folder=root/f'{model.lower()}-{tag}'
                samples,receipt=(native(folder,variant['sigma'],seed) if model=='HTC' else
                    replay(episodes,folder,root/'network/network.net.xml',protocol['physics'],variant['sigma'],seed,cpu))
                timings.append(dict(model=model,variant=variant['id'],seed=seed,**receipt))
                f,c,s=evaluate(episodes,samples,model,variant['id'],seed)
                all_followers.extend(f);all_cases.extend(c);all_series.extend(s)
                if seed==42:reference[(model,variant['id'])]=samples
    # Exact fixed-seed repeats check both deterministic and stochastic execution.
    repeats=[]
    for variant in protocol['variants']:
        for model in ('HTC','SUMO'):
            folder=root/f'repeat-{model.lower()}-{variant["id"]}'
            samples,_=(native(folder,variant['sigma'],42) if model=='HTC' else
                replay(episodes,folder,root/'network/network.net.xml',protocol['physics'],variant['sigma'],42,cpu))
            equal=samples==reference[(model,variant['id'])]
            repeats.append(dict(model=model,variant=variant['id'],seed=42,exact_samples_equal=equal))
            if not equal:raise ValueError(f'Fixed-seed repeat failed: {model}/{variant["id"]}')
    for model in ('Constant velocity','Rigid spacing'):
        f,c,s=evaluate(episodes,baselines(episodes,model),model,'baseline',0)
        all_followers.extend(f);all_cases.extend(c);all_series.extend(s)
    result=dict(protocol=protocol,receipts=receipts,summary=summaries(all_cases),intervals=paired_intervals(all_cases),
        cases=all_cases,followers=all_followers,timings=timings,repeats=repeats,
        episodes=len(episodes),unique_followers=sum(len(e['followers']) for e in episodes),
        total_execution_seconds=time.perf_counter()-started)
    write(root/'results.json',result);write(root/'series.json',all_series)
    csv_write(root/'summary.csv',result['summary']);csv_write(root/'case-metrics.csv',all_cases);csv_write(root/'follower-metrics.csv',all_followers)
    write(root/'status.json',dict(stage='generating-report'))
    from report import render
    render(root,result,episodes,all_series)
    write(root/'status.json',dict(stage='complete',report=str(root/'report.html'),execution_seconds=result['total_execution_seconds']))
    print(root/'report.html',flush=True)

def rebuild_report(root):
    """Recompute measurements and figures from complete fresh prediction receipts."""
    root=Path(root).resolve();protocol=json.loads((root/'protocol.json').read_text())
    provenance=json.loads((root/'provenance.json').read_text())
    if sha(root/'protocol.json')!=provenance['protocol_sha256'] or sha(root/'engine.jar')!=provenance['engine_sha256']:
        raise ValueError('Frozen protocol or engine changed; refusing to mix predictions and configuration')
    episodes,receipts=prepare(protocol);followers=[];cases=[];series=[];timings=[];repeats=[]
    for variant in protocol['variants']:
        for seed in variant['seeds']:
            expected=replay_input(episodes,variant['sigma'],seed,protocol['physics'])
            actual=json.loads((root/f'htc-{variant["id"]}-seed{seed}'/'input.json').read_text())
            if actual!=expected:raise ValueError('Replay inputs changed; refusing stale predictions')
            for model in ('HTC','SUMO'):
                folder=root/f'{model.lower()}-{variant["id"]}-seed{seed}'
                samples=json.loads((folder/'samples.json').read_text())
                receipt=json.loads((folder/'execution.json').read_text())
                timings.append(dict(model=model,variant=variant['id'],seed=seed,**receipt))
                f,c,s=evaluate(episodes,samples,model,variant['id'],seed)
                followers.extend(f);cases.extend(c);series.extend(s)
                if seed==42:
                    repeated=json.loads((root/f'repeat-{model.lower()}-{variant["id"]}'/'samples.json').read_text())
                    equal=repeated==samples
                    if not equal:raise ValueError('Fixed-seed repeat mismatch')
                    repeats.append(dict(model=model,variant=variant['id'],seed=seed,exact_samples_equal=equal))
    for model in ('Constant velocity','Rigid spacing'):
        f,c,s=evaluate(episodes,baselines(episodes,model),model,'baseline',0)
        followers.extend(f);cases.extend(c);series.extend(s)
    result=dict(protocol=protocol,receipts=receipts,summary=summaries(cases),intervals=paired_intervals(cases),cases=cases,
        followers=followers,timings=timings,repeats=repeats,episodes=len(episodes),
        unique_followers=sum(len(e['followers']) for e in episodes),
        scored_batch_wall_seconds=sum(t['wall_seconds'] for t in timings))
    write(root/'results.json',result);write(root/'series.json',series)
    csv_write(root/'summary.csv',result['summary']);csv_write(root/'case-metrics.csv',cases);csv_write(root/'follower-metrics.csv',followers)
    write(root/'analysis-provenance.json',dict(created_utc=datetime.now(timezone.utc).isoformat(),
        sources={p.name:sha(p) for p in HERE.glob('*.py')},
        reason='Rebuild analysis and report from complete fresh predictions; correct baseline initial speed metadata; no simulator parameters or predictions changed.'))
    write(root/'status.json',dict(stage='generating-report'))
    from report import render
    render(root,result,episodes,series)
    write(root/'status.json',dict(stage='complete',report=str(root/'report.html')))
    print(root/'report.html',flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--analyze-only',action='store_true',help='Regenerate analysis from complete saved predictions; never reruns or changes physics.')
    parser.add_argument('--jar',type=Path,default=WORKSPACE/'hyperbolic-time-chamber/target/scala-3.3.5/hyperbolic-time-chamber-3.2.0.jar')
    args=parser.parse_args()
    if args.analyze_only:rebuild_report(args.output)
    else:run(args.output,args.jar)
