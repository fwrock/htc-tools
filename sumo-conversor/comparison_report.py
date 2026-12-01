"""Presentation and diagnostic summaries for SUMO-reference comparisons."""
from __future__ import annotations

from collections import Counter
import math
import statistics


def percentile(values, probability):
    if not values:
        return None
    ordered = sorted(values)
    index = (len(ordered) - 1) * probability
    low = int(index)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (index - low)


def enrich(report, rows):
    cohort = report["cohort_size"]
    paired = [r for r in rows if r["delta_duration"] is not None]
    errors = [r["delta_duration"] for r in paired]
    coverage = 100 * len(paired) / cohort if cohort else None
    summary = {
        "paired_coverage_percent": coverage,
        "coverage_denominator": "union of reference, candidate and expected vehicle IDs",
        "reference_missing_records": sum(r["reference_status"] == "missing" for r in rows),
        "candidate_missing_records": sum(r["candidate_status"] == "missing" for r in rows),
        "completion_count_delta": report["candidate"].get("completed", 0) - report["reference"].get("completed", 0),
        "completion_status_disagreements": sum((r["reference_status"] == "completed") != (r["candidate_status"] == "completed") for r in rows),
        "median_signed_duration_error_seconds": statistics.median(errors) if errors else None,
        "p90_absolute_duration_error_seconds": percentile([abs(e) for e in errors], .90),
        "p95_absolute_duration_error_seconds": percentile([abs(e) for e in errors], .95),
        "candidate_shorter_duration_count": sum(e < 0 for e in errors),
        "candidate_longer_duration_count": sum(e > 0 for e in errors),
        "equal_duration_count": sum(e == 0 for e in errors),
        "reference_completion_reasons": dict(Counter(r["reference_completion_reason"] or "not reported" for r in rows if r["reference_status"] != "missing")),
        "candidate_completion_reasons": dict(Counter(r["candidate_completion_reason"] or "not reported" for r in rows if r["candidate_status"] != "missing")),
    }
    distances = [r["delta_routeLength"] for r in paired if r.get("delta_routeLength") is not None]
    summary["distance_p95_absolute_m"] = percentile([abs(v) for v in distances], .95)
    summary["duration_bias_percent_of_reference_mean"] = (
        100 * report["metrics"]["duration"]["bias"] / report["metrics"]["duration"]["reference_mean"]
        if report["metrics"]["duration"]["reference_mean"] else None)
    components = [r for r in paired if all(r.get(f"{side}_waitingTime") is not None and
                  0 <= r[f"{side}_waitingTime"] <= r[f"{side}_duration"] for side in ("reference", "candidate"))]
    summary["time_components"] = {"n": len(components), **{
        side: {"waiting": statistics.fmean(r[f"{side}_waitingTime"] for r in components),
               "remaining": statistics.fmean(r[f"{side}_duration"] - r[f"{side}_waitingTime"] for r in components)}
        for side in ("reference", "candidate")} } if components else {"n": 0}
    report["report_version"] = "3.0"
    report["diagnostics"] = summary
    checks = []
    available = {
        "max_duration_mae_seconds": (report["metrics"]["duration"]["mae"], "<=", "Travel-time MAE", "s"),
        "max_duration_p95_absolute_seconds": (summary["p95_absolute_duration_error_seconds"], "<=", "Travel-time P95 absolute error", "s"),
        "min_paired_coverage_percent": (coverage, ">=", "Paired completed coverage", "%"),
        "max_completion_gap_vehicles": (abs(summary["completion_count_delta"]), "<=", "Absolute completed-count gap", "vehicles"),
    }
    for key, limit in report.get("thresholds", {}).items():
        value, operator, label, unit = available[key]
        met = None if value is None else value <= limit if operator == "<=" else value >= limit
        checks.append({"label": label, "value": value, "operator": operator, "limit": limit, "unit": unit, "met": met})
    status = ("not_assessed" if not checks else "exceeded" if any(c["met"] is False for c in checks)
              else "unavailable" if any(c["met"] is None for c in checks) else "met")
    parity = report.get("scenario_parity")
    report["assessment"] = {"numeric_criteria": status, "checks": checks,
        "model_parity": "blocked" if parity is not None and not parity.get("strict_validation_ready") else "not_established",
        "interpretation": "Numeric criteria apply only to this run pair. They do not establish simulator validation or physical-model equivalence."}
    insights = []
    if errors:
        bias = report["metrics"]["duration"]["bias"]
        direction = "longer" if bias > 0 else "shorter" if bias < 0 else "equal"
        insights.append(f"For {len(paired):,} paired completed trips, candidate durations average {abs(bias):.3f} s {direction} than SUMO; MAE is {report['metrics']['duration']['mae']:.3f} s.")
        insights.append(f"The empirical 95th percentile of absolute duration error is {summary['p95_absolute_duration_error_seconds']:.3f} s. It is a descriptive sample percentile, not a confidence bound.")
        for key, label in (("depart", "Departure-time"), ("routeLength", "Route-distance")):
            metric = report["metrics"][key]
            if metric["n"] and metric["mae"] > 0:
                insights.append(f"{label} MAE is {metric['mae']:.3f} {metric['unit']} across {metric['n']} pairs. Review alignment and measurement definitions before attributing duration errors to car-following behavior.")
    else:
        insights.append("No trips completed in both outputs. Travel-time error statistics are unavailable.")
    if summary["completion_status_disagreements"]:
        insights.append(f"Completion status differs for {summary['completion_status_disagreements']:,} vehicle IDs; inspect the status transitions and missing records before interpreting paired errors.")
    waiting = report["metrics"]["waitingTime"]
    if waiting["n"]:
        insights.append(f"Reported mean waiting time is {waiting['reference_mean']:.3f} s in SUMO and "
                        f"{waiting['candidate_mean']:.3f} s in the candidate across {waiting['n']:,} usable pairs. "
                        "This difference is descriptive; it does not identify its cause.")
    if len(paired) < 30:
        insights.append("Fewer than 30 paired completed trips are available. This report describes this sample; it does not establish stability across demand or random seeds.")
    report["findings"] = insights


def charts(out, rows):
    paired = [r for r in rows if r["delta_duration"] is not None]
    if not paired:
        return None
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import pyplot as plt
    except ImportError:
        return None
    # Bound vector output while using the full sample for summaries and histogram counts.
    stride = max(1, math.ceil(len(paired) / 5000))
    shown = paired[::stride]
    reference = [r["reference_duration"] for r in shown]
    candidate = [r["candidate_duration"] for r in shown]
    delta = [r["delta_duration"] for r in paired]
    color, accent = "#2563a6", "#bd5135"
    with plt.rc_context({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
                         "axes.labelcolor": "#22384c", "axes.titleweight": "bold", "svg.fonttype": "none"}):
        fig, axes = plt.subplots(2, 2, figsize=(12, 8.2), layout="constrained")
        ax = axes[0, 0]
        maximum = max([1, *reference, *candidate]) * 1.05
        ax.scatter(reference, candidate, color=color, s=26, alpha=.7, edgecolors="none")
        ax.plot([0, maximum], [0, maximum], "--", color=accent, linewidth=1, label="Equal duration")
        ax.set(xlabel="SUMO duration (s)", ylabel="Candidate duration (s)", title="Travel-time agreement", xlim=(0, maximum), ylim=(0, maximum))
        ax.legend(frameon=False)
        ax = axes[0, 1]
        ax.hist(delta, bins=min(40, max(1, math.ceil(math.sqrt(len(delta))))), color=color, alpha=.85)
        ax.axvline(0, linestyle="--", color=accent)
        ax.set(xlabel="Candidate − SUMO duration (s)", ylabel="Vehicles", title="Signed error distribution")
        ax = axes[1, 0]
        absolute = sorted(abs(e) for e in delta)
        indices = list(range(0, len(absolute), stride))
        if indices[-1] != len(absolute) - 1:
            indices.append(len(absolute) - 1)
        ax.step([0, *[absolute[i] for i in indices]], [0, *[100 * (i + 1) / len(absolute) for i in indices]], where="post", color=color)
        ax.set(xlabel="Absolute duration error (s)", ylabel="Paired trips (%)", title="Empirical cumulative error", ylim=(0, 102))
        ax = axes[1, 1]
        ax.scatter([r["reference_depart"] for r in shown], [r["delta_duration"] for r in shown], color=color, s=26, alpha=.7, edgecolors="none")
        ax.axhline(0, linestyle="--", color=accent)
        ax.set(xlabel="SUMO actual departure time (s)", ylabel="Duration error (s)", title="Error by departure time")
        for ax in axes.flat:
            ax.grid(alpha=.16)
            ax.set_axisbelow(True)
        fig.suptitle(f"Paired completed trips · n = {len(paired):,}", fontsize=15, weight="bold")
        figures = out / "figures"
        figures.mkdir(exist_ok=True)
        fig.savefig(figures / "trip_diagnostics.png", dpi=180, facecolor="white")
        fig.savefig(figures / "trip_diagnostics.svg", facecolor="white")
        plt.close(fig)
        fig, axes = plt.subplots(1, 2, figsize=(12, 4.3), layout="constrained")
        distance = [r["delta_routeLength"] for r in paired if r.get("delta_routeLength") is not None]
        if distance:
            axes[0].hist(distance, bins=min(40, max(1, math.ceil(math.sqrt(len(distance))))), color=color)
            axes[0].axvline(0, linestyle="--", color=accent, linewidth=1)
            axes[0].set(xlabel="Candidate − SUMO distance (m)", ylabel="Vehicles",
                        title=f"Physical distance differences · n = {len(distance):,}")
        else:
            axes[0].text(.5, .5, "No paired distance measurements", ha="center", va="center", transform=axes[0].transAxes)
        components = [r for r in paired if all(r.get(f"{side}_waitingTime") is not None and
                      0 <= r[f"{side}_waitingTime"] <= r[f"{side}_duration"] for side in ("reference", "candidate"))]
        if components:
            waits = [statistics.fmean(r[f"{s}_waitingTime"] for r in components) for s in ("reference", "candidate")]
            remaining = [statistics.fmean(r[f"{s}_duration"] - r[f"{s}_waitingTime"] for r in components) for s in ("reference", "candidate")]
            axes[1].barh([1, 0], remaining, color=color, label="Remaining trip time")
            axes[1].barh([1, 0], waits, left=remaining, color=accent, label="Reported waiting")
            maximum = max(a+b for a,b in zip(waits, remaining)) or 1
            for y, value in zip([1, 0], [a+b for a,b in zip(waits, remaining)]):
                axes[1].text(value + maximum * .02, y, f"{value:,.1f} s", va="center", fontsize=9)
            axes[1].set(yticks=[1, 0], yticklabels=["SUMO", "Candidate"], xlim=(0, maximum * 1.22),
                        xlabel="Mean seconds per trip", title=f"Reported time components · n = {len(components):,}")
            axes[1].legend(loc="upper center", bbox_to_anchor=(.5, -.18), ncol=2, frameon=False, fontsize=9)
        else:
            axes[1].text(.5, .5, "Waiting-time components unavailable", ha="center", va="center", transform=axes[1].transAxes)
        for ax in axes:
            ax.grid(alpha=.16)
            ax.set_axisbelow(True)
        fig.savefig(figures / "distance_and_waiting.png", dpi=180, facecolor="white")
        fig.savefig(figures / "distance_and_waiting.svg", facecolor="white")
        plt.close(fig)
    from expanded_charts import expanded_charts
    gallery=expanded_charts(out,rows)
    return {"gallery":gallery,"total_figures":2+len(gallery),
            "png": "figures/trip_diagnostics.png", "svg": "figures/trip_diagnostics.svg",
            "detail_png": "figures/distance_and_waiting.png", "detail_svg": "figures/distance_and_waiting.svg",
            "paired_n": len(paired), "scatter_points": len(shown)}


def render_html(report, rows, out, formatted):
    from report_presentation import render_html as render
    return render(report, rows, out, formatted)
