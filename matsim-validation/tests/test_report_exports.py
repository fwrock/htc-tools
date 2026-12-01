import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compare_htc_runs import align, number
from report_pdf import ReportContent
from measure import native_events
from benchmark_reporting import audit_report_counts
from unittest.mock import patch


class ComparisonGuards(unittest.TestCase):
    def row(self, **changes):
        return dict(source_person='person', source_plan_element='3',
                    scheduled_departure='10', route_links='4', **changes)

    def test_unmatched_trip_is_not_silently_dropped(self):
        with self.assertRaisesRegex(ValueError, 'IDs differ'):
            align({'a': self.row()}, {})

    def test_changed_departure_or_identity_is_rejected(self):
        for field in ('source_person', 'source_plan_element', 'scheduled_departure', 'route_links'):
            changed = self.row(); changed[field] = 'other'
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                align({'a': self.row()}, {'a': changed})

    def test_nonfinite_metrics_are_rejected_and_missing_remains_missing(self):
        self.assertIsNone(number({'value': ''}, 'value'))
        with self.assertRaisesRegex(ValueError, 'Non-finite'):
            number({'value': 'nan'}, 'value')


class ReportCountAudit(unittest.TestCase):
    def fixture(self):
        mapping=[dict(htc_roads=['a','b'],htc_origin_road='origin')]
        counts=dict(enter_link=2,leave_link=2,sumo_tripinfo=1,meso_origin_admitted=1,
                    meso_origin_left=1,meso_capacity_admitted=3,meso_capacity_released=3,meso_entry_queued=1)
        return mapping,counts

    def test_conditional_queue_counts_are_reconciled_per_run(self):
        mapping,counts=self.fixture()
        audit_report_counts(counts,mapping,dict(meso_entry_queued=1))
        counts['meso_entry_queued']=2
        audit_report_counts(counts,mapping,dict(meso_entry_queued=2))

    def test_missing_fixed_records_and_sampled_emissions_are_rejected(self):
        mapping,counts=self.fixture()
        with self.assertRaisesRegex(ValueError,'persisted'):
            audit_report_counts(counts,mapping,dict(meso_entry_queued=2))
        missing=dict(counts);missing.pop('meso_entry_queued')
        with self.assertRaisesRegex(ValueError,'persisted'):
            audit_report_counts(missing,mapping,dict(meso_entry_queued=1))
        counts['leave_link']=1
        with self.assertRaisesRegex(ValueError,'Input-determined'):
            audit_report_counts(counts,mapping,{})


class ParallelWriterAudit(unittest.TestCase):
    def test_parallel_files_are_merged_by_model_and_causal_time(self):
        rows=[dict(event_type='sumo_tripinfo',data={'tick':20},lamport_tick=9),
              dict(event_type='enter_link',data={'tick':10},lamport_tick=5),
              dict(event_type='leave_link',data={'tick':10},lamport_tick=4)]
        with patch('measure.event_records',return_value=iter(rows)):
            result=list(native_events(['a','b'],'parquet'))
        self.assertEqual([r['event_type'] for r,d in result],['leave_link','enter_link','sumo_tripinfo'])


class PdfContent(unittest.TestCase):
    def test_only_charts_captions_and_populated_tables_are_selected(self):
        content = ReportContent()
        content.feed('<h1>Report</h1><p>Excluded prose</p><h2>Summary</h2>'
                     '<table><tr><th>Metric</th></tr><tr><td>5</td></tr></table>'
                     '<figure><h3>Chart &amp; legend</h3><img src="figures/a.png">'
                     '<figcaption>Caption <a>SVG</a> · <a>PNG</a></figcaption></figure>'
                     '<table><tr><th>Empty interactive table</th></tr></table>')
        self.assertEqual(content.tables, [{'title': 'Summary', 'rows': [['Metric'], ['5']]}])
        self.assertEqual(content.figures, [{'title': 'Chart & legend', 'caption': 'Caption', 'image': 'figures/a.png'}])


if __name__ == '__main__':
    unittest.main()
