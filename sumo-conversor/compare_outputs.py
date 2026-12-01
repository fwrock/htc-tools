#!/usr/bin/env python3
"""Compare SUMO tripinfo with HTC sumo_tripinfo events and generate reviewable reports."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import gzip
import json
import math
from pathlib import Path
import shutil
import statistics
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comparison_report import charts, enrich, render_html
from report_context import detector_geometry_audit, traffic_control_audit, previous_comparison, route_audit, markdown_context

METRICS = {
    "duration": "s", "depart": "s", "arrival": "s", "routeLength": "m",
    "waitingTime": "s", "timeLoss": "s", "departDelay": "s", "meanSpeed": "m/s",
    "waitingCount": "count", "stopTime": "s", "arrivalSpeed": "m/s", "departSpeed": "m/s",
    "rerouteNo": "count",
}


def open_text(path):
    return gzip.open(path, "rt", encoding="utf-8") if str(path).endswith(".gz") else open(path, encoding="utf-8")


def truth(value):
    return str(value).lower() in ("true", "1", "yes")


def number(data, key):
    value = data.get(key)
    if value is None or value == "":
        return None
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"Nonfinite {key}: {data}")
    return value


def normalize(data, source_id):
    values = {k: number(data, k) for k in METRICS if k != "meanSpeed"}
    for required in ("depart", "arrival", "duration"):
        if values[required] is None:
            raise ValueError(f"Vehicle {source_id}: required tripinfo field {required!r} is missing")
    if values["duration"] < 0 and values["depart"] >= 0:
        raise ValueError(f"Vehicle {source_id}: negative duration")
    vaporized = str(data.get("vaporized", "")).lower() not in ("", "false", "0", "none")
    reason = data.get("completion_reason", "")
    if values["depart"] < 0:
        status = "not_departed"
    elif values["arrival"] < 0 or truth(data.get("horizon_truncated", False)):
        status = "unfinished"
    elif vaporized or data.get("reached_destination") is not None and not truth(data["reached_destination"]):
        status = "failed"
    elif reason in ("actor_destructed_before_completion", "route_not_found", "no_route"):
        status = "failed"
    elif data.get("destination") is not None and data.get("final_node") is not None and str(data["destination"]) != str(data["final_node"]):
        status = "failed"
    else:
        status = "completed"
    values["meanSpeed"] = (values["routeLength"] / values["duration"]
                           if values["routeLength"] is not None and values["duration"] > 0 else None)
    return {"id": str(source_id), "status": status, "completion_reason": reason, **values}


def sumo_records(path):
    with open_text(path) as f:
        context = ET.iterparse(f, events=("start", "end"))
        _, root = next(context)
        for event, e in context:
            if event == "end" and e.tag == "tripinfo":
                yield dict(e.attrib)
                root.clear()


def input_files(path, fmt):
    path = Path(path)
    if not path.exists():
        raise ValueError(f"Input does not exist: {path}")
    if path.is_file():
        files = [path]
    else:
        patterns = {"parquet": ("*.parquet",), "jsonl": ("*.jsonl", "*.jsonl.gz"),
                    "csv": ("*.csv",), "json": ("*.json",), "sumo": ("*.xml", "*.xml.gz")}
        files = sorted({p for pattern in patterns.get(fmt, ("*.parquet", "*.jsonl", "*.jsonl.gz")) for p in path.rglob(pattern)})
    if not files:
        raise ValueError(f"No report files found in {path}")
    if fmt == "auto":
        kinds = set()
        for file in files:
            name = file.name.removesuffix(".gz")
            kinds.add("sumo" if name.endswith(".xml") else Path(name).suffix.removeprefix("."))
        if len(kinds) != 1:
            raise ValueError("Input contains mixed formats; select --candidate-format or a single report directory")
        fmt = kinds.pop()
    if fmt not in ("parquet", "jsonl", "json", "csv", "sumo"):
        raise ValueError(f"Unsupported input format {fmt}")
    return files, fmt


def event_records(files, fmt, parquet_event_types=None):
    for path in files:
        if fmt == "parquet":
            try:
                import pyarrow.parquet as pq
            except ImportError:
                raise ValueError("Parquet needs pyarrow: pip install -r requirements-comparison.txt") from None
            file = pq.ParquetFile(path)
            desired = {"event_type", "data", "entity_id", "simulation_id", "scenario_id", "capacity_data_v1", "tick", "lamport_tick"}
            columns = [c for c in file.schema_arrow.names if c in desired]
            if "data" not in columns:
                raise ValueError(f"Not an HTC event Parquet file (no data column): {path}")
            for batch in file.iter_batches(batch_size=8192, columns=columns):
                if parquet_event_types is not None and 'event_type' in columns:
                    import pyarrow as pa
                    import pyarrow.compute as pc
                    labels=batch.column('event_type')
                    selected=pc.is_in(labels,value_set=pa.array([*parquet_event_types,'']))
                    batch=batch.filter(pc.or_(selected,pc.is_null(labels)))
                for row in batch.to_pylist():
                    typed = row.pop('capacity_data_v1', None)
                    if typed is not None:
                        if row.get('data') is not None:
                            raise ValueError('Ambiguous HTC Parquet payload: both JSON and typed capacity data')
                        row['data'] = typed
                    yield row
        elif fmt == "sumo":
            yield from sumo_records(path)
        else:
            with open_text(path) as f:
                if fmt == "csv":
                    yield from csv.DictReader(f)
                elif fmt == "jsonl":
                    for line in f:
                        if line.strip():
                            yield json.loads(line)
                else:
                    value = json.load(f)
                    yield from value if isinstance(value, list) else [value]


def read_map(path):
    reverse, expected = {}, set()
    if path is None:
        return reverse, expected
    with open_text(path) as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            source, target = str(row["sumo_id"]), str(row["htc_id"])
            if target in reverse or source in expected:
                raise ValueError("Vehicle map must be bijective; duplicate vehicle identity")
            reverse[target] = source
            expected.add(source)
    if not expected:
        raise ValueError("Vehicle map is empty")
    return reverse, expected


def read_trips(path, fmt="auto", reverse=None, simulation_id=None, ids_are_sumo=False):
    files, fmt = input_files(path, fmt)
    trips, runs, duplicates, unmapped = {}, set(), 0, 0
    reverse = reverse or {}
    for row in event_records(files, fmt, parquet_event_types={'sumo_tripinfo'}):
        if simulation_id is not None and str(row.get("simulation_id", "")) != simulation_id:
            continue
        payload = row.get("data", row)
        if isinstance(payload, str):
            payload = json.loads(payload)
        if not isinstance(payload, dict):
            raise ValueError("Expected an object in the HTC event data field")
        label = row.get("event_type") or payload.get("event_type")
        if label is not None and label != "sumo_tripinfo":
            continue
        if fmt != "sumo" and label is None and "duration" not in payload:
            continue
        if payload.get("vehicle_type", "car").lower() != "car":
            continue
        runs.add(str(row.get("simulation_id", "<unspecified>")))
        if len(runs) > 1:
            raise ValueError("Reports contain multiple simulation_id values; isolate one run with --simulation-id")
        ident = payload.get("vehicle_id", payload.get("car_id", payload.get("id", row.get("entity_id"))))
        if ident is None:
            raise ValueError("Tripinfo record has no vehicle ID")
        ident = str(ident)
        if fmt != "sumo" and not ids_are_sumo:
            ident = ident.removeprefix("htcaid_car_")
            if reverse:
                if ident in reverse:
                    ident = reverse[ident]
                else:
                    ident = f"unmapped_htc:{ident}"
                    unmapped += 1
        trip = normalize(payload, ident)
        if ident in trips:
            if trips[ident] != trip:
                raise ValueError(f"Conflicting tripinfo records for vehicle {ident}; do not mix runs or journeys")
            duplicates += 1
        else:
            trips[ident] = trip
    if not trips:
        raise ValueError(f"No car tripinfo records in {path}; enable HTC sumo_tripinfo reporting (trajectory-only reports cannot supply trip durations)")
    return trips, {"format": fmt, "files": [str(p.resolve()) for p in files],
                   "simulation_ids": sorted(runs), "identical_duplicate_records": duplicates,
                   "unmapped_htc_records": unmapped}


def errors(pairs):
    if not pairs:
        return {"n": 0, "reference_mean": None, "candidate_mean": None, "bias": None,
                "mae": None, "rmse": None, "max_absolute_error": None, "mape_percent": None,
                "mape_n": 0, "wape_percent": None}
    diffs = [b - a for a, b in pairs]
    relative = [abs(b - a) / abs(a) for a, b in pairs if a != 0]
    denominator = sum(abs(a) for a, _ in pairs)
    return {"n": len(pairs), "reference_mean": statistics.fmean(a for a, _ in pairs),
            "candidate_mean": statistics.fmean(b for _, b in pairs), "bias": statistics.fmean(diffs),
            "mae": statistics.fmean(abs(e) for e in diffs),
            "rmse": math.sqrt(statistics.fmean(e * e for e in diffs)),
            "max_absolute_error": max(abs(e) for e in diffs),
            "mape_percent": 100 * statistics.fmean(relative) if relative else None,
            "mape_n": len(relative), "wape_percent": 100 * sum(abs(e) for e in diffs) / denominator if denominator else None}


def compare(reference, candidate, expected=None):
    expected = expected or set()
    cohort = set(reference) | set(candidate) | expected
    rows, transition = [], Counter()
    metric_pairs = {k: [] for k in METRICS}
    for ident in sorted(cohort):
        a, b = reference.get(ident), candidate.get(ident)
        sa, sb = a["status"] if a else "missing", b["status"] if b else "missing"
        transition[f"{sa} -> {sb}"] += 1
        row = {"vehicle_id": ident, "reference_status": sa, "candidate_status": sb,
               "expected_vehicle": ident in expected if expected else None,
               "reference_completion_reason": a["completion_reason"] if a else "",
               "candidate_completion_reason": b["completion_reason"] if b else ""}
        comparable = sa == sb == "completed"
        for key in METRICS:
            x, y = a.get(key) if a else None, b.get(key) if b else None
            row[f"reference_{key}"] = x
            row[f"candidate_{key}"] = y
            row[f"delta_{key}"] = y - x if comparable and x is not None and y is not None else None
            if comparable and x is not None and y is not None:
                metric_pairs[key].append((x, y))
        rows.append(row)
    return {"cohort_size": len(cohort), "expected_vehicle_count": len(expected) if expected else None,
            "reference": dict(Counter(t["status"] for t in reference.values())),
            "candidate": dict(Counter(t["status"] for t in candidate.values())),
            "reference_missing_from_expected": len(expected - reference.keys()) if expected else None,
            "candidate_missing_from_expected": len(expected - candidate.keys()) if expected else None,
            "reference_unexpected": len(reference.keys() - expected) if expected else None,
            "candidate_unexpected": len(candidate.keys() - expected) if expected else None,
            "matched_vehicle_records": len(reference.keys() & candidate.keys()),
            "paired_completed_vehicles": transition["completed -> completed"],
            "status_transitions": dict(transition),
            "metrics": {k: {"unit": METRICS[k], **errors(p)} for k, p in metric_pairs.items()}}, rows


def formatted(value):
    return "—" if value is None else f"{value:,.3f}" if isinstance(value, float) else str(value)


def write_reports(out, report, rows):
    out.mkdir(parents=True, exist_ok=True)
    enrich(report, rows)
    report["figures"] = charts(out, rows)
    (out / "comparison.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    with open(out / "vehicles.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    lines = ["# Simulation output comparison", "", f"Reference: SUMO. Candidate: {report['candidate_label']}.", "",
             f"Cohort: {report['cohort_size']:,} vehicles; matched records: {report['matched_vehicle_records']:,}; "
             f"completed in both: {report['paired_completed_vehicles']:,}.", "",
             "## Measured findings", "", *[f"- {finding}" for finding in report["findings"]], "",
             f"Numeric criteria: {report['assessment']['numeric_criteria']}. Model parity: {report['assessment']['model_parity']}.", "",
             f"Paired coverage: {formatted(report['diagnostics']['paired_coverage_percent'])}% of the comparison cohort. "
             f"Completion-status disagreements: {report['diagnostics']['completion_status_disagreements']} vehicle IDs.", "",
             *markdown_context(report), "",
             "## Completion and coverage", "", "| Status | SUMO | Candidate |", "|---|---:|---:|"]
    for status in ("completed", "unfinished", "failed", "not_departed"):
        lines.append(f"| {status} | {report['reference'].get(status, 0)} | {report['candidate'].get(status, 0)} |")
    lines.append(f"| missing record | {report['diagnostics']['reference_missing_records']} | {report['diagnostics']['candidate_missing_records']} |")
    if report["assessment"]["checks"]:
        lines.extend(["", "## Numeric acceptance criteria", "", "| Criterion | Measured | Rule | Met |", "|---|---:|---|---|"])
        for check in report["assessment"]["checks"]:
            lines.append(f"| {check['label']} | {formatted(check['value'])} {check['unit']} | {check['operator']} {check['limit']} {check['unit']} | {check['met']} |")
    if report["figures"]:
        lines.extend(["", "## Diagnostic plots", "", "![Travel-time diagnostics](figures/trip_diagnostics.png)", "",
                      "[Export SVG](figures/trip_diagnostics.svg). Statistics use every paired completed trip; scatter plots may be sampled."])
    for key in ("expected_vehicle_count", "reference_missing_from_expected", "candidate_missing_from_expected",
                "reference_unexpected", "candidate_unexpected"):
        if report[key] is not None:
            lines.extend(["", f"{key.replace('_', ' ')}: {report[key]}"])
    lines.extend(["", "## Paired completed trips", "", "Errors are candidate − SUMO. Each metric uses only vehicles completed in both with both values present.", "",
                  "| Metric | Unit | N | SUMO mean | Candidate mean | Bias | MAE | RMSE | MAPE % |",
                  "|---|---|---:|---:|---:|---:|---:|---:|---:|"])
    for key, value in report["metrics"].items():
        lines.append("| " + " | ".join([key, value["unit"], *[formatted(value[k]) for k in
                     ("n", "reference_mean", "candidate_mean", "bias", "mae", "rmse", "mape_percent")]]) + " |")
    lines.extend(["", "## Completion transitions", "", "| SUMO → Candidate | Vehicles |", "|---|---:|"])
    for status, count in sorted(report["status_transitions"].items()):
        lines.append(f"| {status} | {count} |")
    lines.extend(["", "## Largest travel-time errors", "", "| Vehicle | SUMO duration (s) | Candidate duration (s) | Delta (s) |", "|---|---:|---:|---:|"])
    worst = sorted((r for r in rows if r["delta_duration"] is not None), key=lambda r: abs(r["delta_duration"]), reverse=True)[:20]
    for row in worst:
        # IDs can contain punctuation; HTML escaping also protects the HTML rendering below.
        ident = str(row["vehicle_id"]).replace("|", "\\|").replace("\n", " ")
        lines.append("| " + " | ".join([ident, formatted(row["reference_duration"]),
                     formatted(row["candidate_duration"]), formatted(row["delta_duration"])]) + " |")
    lines.extend(["", "## Interpretation", "",
        "- Missing records are not assumed to be completed, unfinished or never inserted. Inspect reporting and insertion logs.",
        "- Unfinished/censored and failed trips are excluded from paired errors and retained in coverage counts and vehicles.csv.",
        "- meanSpeed is routeLength / duration, including stopped time; it is not trajectory speed RMSE.",
        "- MAPE excludes zero-reference values; comparison.json gives its denominator and WAPE. Missing optional metrics stay unavailable.",
        "- Matching trip statistics alone does not establish trajectory, route, signal or physical-model equivalence.",
        "- This report compares one run pair, not statistical confidence across random seeds."])
    for warning in report["warnings"]:
        lines.append(f"- {warning}")
    if report.get("notes"):
        lines.extend(["", "## Run notes", "", *[f"- {note}" for note in report["notes"]]])
    lines.extend(["", "## Inputs", "", "```json", json.dumps(report["inputs"], indent=2), "```", ""])
    text = "\n".join(lines)
    (out / "REPORT.md").write_text(text)
    (out / "REPORT.html").write_text(render_html(report, rows, out, formatted))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sumo", required=True, type=Path, help="Reference tripinfo.xml or .xml.gz")
    p.add_argument("--candidate", "--htc", dest="candidate", required=True, type=Path,
                   help="HTC JSONL/Parquet file or directory; or a second SUMO tripinfo file")
    p.add_argument("--candidate-format", choices=("auto", "parquet", "jsonl", "json", "csv", "sumo"), default="auto")
    p.add_argument("--candidate-label", default="HTC")
    p.add_argument("--title", default="SUMO / HTC simulation comparison")
    p.add_argument("--previous-comparison", type=Path, help="Earlier comparison.json for a descriptive before/after view")
    p.add_argument("--traffic-control-audit", type=Path, help="Native controller/lane execution audit for this run")
    p.add_argument("--detector-geometry-audit", type=Path, help="Live SUMO detector position audit for this scenario")
    p.add_argument("--route-audit", type=Path, help="audit_import.py JSON; must match the current run and vehicle cohort")
    p.add_argument("--note", action="append", default=[], help="Add a run/provenance note to the report; repeatable")
    p.add_argument("--scenario", type=Path, help="Converted scenario; loads vehicle_map.jsonl and parity_report.json")
    p.add_argument("--vehicle-map", type=Path, help="Override SUMO ↔ HTC JSONL vehicle map")
    p.add_argument("--ids-are-sumo", action="store_true", help="Candidate already uses original SUMO vehicle IDs")
    p.add_argument("--simulation-id", help="Select one HTC simulation_id/run; reject mixed runs by default")
    p.add_argument("--max-duration-mae", type=float, help="Optional numeric criterion, seconds")
    p.add_argument("--max-duration-p95-error", type=float, help="Optional P95 absolute duration error limit, seconds")
    p.add_argument("--min-paired-coverage", type=float, help="Optional minimum paired completions / union cohort, percent")
    p.add_argument("--max-completion-gap", type=int, help="Optional absolute completed-count difference limit, vehicles")
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args(argv)
    limits = {"max_duration_mae_seconds": args.max_duration_mae,
              "max_duration_p95_absolute_seconds": args.max_duration_p95_error,
              "min_paired_coverage_percent": args.min_paired_coverage,
              "max_completion_gap_vehicles": args.max_completion_gap}
    if any(not math.isfinite(v) or v < 0 for v in limits.values() if v is not None):
        p.error("Numeric criteria must be finite and nonnegative")
    if args.min_paired_coverage is not None and args.min_paired_coverage > 100:
        p.error("min-paired-coverage cannot exceed 100 percent")
    try:
        map_path = args.vehicle_map or (args.scenario / "vehicle_map.jsonl" if args.scenario else None)
        reverse, expected = read_map(map_path)
        reference, reference_input = read_trips(args.sumo, "sumo", ids_are_sumo=True)
        candidate, candidate_input = read_trips(args.candidate, args.candidate_format, reverse,
                                                args.simulation_id, args.ids_are_sumo)
        report, rows = compare(reference, candidate, expected)
        warnings = []
        if not expected:
            warnings.append("No expected-demand map supplied; vehicles absent from both outputs cannot be counted.")
        if not reverse and candidate_input["format"] != "sumo" and not args.ids_are_sumo:
            warnings.append("No HTC ID map supplied. IDs are compared literally after removing htcaid_car_; supply --scenario for converted inputs.")
        if not report["paired_completed_vehicles"]:
            warnings.append("No paired completed vehicles: error metrics are unavailable, not zero.")
        if report["matched_vehicle_records"] < max(len(reference), len(candidate)):
            warnings.append("Vehicle coverage differs between outputs; paired errors exclude unmatched vehicles.")
        if candidate_input["unmapped_htc_records"]:
            warnings.append("Unmapped HTC identities are kept separate; they are never guessed to match numeric SUMO IDs.")
        parity = None
        if args.scenario and (args.scenario / "parity_report.json").exists():
            parity = json.loads((args.scenario / "parity_report.json").read_text())
            if not parity.get("strict_validation_ready", False):
                warnings.append("The scenario parity report has unresolved model differences; this comparison is not a validation pass.")
        if args.sumo.resolve() == args.candidate.resolve():
            warnings.append("Reference and candidate paths are identical: this is a comparator self-check, not independent simulator validation.")
        report.update(candidate_label=args.candidate_label, title=args.title, generated_utc=datetime.now(timezone.utc).isoformat(),
                      inputs={"reference": reference_input, "candidate": candidate_input,
                              "vehicle_map": str(map_path.resolve()) if map_path else None},
                      warnings=warnings, scenario_parity=parity, notes=args.note,
                      thresholds={k: v for k, v in limits.items() if v is not None})
        if args.previous_comparison:
            report["previous_comparison"] = previous_comparison(args.previous_comparison, report, rows)
        if args.traffic_control_audit:
            report["traffic_control_audit"] = traffic_control_audit(args.traffic_control_audit,report)
        if args.route_audit:
            report["route_audit"] = route_audit(args.route_audit, report, rows)
        if args.detector_geometry_audit:
            report["detector_geometry_audit"] = detector_geometry_audit(args.detector_geometry_audit, report, args.scenario)
        if args.scenario and (args.scenario / "scenario_metadata.json").is_file():
            metadata = json.loads((args.scenario / "scenario_metadata.json").read_text())
            report["scenario_context"] = {"name": metadata.get("name"),
                "configuration": metadata.get("configuration", {}), "statistics": metadata.get("statistics", {})}
        out = args.output.resolve()
        if out.exists() and any(out.iterdir()):
            raise ValueError(f"Output must be empty: {out}")
        # Prevent report output from overwriting either input.
        if out in (args.sumo.resolve(), args.candidate.resolve()):
            raise ValueError("Report output must differ from simulation input paths")
        write_reports(out, report, rows)
        if args.traffic_control_audit:
            shutil.copyfile(args.traffic_control_audit,out / "traffic-control-audit.json")
        if args.detector_geometry_audit:
            shutil.copyfile(args.detector_geometry_audit,out / "detector-geometry-audit.json")
        if args.route_audit:
            shutil.copyfile(args.route_audit, out / "route-audit.json")
        if args.previous_comparison:
            shutil.copyfile(args.previous_comparison, out / "previous-comparison.json")
        print(f"Report: {out / 'REPORT.html'}")
        print(f"Matched vehicles: {report['matched_vehicle_records']}; paired completions: {report['paired_completed_vehicles']}")
        print(f"Travel-time MAE: {formatted(report['metrics']['duration']['mae'])} s; RMSE: {formatted(report['metrics']['duration']['rmse'])} s")
        return report
    except (ValueError, OSError, ImportError, ET.ParseError) as error:
        p.exit(1, f"Comparison failed: {error}\n")


if __name__ == "__main__":
    main()
