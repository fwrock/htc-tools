#!/usr/bin/env python3
"""Run the predeclared pilot and current 5000-trip MATSim / HTC MESO experiment."""
import argparse,csv,gzip,json,os,shutil,subprocess,sys,time
from datetime import datetime,timezone
from pathlib import Path

from prepare import WORKSPACE,prepare,sha,write
from measure import matsim,htc,compare
sys.path.insert(0,str(WORKSPACE/'htc-scenarios/scripts/scenario'))
from benchmark_metrics import ProcessMonitor
sys.path.insert(0,str(WORKSPACE/'tools/sumo-conversor'))
from run_experiment import reporting_configuration

HERE=Path(__file__).resolve().parent

def csv_write(path,rows):
    if not rows:return
    with Path(path).open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)

def run(config,output):
    protocol=json.loads(config.read_text());output=output.resolve();output.mkdir(parents=True,exist_ok=False)
    write(output/'protocol.json',protocol)
    status=dict(state='running',stage='source-verification',created_utc=datetime.now(timezone.utc).isoformat(),pid=os.getpid())
    def stage(name,**fields):
        status.update(stage=name,**fields,updated_utc=datetime.now(timezone.utc).isoformat());p=output/'status.tmp';write(p,status);p.replace(output/'status.json');print(name,flush=True)
    stage('source-verification')
    try:
        source=HERE/'input';receipts=json.loads((source/'download-receipts.json').read_text())
        for r in receipts:
            if sha(source/r['file'])!=r['sha256']:raise ValueError('Source download changed')
        repo=source/'matsim-berlin'
        commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip()
        if commit!=protocol['repository_commit']:raise ValueError('Source repository commit changed')
        subprocess.run(['git','diff','--exit-code',commit,'--','input/v6.4/berlin-v6.4-vehicleTypes.xml','pom.xml'],cwd=repo,check=True)
        prerequisites=json.loads((WORKSPACE/'tools/sumo-conversor/output/berlin-5000-lc-release-v10-20261116/status.json').read_text())
        if prerequisites['state']!='complete' or not prerequisites['completion_target_met']:raise ValueError('Prior SUMO/HTC experiment is incomplete')
        binaries=output/'executables';binaries.mkdir()
        native_source=WORKSPACE/protocol.get('native_jar','tools/sumo-conversor/output/native-lc2013-release-v10-20261116/engine.jar')
        if protocol.get('native_jar_sha256') and sha(native_source)!=protocol['native_jar_sha256']:raise ValueError('Native executable differs from protocol')
        shutil.copy2(native_source,binaries/'htc.jar');shutil.copy2(HERE/'runner/target/matsim-fixed-route-runner-1.0.jar',binaries/'runner.jar')
        shutil.copytree(HERE/'runner/target/lib',binaries/'lib')
        provenance=dict(created_utc=datetime.now(timezone.utc).isoformat(),repository_commit=commit,download_receipts=receipts,
            java_version=subprocess.run(['java','-version'],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,check=True).stdout,
            executables={str(p.relative_to(output)):sha(p) for p in binaries.rglob('*.jar')},
            sources={str(p.relative_to(WORKSPACE)):sha(p) for p in [*HERE.glob('*.py'),HERE/'runner/pom.xml',HERE/'runner/src/main/java/org/interscity/validation/FixedRouteRunner.java',config]})
        write(output/'provenance.json',provenance)
        def execute(label,argv,directory,timeout=3600):
            stage(label);write(directory/'command.json',[str(x) for x in argv]);start=time.monotonic()
            with (directory/'process.log').open('w') as log:proc=subprocess.Popen([str(x) for x in argv],stdout=log,stderr=subprocess.STDOUT,cwd=WORKSPACE)
            monitor=ProcessMonitor(directory,started=start);monitor.add(proc.pid)
            try:
                code=proc.wait(timeout=timeout)
            finally:
                measurement=monitor.finish()
                if proc.poll() is None:
                    proc.terminate()
                    try:proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:proc.kill();proc.wait()
            receipt=dict(argv=[str(x) for x in argv],returncode=code,wall_seconds=time.monotonic()-start,measurement=measurement)
            write(directory/'execution.json',receipt)
            if code!=0:raise RuntimeError(f'{label} exited {code}; inspect {directory/"process.log"}')
            return receipt
        for size,case_name in [(protocol['pilot_vehicles'],'pilot'),(protocol['vehicles'],'current')]:
            root=output/f'{case_name}-{size}';root.mkdir();case=dict(protocol,vehicles=size)
            write(root/'protocol.json',case);stage(f'{case_name}:prepare',selected=size)
            started=time.monotonic();trips,mapping,links=prepare(root,case);preparation_seconds=time.monotonic()-started
            write(root/'preparation.json',dict(seconds=preparation_seconds,selected=len(trips)))
            selection=json.loads((root/'selection.json').read_text())
            stage(f'{case_name}:prepared',selected=size,network_links=len(links),departure_range=selection['departure_range'])
            mp=root/'matsim-process';mp.mkdir()
            reference_execution=execute(f'{case_name}:MATSim',[
                'java','-XX:ActiveProcessorCount=4','-Xmx4g','-cp',str(binaries/'runner.jar')+':'+str(binaries/'lib/*'),
                'org.interscity.validation.FixedRouteRunner',root/'matsim-input/config.xml'],mp)
            native=root/'htc-process';conf=root/'reporting.conf'
            conf.write_text(reporting_configuration(dict(compression='zstd',zstd_level=3,batch_size=2000,row_group_size_mb=8),native/'reports'))
            stage(f'{case_name}:HTC-MESO')
            argv=[sys.executable,WORKSPACE/'htc-scenarios/scripts/scenario/run_cluster_validation.py',
                '--jar',binaries/'htc.jar','--simulation',root/'htc-input/simulation.json','--output',native,
                '--base-port',25400 if case_name=='pilot' else 25600,'--nodes','1','--timeout','7200','--measure','--extra-config',conf]
            write(root/'htc-command.json',[str(x) for x in argv]);start=time.monotonic()
            with (root/'htc-harness.log').open('w') as log:done=subprocess.run([str(x) for x in argv],stdout=log,stderr=subprocess.STDOUT,cwd=WORKSPACE)
            if done.returncode!=0:raise RuntimeError('HTC MESO execution or measurements failed; inspect htc-harness.log')
            raw=json.loads((native/'result.json').read_text())
            if raw['measurement']['error'] is not None or any(raw['engineErrors']):raise ValueError('Native engine or monitoring error')
            candidate_execution=dict(wall_seconds=time.monotonic()-start,simulation_stop_wall_seconds=raw['measurement']['completionSeconds'],
                measurement=raw['measurement'],engine_result=raw)
            write(native/'execution.json',candidate_execution)
            stage(f'{case_name}:analysis')
            lengths={k:float(a['length']) for k,a in links.items()}
            reference=matsim(root/'matsim-output/output_events.xml.gz',trips,lengths)
            candidate=htc(native/'reports',trips,mapping,json.loads((root/'htc-input/id-map.json').read_text()))
            result,rows,link_rows=compare(trips,reference,candidate)
            result.update(protocol=case,execution={'MATSim':reference_execution,'HTC MESO':candidate_execution},
                input_counts=selection['counts'],network=selection['network'],preparation_seconds=preparation_seconds,
                capacity_values_clamped_to_one=sum(float(l['capacity'])*case['capacity_factor']<1 for l in links.values()),
                source_lane_counts_rounded=sum(float(l['permlanes'])!=round(float(l['permlanes'])) for l in links.values()))
            write(root/'results.json',result);csv_write(root/'trip-metrics.csv',rows);csv_write(root/'link-metrics.csv',link_rows)
            report=root/'report';report.mkdir()
            for name in ['results.json','trip-metrics.csv','link-metrics.csv','protocol.json','selection.json','selection-seal.json']:shutil.copy2(root/name,report/name)
            shutil.copy2(output/'provenance.json',report/'provenance.json')
            write(report/'model-gaps.json',dict(parity=json.loads((root/'htc-input/parity.json').read_text()),
                capacity_values_clamped_to_one=result['capacity_values_clamped_to_one'],source_lane_counts_rounded=result['source_lane_counts_rounded']))
            with gzip.open(report/'trajectories.json.gz','wt') as stream:json.dump(dict(MATSim=reference,HTC=candidate),stream,allow_nan=False)
            stage(f'{case_name}:report')
            from report import render
            render(root,result,rows,link_rows,reference,candidate,lengths)
            print(f'{case_name}: paired completions={result["paired_complete"]}/{size} journey MAE={result["metrics"]["journey_time_s"]["mae"]}',flush=True)
            if not result['route_alignment_passed']:raise ValueError('Route alignment failed; full diagnostics retained in report')
            if case_name=='pilot':
                if result['paired_complete']!=size:raise ValueError('Pilot incomplete; full comparison not started. Diagnostics retained.')
                stage('pilot:complete',pilot_report=str(report/'REPORT.html'),pilot_paired_complete=result['paired_complete'])
            else:stage('complete',state='complete',report=str(report/'REPORT.html'),paired_complete=result['paired_complete'],completion_target_met=result['paired_complete']==size)
    except Exception as error:
        stage('failed',state='failed',error=str(error));raise

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,default=HERE/'protocols/berlin-car-meso-v1.json');p.add_argument('--output',type=Path,required=True)
    args=p.parse_args();run(args.config.resolve(),args.output)
