#!/usr/bin/env python3
"""Check observed native signal-stage bounds and lane-change events in a completed HTC run."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path

from compare_outputs import event_records, input_files


def audit(scenario, candidate):
    scenario = Path(scenario)
    simulation = json.loads((scenario / 'simulation.json').read_text())
    quantum = simulation.get('tickDuration', 1.0)
    programs, links = {}, {}
    for path in (scenario / 'data').glob('traffic_signals_*.json'):
        for actor in json.loads(path.read_text()):
            if actor['data']['content'].get('program'):
                programs[str(actor['id'])] = actor['data']['content']['program']
    for path in (scenario / 'data').glob('links_*.json'):
        for actor in json.loads(path.read_text()):
            links[str(actor['id'])] = actor['data']['content']
    files, fmt = input_files(candidate, 'auto')
    stages, changes, errors, simulations = defaultdict(list), Counter(), [], set()
    if fmt == 'parquet':
        import pyarrow.parquet as pq
        import pyarrow.compute as pc
        # Keep the mixed-run guard even when irrelevant event payloads are projected away.
        for path in files:
            source=pq.ParquetFile(path)
            if 'simulation_id' not in source.schema_arrow.names:
                simulations.add('')
            else:
                for batch in source.iter_batches(columns=['simulation_id'],batch_size=65536):
                    simulations.update(str(value) for value in pc.unique(batch.column('simulation_id')).to_pylist())
    phase_changes = lane_changes = 0
    queued_entries, queue_reasons = set(), Counter()
    admission_wait_seconds = 0.0
    for row in event_records(files, fmt, parquet_event_types={'signal_program_stage','signal_phase_change',
            'lane_change','micro_entry_queued','enter_micro_link'}):
        simulations.add(str(row.get('simulation_id','')))
        data = row.get('data', row)
        if isinstance(data, str):
            data = json.loads(data)
        label = row.get('event_type', data.get('event_type'))
        if label == 'micro_entry_queued':
            key=(str(data['vehicle_id']),str(data['link_id']),data['tick'])
            if key not in queued_entries:
                queued_entries.add(key);queue_reasons[data['reason']]+=1
        elif label == 'enter_micro_link':
            admission_wait_seconds += data.get('admission_wait_seconds',0.0)
        if label == 'signal_program_stage':
            stages[str(data['signal_id'])].append((int(data['tick']),int(data['stage'])))
        elif label == 'signal_phase_change':
            phase_changes += 1
        elif label == 'lane_change':
            lane_changes += 1
            changes[data['reason']] += 1
            link = links.get(str(data['link_id']))
            if (link is None or link.get('laneChanging',{}).get('model') not in ('Mobil','Lc2013')
                    or abs(int(data['from_lane'])-int(data['to_lane'])) != 1
                    or not all(0 <= int(data[k]) < link['lanes'] for k in ('from_lane','to_lane'))):
                errors.append(dict(kind='invalid_lane_change',data=data))
    if len(simulations) != 1:
        raise ValueError('Control audit requires exactly one simulation ID')
    intervals = extended = 0
    for ident, events in stages.items():
        if ident not in programs:
            errors.append(dict(kind='unknown_controller',id=ident)); continue
        program = programs[ident]
        ordered = sorted(events)
        for (tick,index),(end,next_index) in zip(ordered,ordered[1:]):
            stage = program['stages'][index]
            duration = (end-tick)*quantum
            fixed = program.get('control','Fixed') == 'Fixed'
            minimum = stage['durationSeconds'] if fixed else stage.get('minDurationSeconds',stage['durationSeconds'])
            maximum = stage['durationSeconds'] if fixed else stage.get('maxDurationSeconds',stage['durationSeconds'])
            if tick == 0 and index == program.get('initialStage',0):
                elapsed = program.get('initialElapsedSeconds',0)
                minimum = max(0,minimum-elapsed); maximum -= elapsed
            intervals += 1
            extended += not fixed and duration > minimum + 1e-8
            # Decisions are rounded up to the runtime clock; permit only that quantization.
            quantized_maximum = math.ceil(maximum/quantum-1e-9)*quantum
            if (duration + 1e-8 < minimum or duration > quantized_maximum + 1e-8
                    or next_index != (index+1) % len(program['stages'])):
                errors.append(dict(kind='invalid_stage_interval',signal=ident,stage=index,start=tick,
                                   duration_seconds=duration,minimum=minimum,maximum=maximum,next_stage=next_index))
    missing = sorted(programs.keys()-stages.keys())
    return dict(passed=not errors and not missing,simulation_id=next(iter(simulations)),
        candidate_input=dict(files=[str(p.resolve()) for p in files],simulation_ids=sorted(simulations)),
        configured_controllers=len(programs),observed_controllers=len(stages),
        configured_detectors=len({d['id'] for l in links.values() for d in l.get('detectors',[])}),
        configured_detector_placements=sum(len(l.get('detectors',[])) for l in links.values()),
        checked_stage_intervals=intervals,actuated_intervals_extended_beyond_minimum=extended,
        phase_change_reports=phase_changes,lane_changes=lane_changes,lane_change_reasons=dict(changes),
        queued_micro_entries=len(queued_entries),micro_entry_queue_reasons=dict(queue_reasons),
        admission_wait_seconds=admission_wait_seconds,
        missing_controller_ids=missing,errors=errors,
        interpretation='Checks native execution, stage bounds and adjacent-lane events. It does not establish SUMO controller or lane-model equivalence.')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scenario',required=True,type=Path)
    p.add_argument('--htc',required=True,type=Path)
    p.add_argument('--output',required=True,type=Path)
    args = p.parse_args()
    result = audit(args.scenario,args.htc)
    with args.output.open('x') as stream:
        json.dump(result,stream,indent=2,allow_nan=False); stream.write('\n')
    print(json.dumps(result,indent=2))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
