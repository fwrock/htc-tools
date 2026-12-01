# HTC / SUMO / NGSIM retained-observation comparison

This tool runs fresh predictions from the current HTC production MICRO following
strategy and real SUMO Krauss against the retained, sealed NGSIM Lankershim
observations. It creates an offline HTML report with 16 comparison figures,
28 episode figures, an interactive follower explorer, PNG/SVG exports, CSV metrics,
raw predictions, input receipts and fixed-seed repeat checks.

The experiment measures **conditional longitudinal following and queue release**.
Only the head leader follows its measured trajectory; initialized followers evolve
autonomously. It does not reconstruct a complete corridor or test lane changing,
signals, route choice, whole-network completion or actor scalability. Previously
inspected observations make this a descriptive development benchmark, not a fresh
independent validation study. No physical parameters are fitted here.

## Reproduce

Prerequisites: Python 3.11+ with matplotlib, numpy and plotly; Java matching the
engine build; SUMO/netconvert with TraCI tools; Linux taskset. The source ZIPs under
`hyperbolic-time-chamber/docs/validation/` must remain present.

From the platform root:

```bash
cd hyperbolic-time-chamber
sbt 'testOnly *MicroFieldReplaySpec *DriverRandomnessSpec *DefaultMicroSimulationStrategySpec' assembly
cd ..
python3 -m unittest discover -s tools/ngsim-validation/tests -v
python3 tools/ngsim-validation/run_comparison.py --output tools/ngsim-validation/output/my-fresh-run
```

The output directory must not already exist. Open `report.html` directly; it needs
no server or internet connection. `status.json` records progress. All output stays
under the specified directory; old reports are neither required nor read. To
regenerate analysis and charts from a completed run without changing predictions,
use the same command with `--analyze-only`.

## Experiment design

`protocols/retained-three-way-v1.json` specifies the sources, source hashes, common
parameters, fixed seeds and measurements before the predictions. Source archives,
selection seals, raw payloads, frozen eligibility protocols and recomputed
eligibility are verified. Cohorts remain separate: v2 primary (8 following,
4 queue episodes), v1 reserved (10 following, 2 queue), and v1 development
(3 following, 1 queue). Original unmet recruitment targets stay visible.

Both models receive the same measured vehicle lengths, initial states and prior
head frame at 0.1 s intervals. SUMO inserts vehicles during an unscored setup
step and then resets each follower once to its shared initial state. It never
resets followers during prediction. A synthetic test verifies that changing a
future head frame cannot affect an earlier prediction interval.

Deterministic sigma=0 uses seed 42. Stochastic sigma=0.5 uses seeds 42–46; score
all seeds separately, then average metrics within each episode. Both models have
fixed speedFactor=1. The production HTC RNG and SUMO RNG differ. HTC uses native
following and spacing guards; SUMO uses Krauss with emergencyDecel=9 m/s². Shared
normal deceleration is 4.5 m/s². These implementations are not identical models.

Position errors exclude initialization. Causal speeds use the same past-1-second
least-squares position derivative in observations and predictions. Missing queue
crossings remain coverage failures and make affected headline headway scores
unavailable. Cohort summaries weight episodes equally, not trajectory samples.
The report also shows sample-weighted diagnostic distributions with that label.

Timing includes process startup and input/output overhead. HTC calls its replay
function directly; SUMO receives head controls through TraCI. Each simulator
process uses the same single allowed CPU. These adapter timings do not rank
whole-network simulator speed. Collisions, negative gaps and emergency braking
are retained; externally imposed noisy head trajectories can create inconsistent
spacing, so these diagnostics alone do not establish real-world safety.

## Outputs and attribution

`results.json`, `series.json`, the three CSV files, `provenance.json` and
`data-receipts.json` retain the measurement and source evidence. Per-run folders
contain exact commands, actual SUMO vehicle parameters, full predictions, logs and
timings. `repeat-*` folders repeat both modes with seed 42 in both engines.
The engine JAR is frozen inside each output directory.

NGSIM observations are attributed to USDOT/FHWA. Retained receipts identify
CC BY-SA 3.0; the report preserves attribution and provides the original source
snapshots. Derived observation figures are shared under the same license.
