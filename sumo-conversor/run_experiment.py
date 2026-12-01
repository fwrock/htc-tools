#!/usr/bin/env python3
"""Run a frozen, JSON-configured SUMO/HTC scale experiment in a fresh directory."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from import_clock import ImportClock
from run_reference import sha256

WORKSPACE = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent


def read_configuration(path, workspace=WORKSPACE):
    config = json.loads(Path(path).read_text())
    conversion, engine = config['conversion'], config['engine']
    required = ('begin', 'end', 'duration', 'max_vehicles', 'seed', 'tick_duration',
                'micro_step', 'sumo_step', 'lane_changing', 'signals')
    if not set(required)<=set(conversion) or set(conversion)-set(required)-{'micro_entry', 'vehicle_parameters', 'speed_factors', 'driver_randomness', 'destination_lanes', 'id_map_reference'}:
        raise ValueError(f'conversion must contain {required}; optional micro_entry, vehicle_parameters, speed_factors, driver_randomness, destination_lanes and id_map_reference are supported')
    if conversion.get('speed_factors') == 'reference' and conversion.get('vehicle_parameters') != 'source':
        raise ValueError('Reference speed factors require source vehicle parameters')
    if not 0 <= conversion['begin'] < conversion['end'] <= conversion['duration']:
        raise ValueError('Require 0 <= begin < end <= duration')
    if isinstance(conversion['max_vehicles'], bool) or not isinstance(conversion['max_vehicles'], int) or conversion['max_vehicles'] < 1:
        raise ValueError('max_vehicles must be a positive integer')
    if config['design']['expected_selected_vehicles'] != conversion['max_vehicles']:
        raise ValueError('Expected cohort must match max_vehicles')
    clock = ImportClock(conversion['tick_duration'], conversion['micro_step'])
    clock.exact_ticks(conversion['duration'], 'Horizon')
    reporting = config['reporting']
    if reporting['format'] != 'parquet' or reporting['compression'] not in ('zstd', 'snappy', 'gzip'):
        raise ValueError('Scale experiments require compressed Parquet reporting')
    if engine['timeout_seconds'] <= 0 or not 1024 <= engine['base_port'] <= 65500:
        raise ValueError('Invalid engine deadline or base port')
    for item in [config['source_config'], *config['route_files'], engine['jar'], *([conversion['id_map_reference']] if conversion.get('id_map_reference') else [])]:
        if not (workspace / item).is_file():
            raise ValueError(f'Missing experiment input: {item}')
    if sha256(workspace / engine['jar']) != engine['sha256']:
        raise ValueError('Engine executable does not match the frozen SHA-256')
    if config.get('reuse_reference_from') and not (workspace/config['reuse_reference_from']/'sumo/reference_run.json').is_file():
        raise ValueError('Missing reference execution for reuse')
    return config


def reporting_configuration(reporting, destination):
    return '\n'.join([
        'htc.report-manager.enabled-strategies=["parquet"]',
        'htc.report-manager.default-strategy="parquet"',
        'htc.report-manager.parquet.number-of-instances=1',
        'htc.report-manager.parquet.number-of-instances-per-node=1',
        f'htc.report-manager.parquet.directory={json.dumps(str(destination))}',
        *[f'htc.report-manager.parquet.{key}={json.dumps(value)}' for key, value in (
            ('compression', reporting['compression']), ('zstd-level', reporting['zstd_level']),
            ('batch-size', reporting['batch_size']), ('row-group-size-mb', reporting['row_group_size_mb']))],
        'htc.report-manager.kafka.micro-update-report-every=0', ''])


def commands(config, root, python=sys.executable, workspace=WORKSPACE):
    scenario, htc = root/'scenario', root/'htc'
    convert = [python, str(HERE/'convert_sumo.py'), '--sumocfg', str(workspace/config['source_config']),
        '--route-files', *[str(workspace/p) for p in config['route_files']],
        '--output', str(scenario), '--name', config['name'], '--simulation-mode', 'MICRO']
    for key, value in config['conversion'].items():
        convert += ['--'+key.replace('_', '-'), str(value)]
    if 'vehicle_parameters' not in config['conversion']:
        convert += ['--vehicle-parameters', 'legacy']
    if 'speed_factors' not in config['conversion']:
        convert += ['--speed-factors', 'legacy']
    if 'driver_randomness' not in config['conversion']:
        convert += ['--driver-randomness', 'disabled']
    stages = [
        ('convert', convert, (0,)),
        ('detector-geometry', [python, str(HERE/'audit_detector_geometry.py'), '--scenario', str(scenario),
            '--output', str(root/'detector-geometry-audit.json')], (0,)),
        ('sumo', [python, str(HERE/'run_reference.py'), '--scenario', str(scenario)] +
            (['--reuse',str(workspace/config['reuse_reference_from'])] if config.get('reuse_reference_from') else []), (0,)),
        ('htc', [python, str(workspace/'htc-scenarios/scripts/scenario/run_cluster_validation.py'),
            '--jar', str(workspace/config['engine']['jar']), '--simulation', str(scenario/'simulation.json'),
            '--output', str(htc), '--base-port', str(config['engine']['base_port']), '--nodes', '1',
            '--timeout', str(config['engine']['timeout_seconds']), '--measure', '--extra-config', str(root/'reporting.conf')], (0,)),
        ('route-audit', [python, str(HERE/'audit_import.py'), '--scenario', str(scenario),
            '--htc', str(htc/'reports'), '--output', str(root/'route-audit.json')], (0, 1)),
        ('control-audit', [python, str(HERE/'audit_traffic_controls.py'), '--scenario', str(scenario),
            '--htc', str(htc/'reports'), '--output', str(root/'traffic-control-audit.json')], (0, 1)),
        ('report', [python, str(HERE/'compare_outputs.py'), '--sumo', str(scenario/'sumo/tripinfo.xml'),
            '--htc', str(htc/'reports'), '--scenario', str(scenario), '--output', str(root/'report'),
            '--title', config['name'], '--route-audit', str(root/'route-audit.json'),
            '--traffic-control-audit', str(root/'traffic-control-audit.json'),
            '--detector-geometry-audit', str(root/'detector-geometry-audit.json'),
            '--note', config['design']['interpretation'],
            '--note', ('Current experiment only. A completed SUMO reference is reused after verifying identical selected demand, source input hashes, effective options and executable version.' if config.get('reuse_reference_from') else
                'Current experiment only. The SUMO baseline was run from this selected demand. All source vehicle attributes, departures and routes are retained.'),
            '--note', 'HTC uses the pinned engine executable and compressed Parquet reporting. Native controller, lane-change, priority and driver-model differences remain explicit.'], (0,))]
    if config['conversion'].get('speed_factors') == 'reference':
        stages.insert(3, ('speed-factors', [python, str(HERE/'resolve_speed_factors.py'),
            '--scenario', str(scenario)], (0,)))
    return stages


def write_status(root, status):
    status['updated_utc'] = datetime.now(timezone.utc).isoformat()
    temporary = root/'status.tmp'
    temporary.write_text(json.dumps(status, indent=2)+'\n')
    temporary.replace(root/'status.json')


def run(path):
    config = read_configuration(path)
    import pyarrow.parquet  # Fail before creating an experiment if its reader is unavailable.
    root = (WORKSPACE/config['output']).resolve()
    if root.exists():
        raise ValueError(f'Experiment output must not exist: {root}')
    free = shutil.disk_usage(root.parent).free / 1024**3
    if free < config['minimum_free_disk_gib']:
        raise ValueError(f'Only {free:.2f} GiB free; experiment requires {config["minimum_free_disk_gib"]} GiB')
    root.mkdir(parents=True)
    (root/'logs').mkdir()
    shutil.copyfile(path, root/'experiment.json')
    (root/'reporting.conf').write_text(reporting_configuration(config['reporting'], root/'htc/reports'))
    source_hashes = {str(p): sha256(p) for p in [Path(path).resolve(), WORKSPACE/config['source_config'],
        *[WORKSPACE/p for p in config['route_files']], WORKSPACE/config['engine']['jar'],
        *([WORKSPACE/config['conversion']['id_map_reference']] if config['conversion'].get('id_map_reference') else [])]}
    (root/'input-hashes.json').write_text(json.dumps(source_hashes, indent=2)+'\n')
    planned = commands(config, root)
    (root/'commands.json').write_text(json.dumps([dict(stage=n, argv=a, allowed_returncodes=c) for n,a,c in planned], indent=2)+'\n')
    status = dict(id=config['id'], pid=os.getpid(), state='running', completed_stages=[], active_stage=None)
    write_status(root, status)
    try:
        for name, argv, allowed in planned:
            status['active_stage'] = name
            write_status(root, status)
            print(f'{datetime.now(timezone.utc).isoformat()} {name}: started', flush=True)
            with (root/'logs'/f'{name}.log').open('x') as log:
                result = subprocess.run(argv, cwd=WORKSPACE, stdout=log, stderr=subprocess.STDOUT)
            if result.returncode not in allowed:
                raise RuntimeError(f'{name} exited {result.returncode}; see {root/"logs"/f"{name}.log"}')
            if name in ('convert','speed-factors'):
                metadata = json.loads((root/'scenario/scenario_metadata.json').read_text())
                if metadata['statistics']['cars'] != config['design']['expected_selected_vehicles']:
                    raise RuntimeError('Selected cohort does not match the frozen experiment size')
                hashes = {str(p.relative_to(root/'scenario')): sha256(p)
                    for p in (root/'scenario').rglob('*') if p.is_file() and 'sumo' not in p.relative_to(root/'scenario').parts}
                (root/'scenario-input-hashes.json').write_text(json.dumps(hashes, indent=2)+'\n')
                if name == 'convert':
                    shutil.copyfile(root/'scenario-input-hashes.json',root/'scenario-initial-input-hashes.json')
            status['completed_stages'].append(dict(stage=name, returncode=result.returncode))
            write_status(root, status)
        comparison = json.loads((root/'report/comparison.json').read_text())
        target = config['design']['completion_target_in_each_simulator']
        status.update(state='complete', active_stage=None, report=str(root/'report/REPORT.html'),
            paired_completed_vehicles=comparison['paired_completed_vehicles'],
            completion_target_met=comparison['paired_completed_vehicles']==target,
            route_audit_passed=comparison['route_audit']['passed'],
            control_audit_passed=comparison['traffic_control_audit']['passed'],
            detector_geometry_passed=comparison['detector_geometry_audit']['passed'])
        for filename in ('experiment.json', 'input-hashes.json', 'scenario-input-hashes.json', 'commands.json'):
            shutil.copyfile(root/filename, root/'report'/filename)
        shutil.copyfile(root/'htc/result.json', root/'report/htc-execution.json')
        shutil.copyfile(root/'scenario/sumo/reference_run.json', root/'report/sumo-execution.json')
        for source in (root/'scenario-initial-input-hashes.json',root/'scenario/speed-factor-resolution.json'):
            if source.is_file():
                shutil.copyfile(source,root/'report'/source.name)
        write_status(root, status)
        print(json.dumps(status, indent=2), flush=True)
    except Exception as error:
        status.update(state='failed', error=str(error))
        write_status(root, status)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--check', action='store_true', help='Validate inputs and print commands without starting a run')
    args = parser.parse_args()
    if args.check:
        config = read_configuration(args.config)
        print(json.dumps([dict(stage=n, argv=a) for n,a,_ in commands(config, (WORKSPACE/config['output']).resolve())], indent=2))
    else:
        run(args.config)


if __name__ == '__main__':
    main()
