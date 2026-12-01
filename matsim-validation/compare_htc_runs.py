#!/usr/bin/env python3
"""Compare saved previous/direct HTC cases without rerunning either simulator."""
import argparse
import csv
import hashlib
import html
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from report_pdf import export_pdf


def load_case(path):
    path = Path(path).resolve()
    result = json.loads((path / 'results.json').read_text())
    with (path / 'trip-metrics.csv').open(newline='') as stream:
        records = list(csv.DictReader(stream))
    rows = {row['id']: row for row in records}
    if len(rows) != len(records):
        raise ValueError('Duplicate trip IDs in ' + str(path))
    if len(rows) != result['selected']:
        raise ValueError('CSV does not cover the full selected cohort')
    return path, result, rows


def align(previous, direct):
    if previous.keys() != direct.keys():
        raise ValueError('Selected trip IDs differ; refusing to drop unmatched trips')
    for ident in previous:
        for field in ('source_person', 'source_plan_element', 'scheduled_departure', 'route_links'):
            if previous[ident][field] != direct[ident][field]:
                raise ValueError(f'Trip identity/input mismatch: {ident}, {field}')


def number(row, key):
    value = row.get(key)
    if value in (None, '', 'None'):
        return None
    value = float(value)
    if not np.isfinite(value):
        raise ValueError('Non-finite metric: ' + key)
    return value


def stats(values):
    a = np.asarray(values, dtype=float)
    return dict(n=len(a), changed=int(np.count_nonzero(a)), p95_absolute=float(np.percentile(np.abs(a), 95)) if len(a) else None, mean=float(a.mean()) if len(a) else None,
                median=float(np.median(a)) if len(a) else None,
                p95=float(np.percentile(a, 95)) if len(a) else None,
                mae=float(np.abs(a).mean()) if len(a) else None,
                max_absolute=float(np.abs(a).max()) if len(a) else None)


def compare(previous, direct, output):
    old, a, ar = load_case(previous)
    new, b, br = load_case(direct)
    align(ar, br)
    if b['protocol'].get('native_conservative_transport') != 'direct':
        raise ValueError('Direct case protocol must explicitly identify direct transport')
    fields = ['selection.json', 'matsim-input/network.xml', 'matsim-input/plans.xml', 'matsim-input/vehicles.xml']
    hashes = {field: [hashlib.sha256((p / field).read_bytes()).hexdigest() for p in (old, new)] for field in fields}
    if any(x != y for x, y in hashes.values()):
        raise ValueError('Source selection or reference inputs differ')
    policy_fields = ('seed', 'horizon_seconds', 'capacity_factor', 'storage_factor',
                     'origin_link_position', 'native_capacity_model', 'effective_cell_size_m',
                     'native_destination_arrivals')
    if any(a['protocol'].get(k) != b['protocol'].get(k) for k in policy_fields):
        raise ValueError('Traffic/model protocol parameters differ')
    output = Path(output).resolve(); output.mkdir(parents=True, exist_ok=False)
    metrics = ('journey_time_s', 'traffic_time_s', 'entry_delay_s', 'distance_m')
    rows, deltas = [], {m: [] for m in metrics}
    for ident in ar:
        x, y = ar[ident], br[ident]
        paired = x['htc_status'] == y['htc_status'] == 'completed'
        row = dict(id=ident, source_person=x['source_person'], scheduled_departure=x['scheduled_departure'],
                   previous_status=x['htc_status'], direct_status=y['htc_status'], paired_complete=paired)
        for m in metrics:
            v, w = number(x, 'htc_' + m), number(y, 'htc_' + m)
            if paired and (v is None or w is None):
                raise ValueError(f'Completed trip is missing {m}: {ident}')
            row['previous_' + m], row['direct_' + m] = v, w
            row['delta_' + m] = w - v if paired and v is not None and w is not None else None
            if row['delta_' + m] is not None:
                deltas[m].append(row['delta_' + m])
        rows.append(row)
    result = dict(previous=str(old), direct=str(new), selected=len(rows),
                  paired_complete=sum(r['paired_complete'] for r in rows),
                  builds={label: {'protocol': value['protocol']['id'], 'native_jar_sha256': value['protocol'].get('native_jar_sha256')} for label, value in [('previous', a), ('direct', b)]},
                  sources={str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in [Path(__file__), Path(__file__).with_name('report_pdf.py'), old/'results.json', new/'results.json', old/'trip-metrics.csv', new/'trip-metrics.csv']},
                  counts={'Previous HTC': a['counts']['HTC MESO'], 'HTC direct': b['counts']['HTC MESO']},
                  direct_minus_previous={m: stats(v) for m, v in deltas.items()}, input_sha256=hashes,
                  matsim_agreement={'previous': a['metrics'], 'direct': b['metrics']},
                  execution={'Previous HTC': a['execution']['HTC MESO'], 'HTC direct': b['execution']['HTC MESO']},
                  limitations=['Historical single-run timings do not isolate transport performance.',
                               'Pairwise deltas use completed pairs; all selected statuses remain reported.',
                               'MATSim is a simulation reference, not empirical ground truth.'])
    (output / 'results.json').write_text(json.dumps(result, indent=2) + '\n')
    with (output / 'trip-deltas.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    figures = output / 'figures'; figures.mkdir()
    gallery = []
    def save(fig, name, title, caption):
        fig.suptitle(title); fig.tight_layout(rect=[0, 0, 1, .95])
        for ext in ('png', 'svg'):
            fig.savefig(figures / (name + '.' + ext), dpi=160, bbox_inches='tight')
        plt.close(fig); gallery.append((name, title, caption))
    paired = [r for r in rows if r['paired_complete']]
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    for label, counts in result['counts'].items():
        keys = ['completed', 'unfinished', 'failed', 'not_departed']
        axes[0].plot(keys, [counts.get(k, 0) for k in keys], 'o-', label=label)
    axes[0].set_ylabel('Selected trips'); axes[0].legend()
    delta = deltas['journey_time_s']; axes[1].hist(delta, bins=50)
    axes[1].set(xlabel='Direct − previous journey time (s)', ylabel='Completed pairs')
    save(fig, 'completion-deltas', 'Completion and journey-time changes', 'All selected trips remain in coverage. The histogram uses completed pairs only; positive differences mean longer journeys in direct.')
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    x = [r['previous_journey_time_s'] for r in paired]; y = [r['direct_journey_time_s'] for r in paired]
    axes[0].scatter(x, y, s=5, alpha=.3); limit = max([1, *x, *y]); axes[0].plot([0, limit], [0, limit], 'k--')
    axes[0].set(xlabel='Previous HTC journey (s)', ylabel='Direct HTC journey (s)')
    axes[1].scatter([float(r['scheduled_departure']) / 3600 for r in paired], delta, s=5, alpha=.3)
    axes[1].axhline(0, color='black', lw=.7); axes[1].set(xlabel='Scheduled departure (hours)', ylabel='Direct − previous journey (s)')
    save(fig, 'journey-pairs', 'Matched HTC journey times', 'Trips are matched by ID with identical source identities, schedules and selected routes. Independent same-tick ordering may alter competition outcomes.')
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    for ax, metric in zip(axes, ['entry_delay_s', 'distance_m']):
        ax.hist(deltas[metric], bins=40); ax.set(xlabel='Direct − previous ' + metric, ylabel='Completed pairs')
    save(fig, 'entry-distance', 'Entry delay and physical distance changes', 'Deltas use the same completed trip pairs. Missing and censored trips are retained in the completion table.')
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    labels = list(result['execution'])
    axes[0].bar(labels, [v['wall_seconds'] for v in result['execution'].values()])
    axes[0].set_ylabel('Process/harness wall time (s)')
    axes[1].bar(labels, [v['measurement']['peakAggregateRssBytes'] / 1024**3 for v in result['execution'].values()])
    axes[1].set_ylabel('Peak sampled RSS (GiB)')
    save(fig, 'resources', 'Historical execution resources', 'One run per build, including startup, loading and reporting. Host activity and measurement differences prevent causal attribution of speed changes.')
    def table(headers, values):
        return '<table><tr>' + ''.join('<th>' + html.escape(str(v)) + '</th>' for v in headers) + '</tr>' + ''.join('<tr>' + ''.join('<td>' + html.escape(str(v)) + '</td>' for v in row) + '</tr>' for row in values) + '</table>'
    def fmt(value):
        return 'Unavailable' if value is None else f'{value:.3f}'
    tables = '<h2>Completion</h2>' + table(['Run', 'Selected', 'Completed', 'Unfinished', 'Failed', 'Not departed'], [[k, v['selected'], v['completed'], v['unfinished'], v['failed'], v['not_departed']] for k, v in result['counts'].items()])
    tables += '<h2>Direct minus previous HTC</h2>' + table(['Metric', 'Pairs', 'Mean delta', 'Median delta', 'P95 delta', 'Mean absolute delta', 'Max absolute delta'], [[k, v['n'], *[fmt(v[x]) for x in ['mean', 'median', 'p95', 'mae', 'max_absolute']]] for k, v in result['direct_minus_previous'].items()])
    tables += '<h2>Agreement against MATSim</h2>' + table(['Run', 'Journey MAE s', 'Journey bias s', 'Distance MAE m'], [[k, *[fmt(v[m][s]) for m, s in [('journey_time_s', 'mae'), ('journey_time_s', 'bias'), ('distance_m', 'mae')]]] for k, v in result['matsim_agreement'].items()])
    tables += '<h2>Measured resources</h2>' + table(['Run', 'Wall s', 'Sampled CPU s', 'Peak RSS GiB'], [[k, fmt(v['wall_seconds']), fmt(v['measurement']['cpuSeconds']), fmt(v['measurement']['peakAggregateRssBytes'] / 1024**3)] for k, v in result['execution'].items()])
    charts = ''.join(f'<figure><h3>{html.escape(title)}</h3><img src="figures/{name}.png"><figcaption>{html.escape(caption)}</figcaption></figure>' for name, title, caption in gallery)
    content = '<!doctype html><meta charset="utf-8"><title>HTC direct versus previous HTC</title><style>body{font:15px/1.5 sans-serif;max-width:1200px;margin:30px auto}table{border-collapse:collapse;width:100%}td,th{padding:8px;border:1px solid #ccc}img{width:100%}figure{margin:30px 0}</style><h1>HTC direct versus previous HTC</h1>'
    content += '<p>Saved outputs only; no simulator rerun. Source inputs match by SHA-256. All selected trip IDs are retained.</p><p>' + html.escape(' '.join(result['limitations'])) + '</p>' + tables + charts
    content += '<p><a href="REPORT.pdf">Charts and tables PDF</a> · <a href="trip-deltas.csv">All trip deltas</a> · <a href="results.json">Machine-readable results</a></p>'
    (output / 'REPORT.html').write_text(content)
    export_pdf(output / 'REPORT.html')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--previous', required=True, type=Path, help='Previous case directory containing results.json and trip-metrics.csv')
    parser.add_argument('--direct', required=True, type=Path, help='Direct case directory')
    parser.add_argument('--output', required=True, type=Path, help='Fresh output directory')
    args = parser.parse_args()
    result = compare(args.previous, args.direct, args.output)
    print(json.dumps(dict(selected=result['selected'], paired_complete=result['paired_complete'], deltas=result['direct_minus_previous']), indent=2))
