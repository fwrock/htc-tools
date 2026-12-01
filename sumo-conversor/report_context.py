"""Bind optional historical results and route-audit evidence to a comparison."""
import csv
import hashlib
import json
import math
from pathlib import Path
from run_reference import sha256


def _fingerprints(info):
    paths = [Path(p) for p in info.get("files", [])]
    if not paths or any(not p.is_file() for p in paths):
        return None
    return sorted(hashlib.sha256(p.read_bytes()).hexdigest() for p in paths)


def previous_comparison(path, report, rows):
    path = Path(path)
    previous = json.loads(path.read_text())
    if not isinstance(previous, dict) or not isinstance(previous.get("metrics"), dict):
        raise ValueError("Previous comparison must be a comparison.json report")
    changes = []
    for metric, label in (("duration", "Travel-time MAE"), ("routeLength", "Distance MAE")):
        old = previous["metrics"].get(metric, {}).get("mae")
        new = report["metrics"][metric]["mae"]
        if old is not None and (isinstance(old, bool) or not isinstance(old, (int, float)) or
                                not math.isfinite(old) or old < 0):
            raise ValueError(f"Invalid previous {metric} MAE")
        changes.append({"metric": metric, "label": label, "unit": report["metrics"][metric]["unit"],
                        "previous": old, "current": new,
                        "percent_reduction": 100 * (old-new) / old if old and new is not None else None})
    cohort = None
    csv_path = path.parent / "vehicles.csv"
    if csv_path.is_file():
        with csv_path.open(newline="") as stream:
            old_ids = {r["vehicle_id"] for r in csv.DictReader(stream)}
        cohort = old_ids == {r["vehicle_id"] for r in rows}
    old_inputs = previous.get("inputs", {}).get("reference", {})
    new_inputs = report["inputs"]["reference"]
    a, b = _fingerprints(old_inputs), _fingerprints(new_inputs)
    return {"source": str(path.resolve()), "download": "previous-comparison.json", "generated_utc": previous.get("generated_utc"),
            "paired_completed_vehicles": previous.get("paired_completed_vehicles"),
            "same_vehicle_cohort": cohort, "reference_files_identical": a == b if a and b else None,
            "previous_reference_mean_duration": previous["metrics"].get("duration", {}).get("reference_mean"),
            "current_reference_mean_duration": report["metrics"]["duration"]["reference_mean"],
            "changes": changes,
            "interpretation": "Descriptive before/after comparison. A changed reference baseline or cohort prevents attributing the error change solely to candidate changes."}


def route_audit(path, report, rows):
    path = Path(path)
    audit = json.loads(path.read_text())
    candidate = report["inputs"]["candidate"]
    source = audit.get("candidate_input", {})
    if ({str(Path(p).resolve()) for p in source.get("files", [])} !=
            {str(Path(p).resolve()) for p in candidate["files"]} or
            source.get("simulation_ids") != candidate.get("simulation_ids")):
        raise ValueError("Route audit does not match this candidate's files and simulation IDs")
    details = audit.get("details", [])
    if (audit.get("vehicles") != len(details) or
            len({r["vehicle_id"] for r in details}) != len(details) or
            {r["vehicle_id"] for r in details} != {r["vehicle_id"] for r in rows}):
        raise ValueError("Route audit does not cover this comparison's vehicle cohort")
    checked = bool(details) and all(r.get("completed") and r.get("entry_sequence_matches") and
        r.get("exit_sequence_matches") and r.get("departure_position_matches") and
        isinstance(r.get("reported_distance_error_m"), (int, float)) and
        math.isfinite(r["reported_distance_error_m"]) and abs(r["reported_distance_error_m"]) <= 1e-6
        for r in details)
    if checked != audit.get("passed"):
        raise ValueError("Route audit verdict is inconsistent with its per-vehicle evidence")
    return {k: v for k, v in audit.items() if k not in ("details", "candidate_input")} | {
        "source": str(path.resolve()), "download": "route-audit.json",
        "evidence_binding": "Candidate file paths, simulation IDs and vehicle cohort verified; audit is previously recorded evidence."}


def traffic_control_audit(path, report):
    path = Path(path)
    audit = json.loads(path.read_text())
    source, candidate = audit.get("candidate_input",{}), report["inputs"]["candidate"]
    if ({str(Path(p).resolve()) for p in source.get("files",[])} !=
            {str(Path(p).resolve()) for p in candidate["files"]} or
            source.get("simulation_ids") != candidate.get("simulation_ids")):
        raise ValueError("Traffic-control audit does not match this candidate's files and simulation IDs")
    expected = not audit.get("errors") and not audit.get("missing_controller_ids")
    if audit.get("passed") != expected or audit.get("configured_controllers") != (report.get("scenario_parity") or {}).get("statistics",{}).get("htc_signal_controllers"):
        raise ValueError("Traffic-control audit verdict or controller inventory is inconsistent")
    return {k:v for k,v in audit.items() if k != "candidate_input"} | {
        "source":str(path.resolve()),"download":"traffic-control-audit.json"}


def detector_geometry_audit(path, report, scenario):
    audit = json.loads(Path(path).read_text())
    if scenario is None:
        raise ValueError("Detector geometry evidence requires --scenario")
    cfg = Path(scenario).resolve() / "sumo/reference.sumocfg"
    scenario = Path(scenario).resolve()
    stats = (report.get("scenario_parity") or {}).get("statistics", {})
    if (Path(audit.get("reference_config", "")).resolve() != cfg or
            audit.get("reference_config_sha256") != sha256(cfg) or
            audit.get("native_detectors") != stats.get("htc_signal_detectors")):
        raise ValueError("Detector geometry audit does not match this scenario")
    paths = [scenario/'detector_map.json',*sorted((scenario/'data').glob('links_*.json'))]
    hashes = {str(item.relative_to(scenario)):sha256(item) for item in paths}
    if audit.get('native_input_sha256') != hashes:
        raise ValueError("Detector geometry audit does not match the native detector inputs")
    expected = not audit.get("mismatches") and audit.get("matched_detectors") == audit.get("native_detectors")
    if audit.get("passed") != expected:
        raise ValueError("Detector geometry verdict is inconsistent")
    return {k:v for k,v in audit.items() if k != "mismatches"} | {
        "source":str(Path(path).resolve()),"download":"detector-geometry-audit.json"}


def markdown_context(report):
    lines = []
    previous = report.get("previous_comparison")
    if previous:
        lines += ["", "## Before and after", "", "| Error | Previous | Current |", "|---|---:|---:|"]
        for item in previous["changes"]:
            fmt = lambda value: "Unavailable" if value is None else f"{value:,.3f} {item['unit']}"
            lines.append(f"| {item['label']} | {fmt(item['previous'])} | {fmt(item['current'])} |")
        lines += ["", previous["interpretation"], "",
                  f"Same vehicle cohort: {previous['same_vehicle_cohort']}. Reference files identical: {previous['reference_files_identical']}."]
    audit = report.get("route_audit")
    if audit:
        maximum = audit['distance_max_absolute_error_m']
        lines += ["", "## Imported physical path audit", "",
                  f"Verdict: {'passed' if audit['passed'] else 'not passed'} for {audit['vehicles']:,} vehicles.",
                  f"Entry mismatches: {audit['entry_sequence_mismatches']}; exit mismatches: {audit['exit_sequence_mismatches']}; departure-position mismatches: {audit['departure_position_mismatches']}.",
                  f"Maximum distance accounting error: {format(maximum, '.3g') + ' m' if maximum is not None else 'Unavailable'}.", "",
                  "This checks HTC against the imported geometry; it does not establish identical SUMO lane paths or traffic behavior.",
                  "[Full audit evidence](route-audit.json)."]
    controls = report.get("traffic_control_audit")
    if controls:
        reason_text = "; ".join(f"{dict(strategic='Route preparation',mobil='Discretionary').get(reason,reason)}: {count:,}" for reason,count in controls['lane_change_reasons'].items())
        lines += ["", "## Current traffic-control execution", "",
            f"Control audit: {'passed' if controls['passed'] else 'not passed'}. Controllers observed: {controls['observed_controllers']:,}/{controls['configured_controllers']:,}; configured detectors: {controls['configured_detectors']:,}.",
            f"Checked stage intervals: {controls['checked_stage_intervals']:,}; actuated intervals extended beyond minimum: {controls['actuated_intervals_extended_beyond_minimum']:,}.",
            f"Lane changes: {controls['lane_changes']:,}; reasons: {reason_text}.",
            controls['interpretation'], "[Control audit evidence](traffic-control-audit.json)."]
    geometry = report.get("detector_geometry_audit")
    if geometry:
        lines += ["", "## Live SUMO detector geometry", "",
            f"Geometry audit: {'passed' if geometry['passed'] else 'not passed'}. Matched {geometry['matched_detectors']:,}/{geometry['native_detectors']:,} instantiated logical sensors; {geometry['upstream_native_detectors']:,} use upstream lanes.",
            f"Explicitly omitted source sensors: {geometry['omitted_detectors']:,}.",
            geometry['interpretation'], "[Geometry audit evidence](detector-geometry-audit.json)."]
    return lines
