#!/usr/bin/env python3
"""Run and record the SUMO reference before HTC calibration/validation."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import shutil
import time
import xml.etree.ElementTree as ET


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def reuse_reference(scenario, previous, binary='sumo'):
    scenario, previous = Path(scenario).resolve(), Path(previous).resolve()
    source = json.loads((previous/'sumo/reference_run.json').read_text())
    if source.get('returncode') != 0:
        raise ValueError('Cannot reuse a failed SUMO reference')
    version = subprocess.run([binary,'--version'],check=True,capture_output=True,text=True).stdout.strip()
    if version != source['sumo_version'].strip():
        raise ValueError('SUMO executable version differs from the recorded reference')
    if any(sha256(path) != digest for path,digest in source['input_sha256'].items()):
        raise ValueError('Recorded reference inputs have changed')
    if sha256(scenario/'sumo/selected.rou.xml') != sha256(previous/'sumo/selected.rou.xml'):
        raise ValueError('Selected demand differs; a fresh SUMO reference is required')
    def effective(path):
        root=ET.parse(path).getroot()
        for item in root.iter():
            item.text=None;item.tail=None
        root.find('input/route-files').set('value','IDENTICAL_SELECTED_ROUTE_BYTES')
        for tag in ('tripinfo-output','summary-output','fcd-output'):
            option=root.find('output/'+tag)
            if option is not None:option.set('value','OUTPUT_PATH')
        return ET.tostring(root)
    cfg=scenario/'sumo/reference.sumocfg'
    if effective(cfg) != effective(previous/'sumo/reference.sumocfg'):
        raise ValueError('Effective SUMO configuration differs; a fresh reference is required')
    targets=[scenario/'sumo'/name for name in ('tripinfo.xml','summary.xml','reference_run.json')]
    if any(path.exists() for path in targets):
        raise ValueError('Reference output must not already exist')
    copied={}
    for name in ('tripinfo.xml','summary.xml'):
        origin=previous/'sumo'/name;target=scenario/'sumo'/name
        digest=sha256(origin);shutil.copyfile(origin,target)
        if sha256(target) != digest:raise ValueError('Reference copy verification failed')
        copied[name]=digest
    payload=dict(source)
    payload['reference_reuse']=dict(passed=True,source=str(previous/'sumo/reference_run.json'),
        current_config=str(cfg),current_config_sha256=sha256(cfg),selected_demand_sha256=sha256(scenario/'sumo/selected.rou.xml'),
        copied_output_sha256=copied,interpretation='Identical selected demand, source input hashes, effective options and SUMO version verified. The previous SUMO execution is reused; no new reference execution occurred.')
    (scenario/'sumo/reference_run.json').write_text(json.dumps(payload,indent=2)+'\n')
    print(json.dumps(payload['reference_reuse'],indent=2),flush=True)
    return payload


def summarize(scenario):
    scenario = Path(scenario).resolve()
    durations, unfinished, vaporized, delayed = [], 0, 0, 0
    total_delay = total_distance = 0.0
    trips = scenario / "sumo/tripinfo.xml"
    for _, e in ET.iterparse(trips, events=("end",)):
        if e.tag == "tripinfo":
            arrival = float(e.get("arrival", "-1"))
            if e.get("vaporized", ""):
                vaporized += 1
            if arrival < 0:
                unfinished += 1
            else:
                durations.append(float(e.get("duration")))
                total_distance += float(e.get("routeLength", "0"))
            delay = float(e.get("departDelay", "0"))
            total_delay += delay
            delayed += delay > 0
            e.clear()
    last = {}
    for _, e in ET.iterparse(scenario / "sumo/summary.xml", events=("end",)):
        if e.tag == "step":
            last = dict(e.attrib)
            e.clear()
    with open(scenario / "vehicle_map.jsonl") as f:
        selected = sum(1 for _ in f)
    duration_sum = sum(durations)
    return {"selected_vehicles": selected, "completed_tripinfo_records": len(durations),
            "unfinished_tripinfo_records": unfinished, "vaporized_tripinfo_records": vaporized,
            "not_inserted_by_horizon": selected - int(last.get("inserted", "0")),
            "mean_duration_seconds": statistics.fmean(durations) if durations else None,
            "median_duration_seconds": statistics.median(durations) if durations else None,
            "mean_departure_delay_seconds": total_delay / (len(durations) + unfinished) if durations or unfinished else None,
            "vehicles_with_delayed_insertion": delayed,
            "distance_over_total_travel_time_mps": total_distance / duration_sum if duration_sum else None,
            "final_summary_step": last}


def run_reference(scenario, binary="sumo"):
    scenario = Path(scenario).resolve()
    cfg = scenario / "sumo/reference.sumocfg"
    version = subprocess.run([binary, "--version"], check=True, capture_output=True, text=True).stdout
    cmd = [binary, "-c", str(cfg), "--no-step-log", "true"]
    log = scenario / "sumo/reference.log"
    print(f"Running SUMO reference; log: {log}", flush=True)
    start = time.monotonic()
    with open(log, "w") as f:
        result = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT)
    payload = {"command": cmd, "sumo_version": version.strip(), "returncode": result.returncode,
               "wall_seconds": time.monotonic() - start,
               "input_sha256": {str(p): sha256(p) for p in [cfg, scenario / "sumo/selected.rou.xml"]}}
    # Include source network/additional files in the reproducibility record.
    root = ET.parse(cfg).getroot()
    for tag in ("net-file", "additional-files"):
        value = root.find(f"input/{tag}")
        if value is not None:
            for path in value.get("value").split(","):
                p = Path(path)
                payload["input_sha256"][str(p)] = sha256(p)
    if result.returncode == 0:
        payload["results"] = summarize(scenario)
        payload['output_sha256'] = {name: sha256(scenario/'sumo'/name) for name in ('tripinfo.xml','summary.xml')}
    (scenario / "sumo/reference_run.json").write_text(json.dumps(payload, indent=2) + "\n")
    if result.returncode:
        raise RuntimeError(f"SUMO exited {result.returncode}; see {log}")
    print(json.dumps(payload["results"], indent=2), flush=True)
    return payload


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--scenario", required=True, type=Path)
    p.add_argument("--sumo-binary", default="sumo")
    p.add_argument('--reuse',type=Path,help='Reuse a completed scenario only after demand, input and effective-option checks')
    args = p.parse_args()
    if args.reuse:
        reuse_reference(args.scenario,args.reuse,args.sumo_binary)
    else:
        run_reference(args.scenario, args.sumo_binary)


if __name__ == "__main__":
    main()
