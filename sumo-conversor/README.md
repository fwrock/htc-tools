# SUMO → HTC converter

SUMO is the reference simulator. Establish its baseline first, then evaluate HTC against it.
Conversion is not calibration: the converter preserves the SUMO reference rather than adjusting
its acceleration, randomness or signals to make HTC agree. The source SUMO inputs are never edited.

## Berlin BeST

Install Python 3.10+, `pip install -r requirements.txt`, and SUMO. From the platform root:

```sh
# Download once, select the first 1,000 departures in the first hour, run SUMO first.
python3 tools/sumo-conversor/berlin.py --download \
  --output tools/sumo-conversor/output/berlin-smoke \
  --end 3600 --duration 7200 --max-vehicles 1000 --fcd --run-sumo

# Full day: all passenger vehicles, original calibrated source routes.
python3 tools/sumo-conversor/berlin.py \
  --output tools/sumo-conversor/output/berlin-precomputed --fcd

# Same full-day demand, let HTC calculate routes from origin/destination nodes.
python3 tools/sumo-conversor/berlin.py \
  --output tools/sumo-conversor/output/berlin-routing --no-precomputed-routes
```

Use `--source /path/to/extracted/BeST` or `--archive /path/to/best-scenario-v2.zip` to reuse
local inputs. Full-day output and FCD traces can be large. An existing nonempty output is refused
to prevent stale shards. The source network is referenced by absolute path, so keep the input folder.

BeST source: [mosaic-addons/best-scenario](https://github.com/mosaic-addons/best-scenario).
The downloader uses the upstream v2 URL without its optional `record=true` statistics query.
The Berlin preset intentionally selects **passenger cars only**, excluding buses from both generated
inputs. It is a derived private-transport benchmark, not the complete multimodal BeST scenario.
Original signal programs, car types, vehicle attributes, routes and the source SUMO seed are retained
in the SUMO reference; bus-stop additional files are retained but contain no generated bus demand.
Attribution is written into the output. Downloaded data are CC BY 4.0; see the upstream repository.
Upstream reports calibration with SUMO 1.22.0; use that version to reproduce its published
calibration. The local smoke run used SUMO 1.27.1, recorded in `reference_run.json`, and is a
new baseline for that version rather than a reproduction of the published calibration.

## Current short-road lane-release correction

The current 5,000-car rerun is configured by
[`experiments/berlin-5000-lc-release-v10-20261116.json`](experiments/berlin-5000-lc-release-v10-20261116.json).
It corrects native LC2013 cooperation that could hold an exit-compatible car beside
a wrong-lane requester. The monitor also streams raw metrics instead of retaining
all responses in memory. Traffic reporting cadence, demand, signals, routes and
clock settings stay the same. The identical fresh SUMO baseline is reused only
after input, configuration, executable-version and demand-hash verification.

The [v10 operational acceptance](../../hyperbolic-time-chamber/scripts/scenario/native_traffic_controls_acceptance_v10_20261116.json)
passes two fresh 60-car cases in both simulators, with source-parameter, route,
signal and live detector checks, plus exact replay of the first native case.
Focused checks pass 107 Scala tests and seven Python monitor tests. Reproductions
cover all 14 affected road geometries with both ID orders and zero/nonzero sigma;
they use synthetic stopped positions and are development regressions.

The full rerun is active at `output/berlin-5000-lc-release-v10-20261116/`.
Inspect `status.json`; `report/REPORT.html` is generated after execution and audits.
The small-case checks do not establish full-network completion in advance.
Reproduce the bounded gate with a fresh output directory:

```sh
python3 verify_lane_release.py --jar /path/to/current-engine.jar --output /path/to/new-gate
```

## Other SUMO scenarios

The larger [corrected 5,000-vehicle experiment](experiments/berlin-5000-entry-v5.json) preserves the original
departure times and uses a four-hour departure window with a five-hour horizon. It retains
MICRO mode, 0.1-second physics/runtime steps, source signals, native MOBIL and the pinned engine
from the current 1,000-vehicle experiment. The larger cohort and time window make this an
operational scale experiment; it does not isolate a fivefold change in traffic density.

Run it from the platform root with Parquet comparison dependencies installed:

```sh
python3 tools/sumo-conversor/run_experiment.py \
  --config tools/sumo-conversor/experiments/berlin-5000-entry-v5.json --check
python3 tools/sumo-conversor/run_experiment.py \
  --config tools/sumo-conversor/experiments/berlin-5000-entry-v5.json
```

The runner requires `requirements-comparison.txt`, verifies the frozen executable and available
disk space, and refuses an existing output directory. It runs conversion, live detector geometry,
SUMO, HTC, route/control audits and the current-only report in order. Compressed Parquet retains
the events needed for the audits. Input hashes, exact command arguments, per-stage logs and
atomic `status.json` updates are retained under the experiment's configured output directory;
the report is `report/REPORT.html`. A censored cohort or failed audit remains visible in the
results. Execution errors stop the pipeline and retain the failing stage. To define a different
size, copy the JSON, change its ID/output, demand cap, expected/target counts and time window.
The current configuration is intended for the local extracted Berlin source and retained JAR.

```sh
python3 tools/sumo-conversor/convert_sumo.py \
  --sumocfg /data/scenario.sumocfg --output /data/htc-import \
  --precomputed-routes --begin 0 --end 3600 --duration 7200 \
  --sample 0.1 --seed 42 --simulation-mode MICRO
```

`--route-files FILE [FILE ...]` and `--net-file FILE` override the configuration's inputs.
Relative config paths resolve against the source configuration directory. XML and gzip inputs are
supported. Input files must contain departure-sorted vehicles with numeric departures aligned
to `--tick-duration` and explicit inline or previously defined named routes. Files are merged by departure.
Sampling uses a stable hash of vehicle ID and seed and applies to both generated datasets.
`--max-vehicles` caps that selected stream. A departure window filters demand without resetting
the clock, so original traffic-light offsets keep their meaning. Run starts at zero in both simulators.

Flows, unresolved trips, route/type distributions, triggered departures, passenger stops and
pedestrian demand fail explicitly. Expand or resolve these with SUMO's `duarouter` first.
Non-passenger vehicle types and public-transport lines are excluded and counted. This version
does not synthesize persons or transit actors.

## Route options and parameters

* `--precomputed-routes` (default): populate HTC's current `precomputedRoute` list of
  `{linkId, nodeId}` objects. Preserve the SUMO source road sequence, including repeated edges.
* `--no-precomputed-routes`: leave that field null. HTC routes independently between the first
  road's upstream node and last road's downstream node. SUMO retains the calibrated baseline
  route. This tests HTC routing and can change the path, including the first/last road; it is
  not a controlled car-following comparison.
* `--simulation-mode MICRO|MESO`: MICRO is the default for comparison with microscopic SUMO.
* `--micro-step 0.1`: HTC micro interval, must divide the runtime tick. SUMO retains its source step
  unless `--sumo-step` explicitly changes it. Match steps deliberately when designing an experiment.
  For equal physics and runtime steps, pass `--micro-step 0.1 --sumo-step 0.1 --tick-duration 0.1`.
* `--tick-duration 1`: physical seconds per native integer tick. Fractional values must divide
  one second and currently require MICRO. Departures and the horizon are scaled exactly;
  off-grid departures fail. Signal-program durations and detector observations remain in seconds.
  The default retains one-second runtime ticks. Equal steps do not establish identical dynamics.
* `--junction-geometry` (default in MICRO): import physical internal paths for road movements
  used by selected source routes. Node movement mappings insert ordinary connector Link actors;
  routes retain their source road sequences. `--no-junction-geometry` retains point junctions
  and explicitly reports the missing distance.
* `--capacity-per-lane 1800`: HTC capacity estimate, not a SUMO-calibrated parameter.
* `--lane-changing disabled|mobil`: write the native per-Link lane-changing model.
* `--micro-entry queued|legacy`: new MICRO imports use queued admission. The Car waits for its
  requested entry position and for room to complete conflicting short-road lane maneuvers.
  `legacy` reproduces the earlier clamped-position admission. This native Car option does not
  implement general physical spillback; the corresponding per-Link input is `microEntry`.
* `--signals preserve|off`: preserve the reference by default. `off` explicitly disables signals
  in both generated scenarios and defines a different benchmark.
* `--items-per-file 50000`: bound each actor shard. Demand is read and written incrementally.
* `--htc-base /container/path/scenario`: rewrite manifest paths for a container mount.
* `--fcd`, `--run-sumo`, `--sumo-binary`: reference trajectories and baseline execution.
* `--strict-parity`: nonzero exit when differences exist; diagnostics are retained.

## Output and validation limits

The package follows the shared HTC writer contract: `simulation.json`, `scenario_metadata.json`,
`GENERATION_REPORT.md`, `streets.csv`, and `data/{city_map,nodes_*,links_*,cars_*,traffic_signals_*}.json`.
`streets.csv` uses HTC numeric IDs and m/s. Link state speeds use km/h. SUMO projected coordinates
are inverted with the network's `netOffset` and projection; local maps use a display-only anchor.
`id_map.json` links source road/node IDs to globally unique HTC Long IDs; `vehicle_map.jsonl`
maps SUMO vehicles to HTC cars. `sumo/reference.sumocfg` runs the exact selected SUMO vehicle
records and vTypes on the original network and writes tripinfo, summary and optional FCD.

To rerun and record the baseline independently of conversion:

```sh
python3 tools/sumo-conversor/run_reference.py \
  --scenario tools/sumo-conversor/output/berlin-smoke
```

This writes `sumo/reference.log` and `sumo/reference_run.json` with the executable version,
command, input SHA-256 hashes, runtime, completed/unfinished vehicles, insertion delays,
travel-time statistics and the final SUMO summary (including teleports/collisions).
The converter's `--run-sumo` uses the same runner.

Read **`parity_report.json` before interpreting the results**. A runnable package is not proof of
equivalence. Current engine gaps include priority/yield rules,
driver randomness, source speed distributions and dynamic insertion choices. Road length
uses the first permitted passenger lane; differing lane lengths are counted. Vehicle length,
acceleration and braking bounds are carried into HTC state. Optional per-car `microAcceleration`
and `microDeceleration` override actor-type defaults on every MICRO entry; absent values preserve
the previous engine defaults. New imports also map SUMO `minGap`, `tau` and `maxSpeed` to
`microMinGap` (m), `microReactionTime` (s) and `microMaxSpeed` (m/s). These follow the vehicle
through every road/connector entry and checkpoint. The speed cap is combined with each road's
limit; following and lane-change safety use the driver's gap and reaction time. The Link's
configured lane-change minimum remains an additional safety floor. Reaction time is a
car-following parameter, not an action-step scheduler.

`--vehicle-parameters source` is the converter default. Use `--vehicle-parameters legacy` for
the previous mapping. JSON experiments omit `conversion.vehicle_parameters` to retain the
legacy mapping; set it to `"source"` for the new mapping and use a compatible executable.
Native inputs that omit the new fields retain a 2 m gap, 1 s reaction time and the road speed
limit. Source defaults are 2.5 m, 1 s and 55.55 m/s. This import does not reproduce SUMO's
speed distributions or stochastic driving algorithm. Existing Berlin v5 reports remain tied
to their original executable and inputs; they do not measure these new parameter mappings.

For fixed routes, numeric departure/arrival positions (including offsets from the end), default
`departPos="base"` (vehicle length + 0.1 m), and `arrivalPos="max"` are imported as physical trip
endpoints. HTC traverses and reports only the distance between those endpoints. Random/free
endpoint policies fail explicitly; lane selection and insertion timing remain separate gaps.
MESO and independently routed inputs flag that source endpoint positions are not reproduced.

Internal junction lane chains are imported with their summed lengths, metric shapes and turn
speed limits, recorded in `junction_map.json`. Connectors add real traversal and distance rather
than a reporting correction. A separate connector is imported for each incoming-lane/next-road turn. Multiple destination
lanes for that turn use the first legal target lane; this restriction and any differing signal
aspects are counted. The road exit lane selects the matching physical connector. Collapsed SUMO shapes retain their declared connector length and speed; missing metric
coordinates are flagged, and no artificial polyline is invented. Chains with differing speeds
use their minimum speed and are flagged. This does not import
conflict priorities. Independent routing may use movements outside the selected source routes;
that limited geometry coverage is also flagged. Source `no-internal-links=true` is respected.

To verify a completed HTC run against the imported physical paths:

```sh
python3 tools/sumo-conversor/audit_import.py \
  --scenario /path/to/converted-scenario --htc /path/to/htc/reports \
  --output /path/to/new-route-audit.json
```

The audit checks the ordered entry and exit sequence (including repeated roads and inserted
connectors), initial positions, and completed distance against the imported path. A matching
distance total cannot hide a missing connector. This checks HTC against its scenario; SUMO
lane-dependent geometry and traffic rules remain separate comparison questions.

Sequential static and basic gap-actuated controllers now populate native `TrafficSignal.program`
options: ordered green/yellow/off stages, per-lane movements, min/max duration bounds and eligible
approach detectors. Multiple green windows are supported. Native lane changing is configured per
Link with `laneChanging`; pass `--lane-changing mobil` to enable it in converted inputs. New MICRO imports enable `mobil` by default; MESO uses `disabled`. The explicit
`disabled` option creates a fixed-lane experiment and may leave routes blocked when a handoff
requires a later lane change. Existing native files without `laneChanging` remain disabled. Legal `laneConnections`, lane-specific connector
handoffs and movement signals are imported independently of that model choice.

See [native traffic-control input options](../../hyperbolic-time-chamber/docs/TRAFFIC_CONTROL.md)
for editable JSON examples and timing semantics. The controller uses prior-tick detector observations;
MOBIL and the native gap controller are not full SUMO LC2013/actuated implementations. Detector
placement follows unique upstream lanes, including internal lanes, without crossing an upstream
signal. The source default passing time is 1.9 seconds; source `passing-time`, `detector-gap` and
`max-gap` parameters are supported. Sensors on internal lanes outside the imported connector
subset are explicitly omitted and counted in `detector_map.json` and `parity_report.json`.
Permissive green lacks conflict priority, and custom signal logic,
branching phases, multiple programs or nonzero actuated offsets require explicit translation and fail.
Additional files may modify signals/routing and remain flagged. These limitations remain visible in
`parity_report.json`; importing controls is not an assertion of strict microscopic parity.

Recommended experiment sequence:

1. Fix a version/seed of SUMO and run `sumo -c <output>/sumo/reference.sumocfg` to establish the
   baseline. Preserve these results; repeat stochastic baselines across seeds if applicable.
2. Start with small, supported networks using fixed routes. Match physical parameters and
   resolve or explicitly bound every relevant parity issue before claiming validation.
3. Run HTC with the generated `simulation.json`, mapping vehicle and road IDs through the
   provided maps. Compare completion counts, unfinished/teleported vehicles, travel times,
   edge flows and speed/position trajectories. Compare actual insertion times as well as requested
   departures; congestion can delay SUMO insertion.
4. Calibrate HTC parameters on a calibration subset. Report errors on held-out demand/time
   windows. Evaluate independent routing separately from fixed-route traffic dynamics.

`--strict-parity` currently rejects all networks because junction semantics are not fully imported.
It is a conservative guard against claiming complete equivalence, not a claim that every observed
aggregate discrepancy is caused by these gaps. Engine extensions are required for full BeST parity.

## Compare simulation outputs and generate a report

Use SUMO's `tripinfo.xml` as the reference and the HTC `sumo_tripinfo` event output as
the candidate. Enable HTC JSON or Parquet reporting with the `sumo_tripinfo` label included.
If using Parquet, install the optional dependency:

```sh
pip install -r tools/sumo-conversor/requirements-comparison.txt

python3 tools/sumo-conversor/compare_outputs.py \
  --sumo tools/sumo-conversor/output/berlin-smoke/sumo/tripinfo.xml \
  --htc /path/to/htc/report-directory \
  --scenario tools/sumo-conversor/output/berlin-smoke \
  --simulation-id YOUR_HTC_RUN_ID \
  --output tools/sumo-conversor/output/berlin-comparison
```

`--simulation-id` selects the report's `simulation_id` value (the run ID, not necessarily the
scenario name). It is optional for a directory containing only one run. Mixing run IDs or
conflicting duplicate trip records fails; identical duplicates are counted. Do not combine
multiple journeys by one vehicle into a single comparison input: export one trip per ID or
select the appropriate run/scenario before comparison.

Inputs can be HTC JSONL (including gzip, envelope or flat event), JSON arrays, flat CSV
tripinfo exports, or Parquet files/directories. Only Parquet requires a third-party package.
`--candidate-format` can override detection. `--candidate` is an alias for `--htc`; a second
SUMO tripinfo XML can also be compared and already uses SUMO IDs. For HTC exports using
original SUMO IDs, explicitly pass `--ids-are-sumo`. Otherwise `--scenario` reads the converter's
`vehicle_map.jsonl`; `--vehicle-map FILE` overrides it. Legacy `htcaid_car_` prefixes are removed
before mapping. Unmapped HTC IDs are retained separately, never guessed to match numeric SUMO IDs.

The output folder must be empty. It contains:

* `REPORT.html`: a self-contained browser-readable report.
* `REPORT.md`: the same analysis in Markdown.
* `comparison.json`: machine-readable counts, metric denominators, errors and input paths.
* `vehicles.csv`: one row per vehicle, including missing and unfinished trips, both measurements
  and candidate-minus-SUMO deltas.

The version 3 report opens with the measured duration bias and four summary cards covering paired
trips, distance MAE, travel-time MAE and signed bias. It separates the imported physical-path audit
from SUMO distance agreement, shows waiting-time components, explains remaining model differences
in plain language, and includes an offline vehicle explorer with search, numeric sorting and
pagination. Up to 5,000 paired completed trips are embedded, ranked by absolute duration error;
the CSV retains every vehicle. Layouts adapt to narrow screens and printing. All figures and
explorer data are embedded in HTML; export links require the adjacent files.

Attach historical and audit evidence explicitly:

```sh
python3 tools/sumo-conversor/compare_outputs.py \
  --sumo /path/to/tripinfo.xml --htc /path/to/htc/reports \
  --scenario /path/to/scenario --output /path/to/new-report \
  --title 'Berlin BeST: SUMO vs HTC' \
  --previous-comparison /path/to/older-report/comparison.json \
  --route-audit /path/to/route-audit-final.json
```

The before/after view checks vehicle-cohort identity when the older CSV is available, fingerprints
the reference inputs when available, and explicitly discloses a changed SUMO baseline. Error
reductions are descriptive and are not attributed solely to candidate changes. Route-audit input
paths, simulation IDs, vehicle coverage and per-vehicle verdicts must match the current comparison.
Audit evidence and the previous report JSON are copied beside the new report for inspection.

With Matplotlib installed, `figures/trip_diagnostics.png` and `.svg` contain duration agreement
against the equality line, signed-error histogram, empirical cumulative absolute error and error
versus actual SUMO departure time. Scatter plots are capped at 5,000 points; all paired observations
contribute to statistics and histogram counts. Without Matplotlib or paired completions, the report
explains why plots are unavailable and retains the numeric analysis.
The additional `figures/distance_and_waiting.png` and `.svg` show signed distance errors and mean
reported waiting versus remaining trip time. Time-component plots use pairs with valid waiting
measurements in both outputs and do not assign a causal explanation.

For runs with at least 100 paired completions, the report includes 31 figures in total, each
exported as PNG and SVG. Expanded diagnostics cover completion, duration distributions, distance,
waiting, time loss, departure delays, mean speed, admission/completion curves, 15-minute throughput,
error summaries and recorded execution resources. Sixteen further figures partition completed
pairs into eight departure groups and eight reference-distance groups. Groups are chosen from
reference characteristics rather than HTC errors; all usable pairs appear in each partition.
These charts use recorded trip summaries; they do not reconstruct unrecorded trajectories.

The current-only Berlin report is at `output/berlin-5000-lc-release-v10-20261116/report/REPORT.html`.
Both simulators complete all 5,000 selected vehicles. Source following parameters and all
5,000 recorded driver speed factors are imported. The native path audit has zero
sequence/departure-position mismatches and maximum accounting error 4.37e-11 m.
Travel-time MAE is 24.345 s and distance MAE is 0.61 m; HTC trips average 6.171 s longer.
Route, control and live detector-geometry audits pass. No previous comparison is attached;
earlier artifacts remain preserved. The expanded charts reuse these measured results without
rerunning either simulator.

To check native stage bounds and lane-change events and include that evidence:

```sh
python3 tools/sumo-conversor/audit_traffic_controls.py \
  --scenario /path/to/scenario --htc /path/to/htc/reports \
  --output /path/to/control-audit.json
# Add --traffic-control-audit /path/to/control-audit.json to compare_outputs.py.
```

The control audit checks observed controllers, ordered stage intervals and min/max durations,
and records demand-driven extensions and adjacent-lane changes. Its files and simulation ID
must match the comparison. This verifies native execution, not SUMO algorithm equivalence.

Check imported sensor positions against live SUMO auto-generated induction loops:

```sh
python3 tools/sumo-conversor/audit_detector_geometry.py \
  --scenario /path/to/scenario --output /path/to/detector-geometry-audit.json
# Add --detector-geometry-audit /path/to/detector-geometry-audit.json to compare_outputs.py.
```

This initializes SUMO with temporary outputs and checks each instantiated logical sensor against
its actual source lane and position, then verifies its native connector projection. The report
binds the evidence to the scenario configuration hash and sensor inventory. Omitted sensors
remain explicit; the geometry audit does not compare controller decisions.

A fresh bounded input fixture forces vehicles through a lane-0 handoff before a lane-1-only turn,
with gap-actuated control on competing approaches:

```sh
python3 tools/sumo-conversor/create_control_fixture.py \
  --output /path/to/new-fixture --seed 9337
```

Run the generated `paired/sumo/reference.sumocfg` in SUMO and `paired/simulation.json` in HTC,
then apply both audits. This is engineering coverage for the opt-in controls; it does not replace
or modify the frozen scientific v1/v2 protocols. Dense origin insertion is outside this bounded
fixture's scope and remains a distinct model difference.

Optional numeric criteria can be supplied explicitly:

```sh
# Illustrative experiment criteria, not recommended universal validation thresholds.
python3 tools/sumo-conversor/compare_outputs.py \
  --sumo /path/to/tripinfo.xml --htc /path/to/htc-reports \
  --scenario /path/to/converted-scenario --output /path/to/new-report \
  --max-duration-mae 5 --max-duration-p95-error 15 \
  --min-paired-coverage 95 --max-completion-gap 0
```

Criteria are reported as `met`, `exceeded` or `unavailable`; no supplied criteria means
`not_assessed`. They do not change the command's exit status or override model-parity blockers.
Paired coverage divides paired completions by the union of expected and observed vehicle IDs.
The report also counts disagreements in which vehicle IDs completed, since equal completion
totals can conceal a different set of completed trips. P90/P95 absolute duration errors use linear
sample interpolation; they are descriptive statistics, not confidence bounds. Numeric agreement
and model comparability are displayed separately, and no automatic validation pass is inferred.

Metrics include travel duration, departure/arrival times, route distance, waiting/time loss,
departure delay, stop time, waiting/reroute counts, departure/arrival speeds, and trip mean speed
(`routeLength / duration`). Reported errors are bias, MAE, RMSE, maximum absolute error, MAPE
and WAPE. Missing optional values remain unavailable. MAPE excludes zero-reference values and
reports its own denominator. There are no default pass/fail tolerances: choose validation criteria
for the intended scientific experiment rather than interpreting a small aggregate error as proof.

Errors use only vehicles **completed in both simulators**. Coverage and completion transitions
are shown separately. Negative arrivals and horizon-truncated records are censored, not successful
completions. Vaporized/failed destinations are excluded from paired errors. A vehicle absent from
one output is reported as missing; it is not assumed to be unfinished or never inserted. Supplying
the vehicle map also identifies expected vehicles absent from both outputs. Without a map the
cohort is the union of observed IDs. This is a trip-level comparison; it does not estimate travel
time from the first/last FCD sample or report trajectory RMSE. Different horizons can censor
different cohorts, so use the same run horizon when designing the comparison.

The converter's `parity_report.json` is included when `--scenario` is supplied, and unresolved
model gaps are displayed prominently. `--note '...'` adds provenance or experiment notes;
`--candidate-label` changes the display label. Results from one run pair do not establish
confidence intervals across random seeds.

Two local example reports were generated using existing HTC validation Parquet files and new
SUMO 1.27.1 runs of their existing scenario configurations:

* `output/comparison-scenario-a/REPORT.html`: 4 paired completions, duration MAE 7.275 s,
  RMSE 8.241 s.
* `output/comparison-scenario-b/REPORT.html`: 6 paired completions, duration MAE 11.733 s,
  RMSE 16.519 s.

These demonstrate actual measured differences; they are not Berlin validation results.

### Berlin local execution, 2026-11-13

The existing `berlin-smoke` SUMO baseline was compared with a new single-JVM HTC run using the
same 1,000 selected passenger cars and fixed source road sequences on the full network
(28,398 nodes and 71,324 links). Both inputs have a 7,200-second horizon. HTC exhausted its event
queue at tick 4,967 after all cars completed. This is the bounded passenger sample, not full-day demand.

Report: `output/berlin-smoke-comparison-20261113/REPORT.html` (also Markdown, JSON, CSV and figures).
Execution evidence: `output/berlin-smoke-execution-20261113/htc/result.json`, runtime logs, resource
samples, effective configurations and `execution_manifest.json`. Outputs are local, ignored artifacts.

| Measurement | SUMO | HTC |
|---|---:|---:|
| Completed vehicles | 1,000 | 1,000 |
| Mean trip duration (s) | 745.374 | 568.587 |
| Mean reported route distance (m) | 8,281.317 | 7,495.078 |
| Mean waiting time (s) | 52.049 | 0.000 |
| Wall time (s) | 70.486 | 150.264 |

All expected IDs paired, with no missing, failed or unfinished trips. Travel-time MAE was
177.665 s, RMSE 221.829 s and P95 absolute error 452.400 s. HTC durations averaged 176.787 s
shorter; 984 of 1,000 trips were shorter. Reported route-distance MAE was 786.270 m, so the
duration differences cannot be interpreted as an isolated car-following measurement.

HTC used four configured logical processors and a 4 GiB maximum heap; sampled peak process RSS
was 1.886 GiB. Wall time includes process startup, loading and warm-up and excludes assembly
building and harness teardown. The saved SUMO 1.27.1 run was reused, with different reporting
workloads; these times are operational measurements rather than a controlled speed benchmark.
HTC recorded completion with zero engine errors. The harness subsequently forced JVM shutdown
after its teardown grace period (`returncodes: [-9]`); all 1,000 trip records were present in the
flushed output. Execution evidence occupies approximately 480 MiB.

**Model parity remains blocked.** No HTC traffic-signal controllers were imported, with 2,342
unsupported programs flagged. Junction, lane, departure/arrival-position and vehicle-parameter
gaps also remain. The measured duration, distance and waiting differences warrant investigation;
this successful execution does not establish Berlin microscopic validation.

### Berlin import corrections, 2026-11-13

The follow-up run imports source acceleration/braking bounds and physical trip endpoints, adds
15,943 internal junction connectors, and explicitly runs SUMO with a 0.1 s step matching HTC's
physics interval. It also fixes Car admission on a route that visits its destination junction
before its final road: the remaining route must still obtain the connector grant.

Final scenario: `output/berlin-micro-aligned-v2-20261113`. Report:
`output/berlin-micro-aligned-comparison-20261113/REPORT.html`. Execution evidence and the preserved
executable are in `output/berlin-micro-aligned-execution-20261113/`; only `htc-final` is accepted.
The new SUMO baseline is in `output/berlin-micro-aligned-20261113/sumo/`. Its selected route file
has exactly the same SHA-256 as both the original sample and the final scenario; the final
converter revision changes HTC geometry handling without changing the SUMO subset.

| Measurement | Original comparison | Follow-up comparison |
|---|---:|---:|
| Paired completed trips | 1,000 | 1,000 |
| SUMO / HTC acceleration (m/s²) | 1.5 / 2.6 | 1.5 / 1.5 |
| SUMO / HTC integration interval (s) | 1.0 / 0.1 | 0.1 / 0.1 |
| Route-distance MAE (m) | 786.270 | 0.870 |
| Travel-time MAE (s) | 177.665 | 76.846 |
| Travel-time RMSE (s) | 221.829 | 109.824 |

The final route audit passes all 1,000 cars: no road/connector entry or exit sequence mismatch,
no departure-position mismatch, and maximum distance accounting error against the imported
physical path of 2.2e-11 m. See `route-audit-final.json` in the execution directory. The remaining
SUMO distance residual has a maximum of 15.270 m; 297 movements have lane-dependent geometry,
so exact SUMO lane-path equivalence is still not established.

SUMO mean duration is 728.615 s and HTC mean duration 667.718 s (bias -60.897 s). Mean waiting
times remain 55.715 s and 0 s respectively. Signals, priorities, lane policy, randomness and speed
distribution are still different. HTC boundary exchanges remain on whole-second ticks even
though both physics intervals are 0.1 s. These are remaining model/timing gaps, not a validation
pass. The new SUMO baseline also changed, so the before/after table is not a controlled ablation.

HTC completed at tick 5,188 with zero engine errors, in 203.843 s including startup, with sampled
peak RSS 2.857 GiB. The harness subsequently forced JVM teardown after reporter shutdown began;
all 1,000 completed trip records and the full physical route audit were verified. The preserved
`engine-final.jar` SHA-256 is
`af74e4b63a0270b35bef0342cd9756377f81bef49d47c63a06a825d78445706e`.
Intermediate attempts are excluded and their reasons are retained in `execution_manifest.json`.
Wall times are observational; the SUMO baseline overlapped development/build activity.

Reproduce with fresh output directories:

```sh
python3 tools/sumo-conversor/berlin.py --output /path/to/new-scenario \
  --end 3600 --duration 7200 --max-vehicles 1000 \
  --micro-step 0.1 --sumo-step 0.1 --run-sumo
```

Then run HTC with that scenario, compare with `compare_outputs.py`, and verify the complete
physical path with `audit_import.py` as shown above. The focused Scala suite passed 62 tests;
the Python suite ran 29 tests with one optional PyArrow test skipped.

## Tests

```sh
python3 -m unittest discover -s tools/sumo-conversor/tests -v
```


### Per-vehicle parameter verification (2026-11-15)

The engine and converter now carry source `minGap`, `tau` and `maxSpeed` through MICRO
admission, following, lane-change safety, reporting and checkpoints. Native input fields are
`microMinGap`, `microReactionTime` and `microMaxSpeed`. See
[the native documentation](../../hyperbolic-time-chamber/docs/TRAFFIC_CONTROL.md#per-car-micro-following-parameters).
The [v6 operational acceptance](../../hyperbolic-time-chamber/scripts/scenario/native_traffic_controls_acceptance_v6_20261115.json)
passes two fresh mixed-profile 60-vehicle cases in each simulator. It verifies 520 native entries
and 94,323 physics updates, with route/control/detector audits passing. Focused validation passes
76 Scala and 60 Python tests. This is parameter propagation and operational evidence; it adds
no SUMO travel-time or empirical equivalence claim. The current Berlin v5 report predates this
engine and has not been regenerated with its results.

### Pairing driver speed factors

New native Cars support `microSpeedFactor` and `microDesiredMaxSpeed` in addition to their
technical maximum speed. The speed factor scales road and desired speed limits; it does not
scale the technical vehicle cap. The converter defaults to `--speed-factors fixed` for explicit
per-vehicle factors and scalar type factors with zero deviation. Source distributions that
still need realization remain flagged in `parity_report.json`.

Use `--vehicle-parameters source --speed-factors reference` for the recorded SUMO factors:

```bash
python convert_sumo.py --sumocfg input/source.sumocfg --output output/paired \
  --vehicle-parameters source --speed-factors reference
python run_reference.py --scenario output/paired
python resolve_speed_factors.py --scenario output/paired
# Start HTC only after successful resolution.
```

This changes only output precision in the reference settings. The resolver verifies reference
hashes and complete vehicle coverage, then writes the recorded driver factor into each native
Car. It saves `speed-factor-resolution.json` with source/native hashes and the factor map.
Low-precision, stale, duplicate, non-finite or incomplete records are rejected. Native shard
validation precedes writes; shards are processed individually to bound working memory.
`--run-sumo` resolves reference factors automatically after its source run. JSON experiments
set `conversion.vehicle_parameters: "source"` and `conversion.speed_factors: "reference"` to
insert resolution between SUMO and HTC. Final native input hashes include that stage.

Existing JSON experiments without `speed_factors` keep legacy behavior. For older executables,
use `--speed-factors legacy` explicitly alongside the compatible vehicle-parameter mode.
This shares the source driver's speed preference at recorded precision; it does not calibrate
travel times or implement SUMO stochastic following, lane changes or junction priority.


The [v7 acceptance record](../../hyperbolic-time-chamber/scripts/scenario/native_traffic_controls_acceptance_v7_20261115.json)
passes two fresh 60-vehicle source-paired cases. Both simulators complete every vehicle;
520 native entries and 97,177 physics updates pass their driver-parameter/speed-limit checks,
and route/control/detector audits pass. Validation passes 78 focused Scala and 68 Python tests.
The pinned full-Berlin configuration is `experiments/berlin-5000-driver-v7.json`; it completed all 5,000 vehicles in each simulator. The current v7 report above records its
results and predates optional driver randomness.


### Seeded driver randomness

Use `--driver-randomness source` to import each source vehicle type's `sigma` into
`microSigma`, with `--seed` stored as its `microRandomSeed`. Native defaults remain sigma
zero and seed zero; existing JSON experiments without the option explicitly select disabled
randomness. To enable it in an experiment, set `conversion.driver_randomness` to `"source"`.

The engine applies per-physics-step Krauss-style random slowing using vehicle/physical-step
counter draws. Checkpoints and event replay retain the same behavior, without shared mutable
RNG state. Values are carried across every road/connector entry and reported on admission.
For nonzero sigma, source `sigmaStep` must equal the native physics interval; longer held
noise intervals are rejected. This supports Berlin's 0.1 s per-step cadence. It does not
emulate source action-step scheduling or junction-specific randomness overrides.

The source sigma parameter is mapped, but the native random stream is explicitly different
from SUMO's. Equal seeds do not establish sample or trajectory equivalence. Existing speed-factor
pairing transfers a preassigned driver preference and remains independent of these new draws.
The current 5,000-vehicle v7 report has not been replaced by results from this stochastic engine.


The [v8 operational acceptance](../../hyperbolic-time-chamber/scripts/scenario/native_traffic_controls_acceptance_v8_20261115.json)
passes both fresh 60-vehicle sigma-profile cases in both simulators. Every audited driver
parameter/speed limit passes, along with route/control/detector checks. A repeated native run
reproduces all 49,294 micro-update observations exactly. Validation passes 86 focused Scala
and 71 Python tests. The same-cohort full-Berlin configuration is
`experiments/berlin-5000-random-v8.json`, prepared but not started; it verifies and reuses the
identical completed SUMO reference before applying source sigma to a new native execution.
The current full-Berlin report remains the completed v7 pair.


### Native LC2013-style lane policy

`--lane-changing lc2013` selects `laneChanging.model: "Lc2013"` on MICRO road Links.
MOBIL remains a separate option and the converter default. Per-type source strategic,
cooperative, speed-gain and keep-right weights are carried in native Car `microLc2013`;
advanced unmapped `lc*` settings remain flagged. The policy has checkpointed accumulation,
next-road preparation, local cooperative clearing, speed gain and keep right, with adjacent
safe moves and the existing queued-entry protection.

This is the documented native supported subset, not a complete SUMO LC2013 port. Multi-road
best lanes, full blocker messaging, lane-specific speed anticipation and other advanced
source behavior remain outside its scope. The report says this explicitly. See
[the native strategy documentation](../../hyperbolic-time-chamber/docs/TRAFFIC_CONTROL.md#selectable-native-lc2013-style-strategy).
The new same-cohort comparison uses `experiments/berlin-5000-lc2013-v9.json`, with source
sigma and verified source driver factors enabled. It is a development comparison without
a fixed travel-time acceptance threshold or causal attribution to lane policy alone.


The [v9 operational acceptance](../../hyperbolic-time-chamber/scripts/scenario/native_traffic_controls_acceptance_v9_20261115.json)
passes both fresh 60-vehicle cases in both simulators, with route/control/detector and
source-parameter checks passing. A repeated native case matches all 49,446 observations
exactly. Validation passes 95 focused Scala and 72 Python tests. The full same-cohort run
has started at `output/berlin-5000-lc2013-v9-20261115/`; `status.json` records its active
stage and `report/REPORT.html` is produced on completion. The report remains current-only
and explicitly identifies the LC2013-style supported subset and independent native random stream.


### Route-aware destination lanes

Pass `--destination-lanes route` (or `"destination_lanes": "route"` in an experiment's
`conversion` object) to retain all signal-compatible physical connectors for a movement.
The default `first` preserves existing experiments. This option requires MICRO junction geometry.
The importer sets Node `routeAwareJunctionLanes: true` and stores outgoing-road lane connections
in each `JunctionMovement.continuationLanes`; native input files can configure these fields directly.

Cars supply the road after the target road in their link-access request. The Node selects only
legal connectors for the actual incoming lane, minimizes lane changes needed for that next turn,
then prefers available connector capacity and minimum lane-index displacement. Stable lane/connector
IDs resolve ties. Missing lookahead falls back to capacity and alignment. A buffered request retains
its selected connector, destination lane and reply identity across checkpoints.

This selection does not sample downstream lane occupancy or implement SUMO's complete best-lane
planning. Alternative connections with different signal-aspect sequences stay excluded and counted
as `destination_lane_signal_variants_restrict_choice`. Imported road sequences, schedules and
physical connector lengths remain authoritative. The route audit accepts any legal observed
connector for the actual approach lane and checks its measured distance.

For paired stochastic experiments, pass `--id-map-reference /previous/scenario/id_map.json`
(or `conversion.id_map_reference` in an experiment). Existing identities are reserved and new
connectors get fresh IDs above the reserved range. This preserves each driver's native
vehicle/physical-step random stream when connector counts change. The reference file is hashed
in experiment inputs and recorded in the parity report; verify cohort identity before interpreting
the comparison. Default conversion without this option retains its previous allocation behavior.
