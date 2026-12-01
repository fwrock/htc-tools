import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("compare_outputs", ROOT / "compare_outputs.py")
compare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compare)


def trip(ident, duration=10, **kw):
    return compare.normalize({"depart": 0, "arrival": duration, "duration": duration,
                              "routeLength": 100, **kw}, ident)


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, payload):
        path = self.base / name
        path.write_text(payload)
        return path

    def test_detector_evidence_rejects_wrong_config_and_inconsistent_verdict(self):
        (self.base/'sumo').mkdir()
        cfg=self.write('sumo/reference.sumocfg','<configuration/>')
        detector_map=self.write('detector_map.json','{}')
        report={'scenario_parity':{'statistics':{'htc_signal_detectors':2}}}
        audit=dict(reference_config=str(cfg),reference_config_sha256=hashlib.sha256(cfg.read_bytes()).hexdigest(),
            native_input_sha256={'detector_map.json':hashlib.sha256(detector_map.read_bytes()).hexdigest()},
            native_detectors=2,matched_detectors=2,mismatches=[],passed=True)
        evidence=self.write('audit.json',json.dumps(audit))
        self.assertTrue(compare.detector_geometry_audit(evidence,report,self.base)['passed'])
        detector_map.write_text('{"changed":true}')
        with self.assertRaisesRegex(ValueError,'native detector inputs'):
            compare.detector_geometry_audit(evidence,report,self.base)
        detector_map.write_text('{}')
        evidence.write_text(json.dumps(dict(audit,matched_detectors=1)))
        with self.assertRaisesRegex(ValueError,'verdict'):
            compare.detector_geometry_audit(evidence,report,self.base)
        evidence.write_text(json.dumps(audit));cfg.write_text('<changed/>')
        with self.assertRaisesRegex(ValueError,'match'):
            compare.detector_geometry_audit(evidence,report,self.base)

    def test_exact_error_statistics_and_zero_mape_denominator(self):
        result = compare.errors([(10, 12), (20, 16)])
        self.assertEqual(result["bias"], -1)
        self.assertEqual(result["mae"], 3)
        self.assertAlmostEqual(result["rmse"], 10 ** 0.5)
        self.assertEqual(result["mape_percent"], 20)
        zero = compare.errors([(0, 2)])
        self.assertEqual(zero["n"], 1)
        self.assertEqual(zero["mape_n"], 0)
        self.assertIsNone(zero["mape_percent"])
        self.assertIsNone(zero["wape_percent"])

    def test_censored_missing_failed_and_absent_both_are_not_paired(self):
        a = {"ok": trip("ok"), "censored": trip("censored"), "missing": trip("missing"),
             "failed": trip("failed")}
        b = {"ok": trip("ok", 12), "censored": trip("censored", arrival=-1, horizon_truncated=True),
             "failed": trip("failed", reached_destination=False)}
        report, rows = compare.compare(a, b, {"ok", "censored", "missing", "failed", "absent"})
        self.assertEqual(report["paired_completed_vehicles"], 1)
        self.assertEqual(report["metrics"]["duration"]["mae"], 2)
        self.assertEqual(report["status_transitions"]["missing -> missing"], 1)
        self.assertEqual(report["candidate_missing_from_expected"], 2)
        self.assertIsNone(next(r for r in rows if r["vehicle_id"] == "censored")["delta_duration"])

    def test_id_mapping_does_not_guess_unmapped_numeric_ids(self):
        data = [{"event_type": "sumo_tripinfo", "simulation_id": "run", "data": {
            "vehicle_id": ident, "depart": 0, "arrival": 10, "duration": 10}}
            for ident in ("htcaid_car_100", "200")]
        file = self.write("events.jsonl", "\n".join(json.dumps(r) for r in data))
        trips, info = compare.read_trips(file, reverse={"100": "v0"})
        self.assertEqual(set(trips), {"v0", "unmapped_htc:200"})
        self.assertEqual(info["unmapped_htc_records"], 1)

    def test_multiple_runs_require_filter(self):
        rows = [{"simulation_id": run, "event_type": "sumo_tripinfo", "data": {
            "vehicle_id": "v0", "depart": 0, "arrival": 10, "duration": 10}} for run in ("a", "b")]
        file = self.write("events.jsonl", "\n".join(json.dumps(r) for r in rows))
        with self.assertRaisesRegex(ValueError, "multiple simulation_id"):
            compare.read_trips(file)
        trips, _ = compare.read_trips(file, simulation_id="b")
        self.assertEqual(len(trips), 1)

    def test_duplicate_identical_records_are_counted_conflicting_fail(self):
        row = {"vehicle_id": "v0", "depart": 0, "arrival": 10, "duration": 10}
        file = self.write("events.jsonl", json.dumps(row) + "\n" + json.dumps(row))
        _, info = compare.read_trips(file)
        self.assertEqual(info["identical_duplicate_records"], 1)
        file.write_text(json.dumps(row) + "\n" + json.dumps({**row, "duration": 12}))
        with self.assertRaisesRegex(ValueError, "Conflicting tripinfo"):
            compare.read_trips(file)

    def test_optional_metrics_stay_unavailable(self):
        a = trip("v0")
        a["waitingTime"] = None
        report, _ = compare.compare({"v0": a}, {"v0": trip("v0")})
        self.assertEqual(report["metrics"]["waitingTime"]["n"], 0)
        self.assertIsNone(report["metrics"]["waitingTime"]["mae"])

    def test_gzip_xml_sumo_flags_and_undeparted(self):
        file = self.base / "tripinfo.xml.gz"
        with gzip.open(file, "wt") as f:
            f.write('''<tripinfos><tripinfo id="a" depart="0" arrival="-1" duration="20"/>
                <tripinfo id="b" depart="0" arrival="10" duration="10" vaporized="end"/>
                <tripinfo id="c" depart="-1" arrival="-1" duration="-1"/></tripinfos>''')
        trips, _ = compare.read_trips(file)
        self.assertEqual([trips[k]["status"] for k in "abc"], ["unfinished", "failed", "not_departed"])

    def test_empty_or_trajectory_only_input_is_actionable_failure(self):
        file = self.write("events.jsonl", '{"event_type":"micro_update","data":{"car_id":"v0","velocity":10}}')
        with self.assertRaisesRegex(ValueError, "No car tripinfo"):
            compare.read_trips(file)

    def test_full_cli_report_maps_ids_loads_parity_and_escapes_html(self):
        source = self.write("tripinfo.xml", '<tripinfos><tripinfo id="v0" depart="0" arrival="10" duration="10" routeLength="100"/></tripinfos>')
        candidate = self.write("candidate.jsonl", json.dumps({"event_type": "sumo_tripinfo", "data": json.dumps({
            "vehicle_id": "200", "depart": 0, "arrival": 12, "duration": 12, "routeLength": 100})}))
        self.write("vehicle_map.jsonl", '{"sumo_id":"v0","htc_id":200}\n')
        self.write("parity_report.json", '{"strict_validation_ready":false}')
        out = self.base / "report"
        with contextlib.redirect_stdout(io.StringIO()):
            result = compare.main(["--sumo", str(source), "--htc", str(candidate), "--scenario", str(self.base),
                                   "--candidate-label", "<script>alert(1)</script>", "--output", str(out)])
        self.assertEqual(result["metrics"]["duration"]["mae"], 2)
        self.assertTrue(any("not a validation pass" in w for w in result["warnings"]))
        self.assertTrue({"comparison.json", "vehicles.csv", "REPORT.md", "REPORT.html"}.issubset({p.name for p in out.iterdir()}))
        self.assertNotIn("<script>", (out / "REPORT.html").read_text())
        self.assertIn("&lt;script&gt;", (out / "REPORT.html").read_text())
        audit = {"passed": True, "vehicles": 1, "physical_connectors": 0,
                 "entry_sequence_mismatches": 0, "exit_sequence_mismatches": 0,
                 "departure_position_mismatches": 0, "distance_max_absolute_error_m": 0,
                 "candidate_input": result["inputs"]["candidate"], "details": [{"vehicle_id": "v0",
                    "completed": True, "entry_sequence_matches": True, "exit_sequence_matches": True,
                    "departure_position_matches": True, "reported_distance_error_m": 0}]}
        audit_file = self.write("audit.json", json.dumps(audit))
        enriched = self.base / "enriched-report"
        with contextlib.redirect_stdout(io.StringIO()):
            updated = compare.main(["--sumo",str(source),"--htc",str(candidate),"--scenario",str(self.base),
                "--output",str(enriched),"--previous-comparison",str(out / "comparison.json"),
                "--route-audit",str(audit_file)])
        self.assertTrue(updated["previous_comparison"]["reference_files_identical"])
        self.assertTrue(updated["route_audit"]["passed"])
        self.assertTrue((enriched / "previous-comparison.json").is_file())
        self.assertTrue((enriched / "route-audit.json").is_file())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            compare.main(["--sumo", str(source), "--htc", str(candidate), "--output", str(out)])

    def test_no_paired_completion_metrics_are_null(self):
        report, _ = compare.compare({"v0": trip("v0")}, {"v1": trip("v1")})
        self.assertEqual(report["paired_completed_vehicles"], 0)
        self.assertIsNone(report["metrics"]["duration"]["rmse"])

    def test_report_percentiles_and_criteria_do_not_override_model_blockers(self):
        from comparison_report import enrich
        reference = {str(i): trip(str(i), 10) for i in range(3)}
        candidate = {str(i): trip(str(i), 10 + i * 10) for i in range(3)}
        report, rows = compare.compare(reference, candidate)
        report.update(thresholds={"max_duration_mae_seconds": 10,
                                 "max_duration_p95_absolute_seconds": 19,
                                 "min_paired_coverage_percent": 100},
                      scenario_parity={"strict_validation_ready": False})
        enrich(report, rows)
        self.assertEqual(report["diagnostics"]["p95_absolute_duration_error_seconds"], 19)
        self.assertEqual(report["assessment"]["numeric_criteria"], "met")
        self.assertEqual(report["assessment"]["model_parity"], "blocked")
        report["thresholds"]["max_duration_mae_seconds"] = 9
        enrich(report, rows)
        self.assertEqual(report["assessment"]["numeric_criteria"], "exceeded")

    def test_equal_completion_counts_can_hide_identity_mismatches(self):
        from comparison_report import enrich
        report, rows = compare.compare({"a": trip("a")}, {"b": trip("b")})
        report["thresholds"] = {"max_duration_mae_seconds": 1}
        enrich(report, rows)
        self.assertEqual(report["diagnostics"]["completion_count_delta"], 0)
        self.assertEqual(report["diagnostics"]["completion_status_disagreements"], 2)
        self.assertEqual(report["diagnostics"]["paired_coverage_percent"], 0)
        self.assertEqual(report["assessment"]["numeric_criteria"], "unavailable")

    def test_negative_and_nonfinite_acceptance_limits_rejected(self):
        for value in ("-1", "nan", "inf"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                compare.main(["--sumo", "unused.xml", "--htc", "unused.jsonl", "--output", "unused",
                              "--max-duration-mae", value])

    def test_typed_capacity_parquet_preserves_large_ids_and_generic_fallback(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        from compare_outputs import event_records
        file = self.base / "typed.parquet"
        payload = dict(vehicle_id=9007199254740993, link_id=2, flow_credit=.25)
        rows = [dict(event_type="meso_capacity_released", data=None, capacity_data_v1=payload),
                dict(event_type="custom", data='{"plugin":9}', capacity_data_v1=None)]
        pq.write_table(pa.Table.from_pylist(rows), file)
        actual = list(event_records([file], "parquet"))
        self.assertEqual(actual[0]['data'], payload)
        self.assertEqual(actual[1]['data'], '{"plugin":9}')
        filtered = list(event_records([file], "parquet", {'meso_capacity_released'}))
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]['data']['vehicle_id'], 9007199254740993)

    def test_parquet_event_reader(self):
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
        except ImportError:
            self.skipTest("Optional pyarrow not installed")
        file = self.base / "events.parquet"
        pq.write_table(pa.Table.from_pylist([{"event_type": "sumo_tripinfo", "simulation_id": "test",
                       "data": json.dumps({"vehicle_id": "100", "depart": 0, "arrival": 10, "duration": 10})}]), file)
        trips, info = compare.read_trips(file, reverse={"100": "v0"})
        self.assertEqual(trips["v0"]["duration"], 10)
        self.assertEqual(info["simulation_ids"], ["test"])
        rows=[{'event_type':label,'simulation_id':'test','data':json.dumps(payload)} for label,payload in (
            ('actor_placement',{'actor_type':'Link'}),
            (None,{'event_type':'sumo_tripinfo','vehicle_id':'100','depart':0,'arrival':10,'duration':10}),
            ('',{'event_type':'sumo_tripinfo','vehicle_id':'101','depart':0,'arrival':11,'duration':11}))]
        pq.write_table(pa.Table.from_pylist(rows),file)
        trips,_=compare.read_trips(file,ids_are_sumo=True)
        self.assertEqual(set(trips),{'100','101'})

    def test_previous_comparison_identifies_changed_baseline_and_cohort(self):
        from report_context import previous_comparison
        old, _ = compare.compare({"a": trip("a", 10)}, {"a": trip("a", 12)})
        new, rows = compare.compare({"a": trip("a", 20)}, {"a": trip("a", 21)})
        a = self.write("old.xml", "old reference")
        b = self.write("new.xml", "new reference")
        old["inputs"] = {"reference": {"files": [str(a)]}}
        new["inputs"] = {"reference": {"files": [str(b)]}}
        path = self.write("comparison.json", json.dumps(old))
        self.write("vehicles.csv", "vehicle_id\na\n")
        result = previous_comparison(path, new, rows)
        self.assertTrue(result["same_vehicle_cohort"])
        self.assertFalse(result["reference_files_identical"])
        self.assertEqual(result["changes"][0]["percent_reduction"], 50)
        self.assertEqual(result["previous_reference_mean_duration"], 10)
        old["metrics"]["duration"]["mae"] = 0
        path.write_text(json.dumps(old))
        self.assertIsNone(previous_comparison(path, new, rows)["changes"][0]["percent_reduction"])

    def test_route_audit_requires_matching_inputs_and_consistent_per_vehicle_evidence(self):
        from report_context import route_audit
        report, rows = compare.compare({"a": trip("a")}, {"a": trip("a")})
        candidate = {"files": [str(self.base / "events.jsonl")], "simulation_ids": ["run"]}
        report["inputs"] = {"candidate": candidate}
        details = [{"vehicle_id": "a", "completed": True, "entry_sequence_matches": True,
                    "exit_sequence_matches": True, "departure_position_matches": True,
                    "reported_distance_error_m": 0}]
        data = {"passed": True, "vehicles": 1, "candidate_input": candidate, "details": details}
        path = self.write("audit.json", json.dumps(data))
        self.assertTrue(route_audit(path, report, rows)["passed"])
        data["candidate_input"] = {**candidate, "simulation_ids": ["other"]}
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "does not match"):
            route_audit(path, report, rows)
        data["candidate_input"] = candidate
        data["details"][0]["reported_distance_error_m"] = 1
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            route_audit(path, report, rows)

    def test_current_control_evidence_is_bound_to_the_run_and_rendered(self):
        from report_context import traffic_control_audit
        candidate = {"files":[str(self.base / "events.jsonl")],"simulation_ids":["run"]}
        report, rows = compare.compare({"v0":trip("v0")},{"v0":trip("v0",12)})
        report.update(candidate_label="HTC",inputs={"candidate":candidate},warnings=[],notes=[],
            scenario_parity={"statistics":{"htc_signal_controllers":1}})
        data = {"passed":True,"simulation_id":"run","candidate_input":candidate,
            "configured_controllers":1,"observed_controllers":1,"configured_detectors":3,
            "checked_stage_intervals":10,"actuated_intervals_extended_beyond_minimum":2,
            "lane_changes":4,"lane_change_reasons":{"strategic":4},"errors":[],"missing_controller_ids":[],
            "interpretation":"Checks native execution."}
        path = self.write("control-audit.json",json.dumps(data))
        report["traffic_control_audit"] = traffic_control_audit(path,report)
        with patch.object(compare,"charts",return_value=None):
            compare.write_reports(self.base / "control-report",report,rows)
        html = (self.base / "control-report/REPORT.html").read_text()
        self.assertIn("Current traffic-control execution",html)
        self.assertIn("Recorded lane changes",html)
        self.assertNotIn("Before / after",html)
        data["candidate_input"] = {**candidate,"simulation_ids":["different"]}
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError,"does not match"):
            traffic_control_audit(path,report)

    def test_explorer_json_escapes_html_without_changing_vehicle_identity(self):
        ident = '</script><img src=x onerror="alert(1)">'
        report, rows = compare.compare({ident: trip(ident)}, {ident: trip(ident, 12)})
        report.update(candidate_label="<unsafe>", title="<unsafe title>", inputs={}, warnings=[], notes=[])
        with patch.object(compare, "charts", return_value=None):
            compare.write_reports(self.base / "report", report, rows)
        html = (self.base / "report/REPORT.html").read_text()
        payload = re.search(r'id="vehicle-data">(.*?)</script>', html, re.S).group(1)
        self.assertNotIn("<", payload)
        self.assertEqual(json.loads(payload)[0]["vehicle_id"], ident)
        self.assertNotIn("<unsafe title>", html)
        self.assertIn("&lt;unsafe title&gt;", html)

    def test_no_pairs_render_as_unavailable_and_do_not_invent_time_components(self):
        report, rows = compare.compare({"a": trip("a")}, {"b": trip("b")})
        report.update(candidate_label="HTC", inputs={}, warnings=[], notes=[])
        compare.write_reports(self.base / "empty-report", report, rows)
        self.assertEqual(report["diagnostics"]["time_components"]["n"], 0)
        html = (self.base / "empty-report/REPORT.html").read_text()
        self.assertIn("no trips completed in both", html)
        self.assertIn("— m", html)


if __name__ == "__main__":
    unittest.main()
