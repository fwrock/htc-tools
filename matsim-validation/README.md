# HTC MESO versus MATSim Berlin

This tool executes a 200-trip pipeline pilot and then a current-only 5,000-trip
comparison using the official MATSim Open Berlin v6.4 1% plans. It produces an
offline HTML report, PNG/SVG figures, complete trip/link CSVs, compressed event
accounting and executable/input/resource receipts.

The experiment is a **derived fixed-route car-only benchmark**. Each selected
source leg becomes one independent agent and vehicle in both engines. The shared
network is the union of those source routes. It does not reproduce the complete
calibrated multimodal Berlin population, behavioral replanning or real traffic.
MATSim is a simulator reference, not empirical ground truth. SUMO BeST Berlin is
a separate scenario and is not mixed into these results.

## Latest completed comparison

The direct conservative rerun is in
`output/berlin-meso-v4-direct-20261117/current-5000/report/REPORT.html`.
Both engines completed all 5,000 trips, with aligned routes and zero distance error.
Journey-time MAE is 250.2684 s (v3: 249.8538 s). HTC wall time is 204.748 s,
MATSim 36.692 s; this single rerun does not demonstrate a speedup. Storage and
all 5,000 destination checks pass; the direct owner has zero pending work.
All 31 figures, 102 local report links and the portable report ZIP pass verification.
The protocol is `protocols/berlin-car-meso-v4-direct.json`; explicit
`HTC_CONSERVATIVE_TRANSPORT=direct` was inherited by both HTC cases.

### Previous destination-corrected comparison

The destination-arrival correction is measured in
`output/berlin-meso-v3-destination-20261116/current-5000/report/REPORT.html`.
All 5,000 trips complete in both engines, with zero route/distance discrepancies.
Native final-arrival discharge wait is zero for every trip; through-flow and origin
admission remain metered. Journey-time MAE improves from 275.433 s in v2 to 249.854 s;
mean native origin delay improves from 22.446 s to 12.125 s (MATSim: 10.052 s).
All 31 figures and 102 local links pass, and the portable report ZIP is retained at
`output/berlin-meso-v3-destination-20261116/htc-meso-vs-matsim-berlin-report.zip`.
The density-speed law remains unchanged; this is not complete QSim equivalence.

## Reproduce

Requirements: JDK 21, Python 3.11+, the packages in `requirements.txt`, and an
assembled HTC engine. From the platform root:

```sh
python3 tools/matsim-validation/fetch_inputs.py
# The pinned scenario supplies the Maven wrapper.
tools/matsim-validation/input/matsim-berlin/mvnw -B \
  -f tools/matsim-validation/runner/pom.xml clean package -DskipTests
python3 -m unittest discover -s tools/matsim-validation/tests -v
python3 tools/matsim-validation/run_comparison.py \
  --config tools/matsim-validation/protocols/berlin-car-meso-v3-destination.json \
  --output tools/matsim-validation/output/my-fresh-comparison
```

The v2 protocol selects its hash-pinned MESO flow/storage executable. Without an explicit
protocol the runner retains the legacy v1/v10 executable. It verifies the completed
SUMO/HTC prerequisite. The output directory must be
new. Source datasets and dependency libraries are retained unchanged. MATSim uses
its original dependency JARs on the classpath: merging them into one JAR destroys
ImageIO provider package metadata. The two engines run sequentially with four
visible logical processors and a 4 GiB maximum heap; raw commands show exact
settings. Timing includes each process/harness lifecycle, loading and reporting,
and excludes conversion, builds and report generation.

`status.json` tracks each stage. The final report is
`current-5000/report/REPORT.html`; the pilot report is separate and its statistics
are not pooled with the full cohort. Open the report locally without a server.

## Frozen choices and accounting

`protocols/berlin-car-meso-v1.json` fixes selection, capacities, horizon, metrics,
controls and limitations before Berlin predictions. `source-lock.json` pins
public downloads and the source repository commit. All source car legs are
screened before selection, with exclusion counts. Eligible legs retain explicit
whole-second departure times and network routes, including repeated intermediate
roads. The first 5,000 are chosen by departure/person/plan-element order. No
traffic parameter fitting, best-case selection or empirical-equivalence threshold
is applied.

A real three-road preflight establishes the physical boundaries: MATSim inserts
at the **end of the origin activity link**, and ends its destination interval with
`vehicle leaves traffic` rather than a final `left link`. HTC omits the untraversed
origin activity link. That fixture gives 500 m in both engines, with arrivals at
152 s in MATSim and 153 s in native MESO. These are observed model timing differences;
the adapter does not reset positions or adjust clocks to hide them.

Primary journey time is arrival minus the shared scheduled departure. Actual
traffic entry, traffic duration and completed-link distance are also retained.
Every selected ID stays in coverage, including failed, not-departed and
horizon-censored trips. Ordered route entries/exits, repeated roads and valid
unfinished prefixes are audited. Closed link intervals and all entry events are
kept separately, so pending traversals do not disappear from entry counts.

MATSim's automatic strong-component cleaning check is disabled for the deliberate
fixed-route cutout. Every selected route is explicitly validated against allowed
modes and contiguous endpoints, and audited again from execution. No return links
are invented and no route is changed to force a strongly connected graph. MATSim
runs iteration zero only, with source car type, kinematic waves and PassingQ;
stuck-vehicle removal is disabled and the horizon is 36 hours.

## Capacity differences

MATSim uses source hourly flow capacity and geometric storage, both scaled to
0.01 for the official 1% population. Native HTC MESO uses an occupancy threshold
for speed and admission, rather than QSim's flow/storage model. The adapter imports
`max(1, source_capacity * 0.01)` numerically into native `capacity`; the minimum
keeps native integer admission possible. This is an explicit diagnostic mapping,
not physical equivalence or calibration. The report counts clamped values and
fractional lane counts rounded to native integers. Source flow, storage, spillback,
merge priority, per-link rounding and boundary behavior remain named model gaps.

## Attribution

Scenario: Transport Systems Planning and Transport Telematics, Technische
Universität Berlin, [MATSim Open Berlin](https://github.com/matsim-scenarios/matsim-berlin),
commit `04d23cd1147228543282234befc98f2d0a683cb7`, version 6.4. Data and derived
visualizations: CC BY 4.0. Cite the [scenario paper](https://doi.org/10.1016/j.procs.2019.04.120).
The scenario's code is GPL-2.0. The reference uses its pinned MATSim dependency
`2025.0-PR3653`; code and data licenses remain separate.


## Optional separate MESO flow/storage

The new `native_capacity_model: "separate"` protocol option writes independent
`flowVehiclesPerHour` and `storageVehicles` Link inputs. HTC retains its density-speed law
and the legacy density reference; the added controls govern admission and discharge.
Origin-at-end trips use an explicit zero-distance boundary and record actual departure on
successful admission. Pending requests and fractional flow credit survive checkpoints.

See [input fields and limits](../../hyperbolic-time-chamber/docs/MESO_FLOW_STORAGE.md),
[reserved engineering protocol](protocols/native-meso-flow-storage-v1.json), and
[verification](../../hyperbolic-time-chamber/scripts/scenario/native_meso_flow_storage_acceptance_v1_20261116.json).
Six bounded cases pass in both real simulators, including storage/flow budgets and horizon
censoring. Full upstream spillback, QSim kinematic waves and merge priorities remain open.
The density function is preserved; these are operational checks, not equivalent travel-time
predictions or empirical validation. The original v1 Berlin report is unchanged.

`protocols/berlin-car-meso-v2-capacity.json` pins the tested executable for a fresh Berlin
comparison. The completed current report is
`output/berlin-meso-v2-capacity-20261116-r2/current-5000/report/REPORT.html`.
All 5,000 trips completed in both engines with zero route/distance discrepancies.
Journey-time MAE is 275.433 s; HTC mean origin delay is 22.446 s versus MATSim 10.052 s.
This does not improve the earlier v1 MAE (245.647 s). Native storage checks pass on
1,051,814 committed snapshots; 31 PNG/SVG figures and all 102 local report links pass.
The first attempt was interrupted externally before native completion and is excluded;
its completed pilot and reference outputs are preserved separately.
A protocol may supply `native_jar` and
`native_jar_sha256`; the runner verifies the executable before copying it into a fresh output.


The corrected executable and ready-time regression are pinned by
`protocols/berlin-car-meso-v3-destination.json` and
`protocols/native-meso-flow-storage-v3-destination.json`. The latter passes eight
fresh paired cases, checking zero destination wait after physical travel. The earlier
v2 throughput-oracle failure is preserved: QSim kinematic-wave inflow limits can
restrict total destination throughput even when arrivals bypass discharge. The new
check tests endpoint waiting directly and does not change model parameters or fit
travel-time thresholds. All 126 focused engine tests pass.


## PDF charts and tables

Every `report.render(...)` invocation now writes `report/REPORT.pdf` beside the HTML.
The landscape PDF contains the charts (including their plotted legends), captions and
populated summary tables. Methods prose, navigation and the interactive trip explorer
remain in the HTML/CSV. No extra dependency beyond the existing Matplotlib is required.
To export an existing HTML report without rerunning simulations or charts:

```sh
python tools/matsim-validation/report_pdf.py path/to/report/REPORT.html
```

## Compare previous HTC with direct HTC

Use saved case directories, not their `report/` subdirectories. The script verifies
matching selected IDs, source identities, schedules, route counts, model parameters,
and source selection/network/plans/vehicles hashes before comparing. It preserves every
selected status and computes metric deltas on completed pairs. Outputs are HTML, PDF,
PNG/SVG charts, full trip-delta CSV and JSON metrics with source/build receipts.
Historical single-run timings are descriptive, not a causal speedup measurement.

```sh
python tools/matsim-validation/compare_htc_runs.py \
  --previous tools/matsim-validation/output/berlin-meso-v3-destination-20261116/current-5000 \
  --direct tools/matsim-validation/output/berlin-meso-v4-direct-20261117/current-5000 \
  --output tools/matsim-validation/output/my-fresh-htc-comparison
```

Generated comparison: `output/htc-previous-vs-direct-20261117/REPORT.html` and `REPORT.pdf`.


## Reporting throughput experiment

`benchmark_reporting.py` compares one pinned engine across scrape intervals, committed
report batching, opt-in typed Parquet capacity payloads, codecs and writer counts. It uses
unchanged saved Berlin inputs, reverses variant order on alternate repetitions and retains
commands, source/config hashes, process measurements, exact input-derived report counts,
trip/route/distance audits, storage bounds and conditional count differences. `--resume`
continues with the same executable/configuration after a validation correction; it does not
silently rerun or overwrite existing simulator outputs. Prometheus observations are sampled,
so they are not advertised as universally exact terminal counters.

The completed pilot is `output/reporting-performance-20261117/` (12 runs). The full
5,000-trip baseline/tuned experiment is `output/reporting-performance-5000-20261117/`
(four runs). Median loop time falls from 96.652 s to 84.905 s (12.2%); process-to-completion
falls from 149.819 s to 139.920 s (6.6%). CPU is about 9% lower, Parquet output 11% smaller,
and peak sampled RSS 8% higher. These are local repeats, not general speedup guarantees.
HTML and charts/tables-only PDF reports accompany both experiments. Every run passes the
per-vehicle destination audit in `verify_reporting_experiment.py`; all final arrivals have
zero extra discharge wait and no flow debit, with no pending direct work.

See the engine's [reporting controls and validation](../../hyperbolic-time-chamber/docs/REPORTING_PERFORMANCE.md).
