"""Offline HTML presentation for trip-level SUMO comparisons."""
import base64
import html
import json
from pathlib import Path
from string import Template

LABELS = {"duration": "Travel duration", "routeLength": "Route distance", "depart": "Departure time",
          "arrival": "Arrival time", "waitingTime": "Reported waiting time", "timeLoss": "Reported time loss",
          "departDelay": "Departure delay", "meanSpeed": "Trip mean speed", "waitingCount": "Waiting episodes",
          "stopTime": "Scheduled stop time", "arrivalSpeed": "Arrival speed", "departSpeed": "Departure speed",
          "rerouteNo": "Reroutes"}


def esc(value):
    return html.escape(str(value), quote=True)


def number(value, digits=2):
    return "—" if value is None else f"{value:,.{digits}f}"


def table(headers, body, css=""):
    return (f'<div class="table-wrap"><table class="{css}"><thead><tr>' +
            ''.join(f'<th scope="col">{esc(h)}</th>' for h in headers) + '</tr></thead><tbody>' +
            ''.join('<tr>' + ''.join(f'<td>{esc(c)}</td>' for c in row) + '</tr>' for row in body) +
            '</tbody></table></div>')


def chart(report, out, detail=False):
    charts = report.get("figures") or {}
    png, svg = (charts.get("detail_png"), charts.get("detail_svg")) if detail else (charts.get("png"), charts.get("svg"))
    if not png:
        return '<p class="empty">Plots are unavailable. Numeric results remain in the tables and exports.</p>'
    data = base64.b64encode((out / png).read_bytes()).decode("ascii")
    alt = ("Distance-error distribution and mean reported waiting versus remaining trip time" if detail else
           "Travel-duration agreement, signed error, cumulative absolute error and error by departure time")
    note = ("Distance uses usable completed pairs. Time components use pairs with valid waiting times in both outputs; remaining time is duration minus reported waiting. This is not a causal decomposition." if detail else
            f"Statistics and histogram counts use all {charts['paired_n']:,} paired completed trips; scatter plots show {charts['scatter_points']:,} observations. Positive errors mean longer candidate trips.")
    return f'<figure><img src="data:image/png;base64,{data}" alt="{alt}"><figcaption>{note} <a href="{esc(svg)}">SVG</a> · <a href="{esc(png)}">PNG</a></figcaption></figure>'


def expanded_gallery(report,out):
    items=(report.get('figures') or {}).get('gallery',[])
    if not items:return ''
    figures=[]
    for item in items:
        data=base64.b64encode((out/item['png']).read_bytes()).decode('ascii')
        figures.append(f'<figure><h3>{esc(item["title"])}</h3><img loading="lazy" src="data:image/png;base64,{data}" alt="{esc(item["title"])}"><figcaption>{esc(item["caption"])} <a href="{esc(item["svg"])}">SVG</a> · <a href="{esc(item["png"])}">PNG</a></figcaption></figure>')
    total=(report.get('figures') or {}).get('total_figures',2+len(items))
    return f'<section id="expanded-charts"><div class="section-heading"><h2>Expanded current-run diagnostics · {total} figures</h2></div><p>Full-cohort diagnostics and systematic departure/distance groups. No unrecorded vehicle trajectories are reconstructed.</p>'+''.join(figures)+'</section>'


def render_html(report, rows, out, formatted):
    diagnostics, metrics = report["diagnostics"], report["metrics"]
    duration, distance, waiting = (metrics[k] for k in ("duration", "routeLength", "waitingTime"))
    assessment = report["assessment"]
    bias = duration["bias"]
    if bias is None:
        headline = "Travel-time agreement cannot be assessed: no trips completed in both outputs."
    elif bias == 0:
        headline = "Mean travel duration is equal in this run pair. Individual trip differences remain visible below."
    else:
        headline = f"Candidate trips average {number(abs(bias), 1)} seconds {'shorter' if bias < 0 else 'longer'} than SUMO."
    coverage = diagnostics["paired_coverage_percent"]
    cards = [("Paired completed trips", f"{report['paired_completed_vehicles']:,}", f"{number(coverage, 1)}% of {report['cohort_size']:,} vehicle IDs"),
             ("Distance MAE", number(distance['mae']) + " m", "Mean absolute distance difference"),
             ("Travel-time MAE", number(duration['mae']) + " s", "Mean absolute duration difference"),
             ("Mean duration bias", number(bias) + " s", "Candidate minus SUMO")]
    cards_html = ''.join(f'<article class="metric-card"><span>{esc(label)}</span><strong>{esc(value)}</strong><small>{esc(note)}</small></article>' for label,value,note in cards)
    blocked = assessment["model_parity"] == "blocked"
    status = "Model differences remain" if blocked else "Model equivalence not established"
    status_note = ("Complete trips and the route audit check execution and distance accounting. Traffic-control configuration and remaining model differences are listed below." if report.get("route_audit") else
                   "Trip-level agreement is one measurement. Review coverage, physical assumptions and repeated runs before a validation conclusion.")
    previous, audit = report.get("previous_comparison"), report.get("route_audit")
    history = ""
    if previous:
        comparisons = []
        for item in previous["changes"]:
            a, b = item["previous"], item["current"]
            scale = max(a or 0, b or 0, 1e-300)
            pct = item["percent_reduction"]
            change = "Relative change unavailable" if pct is None else f"{abs(pct):.1f}% {'lower' if pct >= 0 else 'higher'} measured error"
            bars = ''.join(f'<div class="bar-row"><span>{label}</span><div class="bar-track"><i class="{css}" style="width:{100 * value / scale:.4f}%"></i></div><b>{number(value)} {esc(item["unit"])}</b></div>'
                           for label,value,css in (("Previous",a,"old"),("Current",b,"current")) if value is not None)
            comparisons.append(f'<article class="change-card"><h3>{esc(item["label"])}</h3>{bars}<p class="muted">{esc(change)}</p></article>')
        cohort = {True:"The same vehicle IDs are represented in both reports.", False:"The vehicle cohorts differ.", None:"Vehicle-cohort identity was not verified."}[previous['same_vehicle_cohort']]
        baseline = {True:"Reference files are byte-identical.", False:"The SUMO reference files changed.", None:"Reference-file identity was not verified."}[previous['reference_files_identical']]
        history = f'''<section id="changes"><div class="section-heading"><span class="section-index">01</span><h2>What changed in the measurements</h2></div>
          <div class="two-col">{''.join(comparisons)}</div><div class="callout"><b>Read this as a before/after comparison.</b> {esc(cohort)} {esc(baseline)}
          SUMO mean duration: {number(previous['previous_reference_mean_duration'])} s previously → {number(previous['current_reference_mean_duration'])} s now.
          The error change cannot be attributed solely to the HTC fixes. <a href="previous-comparison.json">Previous report JSON</a>.</div></section>'''
    audit_section = '<p class="muted">No imported-route audit was attached. Distance measurements compare reported totals; physical path traversal was not independently checked by this report.</p>'
    if audit:
        audit_rows = [("Vehicle paths checked",f"{audit['vehicles']:,}"), ("Road / connector entry mismatches",audit['entry_sequence_mismatches']),
                      ("Road / connector exit mismatches",audit['exit_sequence_mismatches']), ("Departure-position mismatches",audit['departure_position_mismatches']),
                      ("Maximum HTC distance-accounting error", f"{audit['distance_max_absolute_error_m']:.3g} m" if audit['distance_max_absolute_error_m'] is not None else "Unavailable")]
        audit_section = f'''<div class="two-col audit-grid"><div><div class="small-label">Check A · Internal accounting</div><h3>Does HTC traverse the imported physical path?</h3>
          <p><span class="tag {'verified' if audit['passed'] else 'unresolved'}">Audit {'passed' if audit['passed'] else 'not passed'}</span></p>
          {table(('Audit check','Result'),audit_rows,'text-table')}<p class="fine">Ordered entries and exits include junction connectors and repeated roads. <a href="route-audit.json">Full audit evidence</a>.</p></div>
          <div><div class="small-label">Check B · SUMO comparison</div><h3>Does that path have the same reported distance as SUMO?</h3>
          <p class="large-number">{number(distance['mae'])}<span> m MAE</span></p><p>Maximum absolute distance difference: <b>{number(distance['max_absolute_error'])} m</b>. P95: <b>{number(diagnostics['distance_p95_absolute_m'])} m</b>.</p>
          <p class="muted">An accounting pass checks HTC against its imported geometry. It does not prove that SUMO chose the same lane-level path.</p></div></div>'''
    parity = report.get("scenario_parity") or {}
    stats, timing = parity.get("statistics", {}), parity.get("time_parameters", {})
    gaps = parity.get("differences_requiring_review", {})
    limitations = []
    if gaps.get("unsupported_signal_program"):
        limitations.append(("Traffic signals", f"{stats.get('htc_signal_controllers', 'Unknown')} HTC / {stats.get('source_signal_controllers', 'unknown')} SUMO controllers; {gaps['unsupported_signal_program']:,} unsupported programs", "Stopping and junction delays are not reproduced equivalently."))
    if gaps.get("gap_actuated_controller_uses_native_detector_and_tick_semantics"):
        limitations.append(("Traffic signals", f"{stats.get('htc_signal_controllers', 'Unknown'):,} imported native controllers with lane-specific stages and gap actuation",
                            "Native gap decisions and stage scheduling can differ from SUMO. Sensor geometry is checked in the live audit."))
    if gaps.get("sumo_lc2013_differs_from_native_mobil"):
        limitations.append(("Lane-changing models", "HTC MOBIL enabled; SUMO retains its source lane-change model",
                            "Legal exit lanes and lane-specific connectors are enforced. Discretionary lane choices can still differ."))
    if gaps.get('native_lc2013_is_supported_subset'):
        limitations.append(('Lane-changing models','HTC native LC2013-style subset; SUMO retains its source lane-changing model',
            'Strategic/cooperative/speed-gain/keep-right motivations use native safety and next-road lookahead. Full SUMO best-lane search, messaging and trajectory equivalence are not implemented.'))
    if gaps.get('queued_micro_entry_uses_native_space_and_weaving_rules'):
        limitations.append(('Road admission','Exact entry positions and route-aware short-link entry queues enabled',
            'Vehicles wait for physical room and conflicting lane maneuvers. Admission timing can still differ from SUMO.'))
    if gaps.get('destination_lane_selection_uses_native_route_and_connector_capacity'):
        limitations.append(('Destination lanes','Route-aware legal connector choice enabled',
            'Ranks next-turn lane distance, connector capacity and lane alignment. It does not observe downstream lane occupancy or reproduce full SUMO best-lane planning.'))
    if gaps.get('destination_lane_signal_variants_restrict_choice'):
        limitations.append(('Destination-lane signal variants',f"{gaps['destination_lane_signal_variants_restrict_choice']:,} approach movements retain restricted choices",
            'Alternatives with different signal patterns are excluded so lane choice cannot bypass the imported movement signal.'))
    if any("lane" in k or "turn_priority" in k for k in gaps):
        count = gaps.get("lane_dependent_junction_geometry_uses_first_legal_connection")
        limitations.append(("Lanes and junction priority", f"{count:,} lane-dependent movements use the first legal connection" if count else "Lane connections or priority rules remain different", "Equal road sequences can have different lane paths and interactions."))
    driver_gaps = [label for key,label in (
        ('vtypes_with_unmapped_minGap','minimum gap'),('vtypes_with_unmapped_tau','reaction time'),
        ('vtypes_with_unmapped_sigma','driver randomness'),
        ('source_speed_factors_await_reference','per-driver speed factors awaiting the reference run'),
        ('vtypes_with_unmapped_speed_distribution','speed distribution'),
        ('source_vtype_max_speed_not_configurable_in_htc','vehicle speed cap')) if gaps.get(key)]
    if driver_gaps:
        limitations.append(("Driver and vehicle behavior", "Unmapped: " + ", ".join(driver_gaps),
                            "Imported vehicle parameters do not establish the same complete driving model."))
    if stats.get('htc_reference_speed_factors'):
        limitations.append(('Paired driver speed factors',f"{stats['htc_reference_speed_factors']:,} source driver factors imported from verified reference output",
            'Uses the recorded driver descriptor at source output precision; stochastic following and lane/controller differences remain.'))
    if gaps.get('driver_randomness_uses_native_counter_stream'):
        limitations.append(('Driver randomness',f"Source sigma enabled for {stats.get('htc_stochastic_cars',0):,} native vehicles",
            'Per-physics-step Krauss-style dawdling uses reproducible vehicle/step draws. Its random stream differs from SUMO; equal sigma does not establish equal trajectories.'))
    if timing.get("htc_global_tick_seconds") is not None and timing.get("htc_micro_step_seconds") is not None and timing['htc_global_tick_seconds'] > timing['htc_micro_step_seconds']:
        limitations.append(("Boundary timing", f"HTC runtime tick {timing['htc_global_tick_seconds']:g} s; physics step {timing['htc_micro_step_seconds']:g} s", "Matching physics steps does not remove boundary-time quantization."))
    if gaps.get("htc_boundary_remainder_transfer_disabled") or gaps.get("htc_cross_link_following_disabled"):
        limitations.append(("Link boundary dynamics", "Boundary remainder transfer or cross-link following is disabled in this input", "A finer runtime clock reduces quantization; it does not reproduce continuous interactions across links."))
    if gaps.get("internal_connector_metric_coordinates_unavailable"):
        limitations.append(("Connector coordinates",f"{gaps['internal_connector_metric_coordinates_unavailable']:,} collapsed SUMO shapes", "Nominal physical lengths are retained; metric coordinates are unavailable."))
    controls = report.get("traffic_control_audit")
    control_html = ""
    if controls:
        control_rows = [("Observed signal controllers",f"{controls['observed_controllers']:,} / {controls['configured_controllers']:,}"),
            ("Configured lane detectors",f"{controls['configured_detectors']:,}"),
            ("Stage intervals checked",f"{controls['checked_stage_intervals']:,}"),
            ("Actuated intervals extended beyond minimum",f"{controls['actuated_intervals_extended_beyond_minimum']:,}"),
            ("Recorded lane changes",f"{controls['lane_changes']:,}"),
            ("Lane-change reasons", "; ".join(f"{ {'strategic':'Route preparation','mobil':'MOBIL discretionary','lc2013_speed_gain':'LC2013 speed gain','lc2013_cooperative':'LC2013 cooperation','lc2013_keep_right':'LC2013 keep right'}.get(reason,reason)}: {count:,}" for reason,count in controls['lane_change_reasons'].items()))]
        control_html = (f"<h3>Current traffic-control execution</h3><p>Native control audit {'passed' if controls['passed'] else 'did not pass'}.</p>" +
            table(('Observed behavior','Current run'),control_rows,'text-table') +
            f"<p class='fine'>{esc(controls['interpretation'])} <a href='traffic-control-audit.json'>Audit evidence</a>.</p>")
        if controls.get('queued_micro_entries'):
            control_html += f"<p>Queued road entries: {controls['queued_micro_entries']:,}; total recorded admission wait: {controls.get('admission_wait_seconds',0):,.2f} s.</p>"
    limit_table = table(('Difference','Evidence','Interpretation'), limitations, 'text-table') if limitations else '<p>No interpreted gap summary is available. Inspect the raw parity inventory below.</p>'
    geometry = report.get("detector_geometry_audit")
    if geometry:
        control_html += (f"<h3>Live SUMO detector geometry</h3><p>Geometry audit {'passed' if geometry['passed'] else 'did not pass'}: "
            f"{geometry['matched_detectors']:,} / {geometry['native_detectors']:,} instantiated sensors match SUMO's actual positions; "
            f"{geometry['upstream_native_detectors']:,} are on upstream lanes. "
            f"{geometry['omitted_detectors']:,} source sensors are explicitly omitted.</p>"
            f"<p class='fine'>{esc(geometry['interpretation'])} <a href='detector-geometry-audit.json'>Geometry evidence</a>.</p>")
    raw_gaps = table(('Raw parity flag','Count'),sorted(gaps.items()),'text-table') if gaps else '<p>No parity inventory attached.</p>'
    config = report.get("scenario_context", {}).get("configuration", {})
    settings = [("Scenario", report.get("scenario_context", {}).get("name") or "Not supplied"),
                ("Selected vehicles", stats.get("cars", report.get("expected_vehicle_count")) or "Not supplied"),
                ("Network",f"{stats.get('nodes', 'Unknown')} nodes · {stats.get('road_links', stats.get('links', 'unknown'))} road links"),
                ("Junction connectors",stats.get("junction_connectors", "Not supplied")),
                ("Simulation horizon",f"{config['duration']:,} s" if config.get("duration") is not None else "Not supplied"),
                ("HTC runtime tick", f"{timing.get('htc_global_tick_seconds', 'unknown')} s"),
                ("SUMO / HTC physics step", f"{timing.get('sumo_step_seconds', 'unknown')} / {timing.get('htc_micro_step_seconds', 'unknown')} s")]
    settings_html = ''.join(f'<div><dt>{esc(k)}</dt><dd>{esc(v)}</dd></div>' for k,v in settings)
    coverage_rows = []
    for status_key in ("completed", "unfinished", "failed", "not_departed", "missing"):
        a = diagnostics["reference_missing_records"] if status_key == "missing" else report["reference"].get(status_key,0)
        b = diagnostics["candidate_missing_records"] if status_key == "missing" else report["candidate"].get(status_key,0)
        coverage_rows.append((status_key.replace('_',' ').title(),a,b,b-a))
    coverage_html = table(('Status','SUMO','Candidate','Difference'),coverage_rows)
    primary = ("duration","routeLength","waitingTime","depart","departSpeed","meanSpeed")
    def metric_table(keys, extended=False):
        fields = ("reference_mean","candidate_mean","bias","mae","rmse","wape_percent") if extended else ("reference_mean","candidate_mean","bias","mae")
        headers = ("Measurement","N","SUMO mean","Candidate mean","Bias","MAE","RMSE","WAPE %") if extended else ("Measurement","N","SUMO mean","Candidate mean","Bias","MAE")
        return table(headers,[(f"{LABELS.get(k,k)} ({metrics[k]['unit']})",metrics[k]['n'],*[number(metrics[k][f],3) for f in fields]) for k in keys])
    valid = [r for r in rows if r["delta_duration"] is not None]
    explorer = sorted(valid,key=lambda r:abs(r['delta_duration']),reverse=True)[:5000]
    keys = ("vehicle_id","reference_duration","candidate_duration","delta_duration","delta_routeLength","delta_waitingTime","reference_depart")
    payload = json.dumps([{k:r.get(k) for k in keys} for r in explorer],allow_nan=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    fallback = ''.join('<tr>'+''.join(f'<td>{esc(r["vehicle_id"] if k=="vehicle_id" else number(r.get(k)))}</td>' for k in keys[:-1])+'</tr>' for r in explorer[:20])
    warnings = ''.join(f'<li>{esc(w)}</li>' for w in report.get("warnings",[])) or '<li>No additional input warnings.</li>'
    notes = ''.join(f'<li>{esc(note)}</li>' for note in report.get("notes",[])) or '<li>No additional run notes supplied.</li>'
    checks = assessment['checks']
    criteria = table(('Criterion','Measured','Rule','Result'),[(c['label'],f"{number(c['value'])} {c['unit']}",f"{c['operator']} {c['limit']} {c['unit']}",'Unavailable' if c['met'] is None else 'Met' if c['met'] else 'Exceeded') for c in checks]) if checks else '<p>No numeric acceptance limits were supplied. No numeric pass/fail verdict is assigned.</p>'
    source_json = esc(json.dumps(report['inputs'],indent=2))
    shorter = diagnostics['candidate_shorter_duration_count']
    direction = f"{shorter:,} shorter · {diagnostics['candidate_longer_duration_count']:,} longer · {diagnostics['equal_duration_count']:,} equal candidate trips"
    return Template(Path(__file__).with_name('report_template.html').read_text()).substitute(
        TITLE=esc(report.get('title','SUMO / HTC simulation comparison')), CANDIDATE=esc(report['candidate_label']),
        GENERATED=esc(report.get('generated_utc','Not recorded')), VERSION=esc(report['report_version']), HEADLINE=esc(headline),
        CARDS=cards_html, STATUS=esc(status), STATUS_NOTE=esc(status_note), HISTORY=history,
        HISTORY_NAV='<a href="#changes">Before / after</a>' if previous else '', AUDIT=audit_section,
        SETTINGS=settings_html, LIMITATIONS=control_html+limit_table, RAW_GAPS=raw_gaps, COVERAGE=coverage_html,
        DISAGREEMENTS=diagnostics['completion_status_disagreements'], WARNINGS=warnings,
        P95=number(diagnostics['p95_absolute_duration_error_seconds']), DIRECTION=esc(direction),
        EXPANDED_CHARTS=expanded_gallery(report,out), DISTANCE_CHART=chart(report,out,True), TRIP_CHART=chart(report,out), PRIMARY_METRICS=metric_table(primary),
        ALL_METRICS=metric_table(metrics,True), WAIT_SUMO=number(waiting['reference_mean']), WAIT_HTC=number(waiting['candidate_mean']),
        NOTES=notes, CRITERIA=criteria, SOURCES=source_json, EXPLORER_COUNT=f"{len(explorer):,}",
        EXPLORER_LIMIT='Only the 5,000 largest absolute travel-time errors are embedded; download CSV for the full cohort.' if len(valid)>5000 else 'All paired completed trips are included in this explorer.',
        EXPLORER_DATA=payload, EXPLORER_FALLBACK=fallback,
        AUDIT_DOWNLOAD='<a href="route-audit.json">Route audit JSON</a>' if audit else '',
        **{f'INDEX_{key.upper()}': f'{i:02d}' for i,key in enumerate(
            ('distance','time','differences','vehicles','method'), start=2 if previous else 1)})
