#!/usr/bin/env python3
"""Bind HTC inputs to the recorded driver factors of a verified SUMO reference."""
import argparse
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

from run_reference import sha256


def resolve(scenario):
    scenario = Path(scenario).resolve()
    metadata = json.loads((scenario/'scenario_metadata.json').read_text())
    if metadata['configuration'].get('speed_factors') != 'reference':
        raise ValueError('Scenario must request reference speed factors')
    record_path = scenario/'sumo/reference_run.json'
    record = json.loads(record_path.read_text())
    if record.get('returncode') != 0:
        raise ValueError('A successful reference run is required')
    if not record.get('input_sha256') or any(sha256(p) != digest for p,digest in record['input_sha256'].items()):
        raise ValueError('Reference inputs have changed')
    cfg = scenario/'sumo/reference.sumocfg'
    demand = scenario/'sumo/selected.rou.xml'
    reuse = record.get('reference_reuse')
    if reuse:
        if not reuse.get('passed') or reuse['current_config_sha256'] != sha256(cfg) or reuse['selected_demand_sha256'] != sha256(demand):
            raise ValueError('Reused reference does not match this scenario')
    elif record['input_sha256'].get(str(cfg)) != sha256(cfg) or record['input_sha256'].get(str(demand)) != sha256(demand):
        raise ValueError('Reference does not match this scenario')
    trips = scenario/'sumo/tripinfo.xml'
    if record.get('output_sha256', {}).get('tripinfo.xml') != sha256(trips):
        raise ValueError('Reference trip output is missing its verified hash or has changed')
    precision = ET.parse(cfg).find('output/precision')
    if precision is None or int(precision.get('value')) < 10:
        raise ValueError('Reference speed-factor resolution requires output precision of at least 10 digits')
    mapping = [json.loads(line) for line in (scenario/'vehicle_map.jsonl').read_text().splitlines() if line.strip()]
    ids = {str(item['sumo_id']):str(item['htc_id']) for item in mapping}
    if len(ids) != len(mapping) or len(set(ids.values())) != len(ids):
        raise ValueError('Duplicate source or native vehicle mapping')
    factors = {}
    for _, vehicle in ET.iterparse(trips, events=('end',)):
        if vehicle.tag != 'tripinfo':
            continue
        ident = vehicle.get('id')
        if ident not in ids or ident in factors:
            raise ValueError('Unexpected or duplicate reference vehicle')
        value = float(vehicle.get('speedFactor', 'nan'))
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f'Invalid or missing reference speedFactor for {ident}')
        factors[ident] = value
        vehicle.clear()
    if set(factors) != set(ids):
        raise ValueError('Reference speed factors do not cover every selected vehicle')
    native_factors = {ids[key]:value for key,value in factors.items()}
    proof_path = scenario/'speed-factor-resolution.json'
    if proof_path.exists():
        proof = json.loads(proof_path.read_text())
        if (proof['reference_record_sha256'] != sha256(record_path) or
            any(sha256(scenario/p) != digest for p,digest in proof['native_after_sha256'].items())):
            raise ValueError('Previously resolved inputs or reference record have changed')
        return proof
    before, after, seen = {}, {}, set()
    paths = sorted((scenario/'data').glob('cars_*.json'))
    for path in paths:
        actors = json.loads(path.read_text())
        for actor in actors:
            data = actor.get('data')
            if not isinstance(data,dict) or not isinstance(data.get('content'),dict):
                raise ValueError('Malformed native vehicle content')
            ident = str(actor['id'])
            if ident not in native_factors or ident in seen:
                raise ValueError('Unexpected or duplicate native vehicle')
            seen.add(ident)
        before[str(path.relative_to(scenario))] = sha256(path)
    if seen != set(native_factors):
        raise ValueError('Native vehicles do not match the reference cohort')
    parity_path = scenario/'parity_report.json'
    parity = json.loads(parity_path.read_text())
    for path in paths:
        if sha256(path) != before[str(path.relative_to(scenario))]:
            raise ValueError('Native inputs changed during speed-factor resolution')
    for path in paths:
        actors = json.loads(path.read_text())
        for actor in actors:
            actor['data']['content']['microSpeedFactor'] = native_factors[str(actor['id'])]
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(actors, indent=2)+'\n')
        temporary.replace(path)
        after[str(path.relative_to(scenario))] = sha256(path)
    parity['differences_requiring_review'].pop('source_speed_factors_await_reference', None)
    parity['statistics']['htc_reference_speed_factors'] = len(factors)
    parity['strict_validation_ready'] = not bool(parity['differences_requiring_review'])
    parity_path.write_text(json.dumps(parity, indent=2)+'\n')
    proof = dict(passed=True,vehicles=len(factors),reference_record_sha256=sha256(record_path),
        tripinfo_sha256=sha256(trips),precision=int(precision.get('value')),
        native_before_sha256=before,native_after_sha256=after,
        factors=factors,interpretation='Uses each source driver factor at recorded output precision. No travel times, routes or trajectories are fitted; SUMO demand is unchanged. Stochastic driving and other model differences remain.')
    proof_path.write_text(json.dumps(proof, indent=2)+'\n')
    return proof


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario', type=Path, required=True)
    result = resolve(parser.parse_args().scenario)
    print(json.dumps({key:result[key] for key in ('passed','vehicles','precision')}, indent=2))
