import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_experiment as experiment


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.config = json.loads((experiment.HERE/'experiments/berlin-5000.json').read_text())
        self.config.update(source_config='source.sumocfg', route_files=['routes.xml'], output='result')
        self.config['engine']['jar'] = 'engine.jar'
        for name in ('source.sumocfg', 'routes.xml', 'engine.jar'):
            (self.root/name).write_bytes(b'fixture')
        self.config['engine']['sha256'] = hashlib.sha256(b'fixture').hexdigest()
        self.path = self.root/'experiment.json'
        self.save()

    def tearDown(self):
        self.temporary.cleanup()

    def save(self):
        self.path.write_text(json.dumps(self.config))

    def test_scale_commands_preserve_steps_and_use_fresh_current_reference(self):
        config = experiment.read_configuration(self.path, self.root)
        stages = experiment.commands(config, self.root/'result', workspace=self.root)
        names = [name for name,_,_ in stages]
        self.assertLess(names.index('sumo'), names.index('htc'))
        convert = stages[0][1]
        self.assertEqual(convert[convert.index('--max-vehicles')+1], '5000')
        self.assertEqual(convert[convert.index('--tick-duration')+1], '0.1')
        self.assertEqual(convert[convert.index('--vehicle-parameters')+1], 'legacy')
        self.assertEqual(convert[convert.index('--speed-factors')+1], 'legacy')
        self.assertEqual(convert[convert.index('--driver-randomness')+1], 'disabled')
        report = stages[-1][1]
        self.assertNotIn('--previous-comparison', report)
        self.assertEqual(report[report.index('--sumo')+1], str(self.root/'result/scenario/sumo/tripinfo.xml'))
        reporting = experiment.reporting_configuration(config['reporting'], self.root/'reports')
        self.assertIn('enabled-strategies=["parquet"]', reporting)
        self.assertIn('compression="zstd"', reporting)

    def test_source_vehicle_parameters_are_an_explicit_experiment_option(self):
        self.config['conversion']['vehicle_parameters']='source'
        self.save()
        config=experiment.read_configuration(self.path,self.root)
        convert=experiment.commands(config,self.root/'result',workspace=self.root)[0][1]
        self.assertEqual(convert.count('--vehicle-parameters'),1)
        self.assertEqual(convert[convert.index('--vehicle-parameters')+1],'source')

    def test_reference_speed_factors_resolve_after_sumo_and_before_native_run(self):
        self.config['conversion'].update(vehicle_parameters='source',speed_factors='reference')
        self.save()
        config=experiment.read_configuration(self.path,self.root)
        names=[stage for stage,_,_ in experiment.commands(config,self.root/'result',workspace=self.root)]
        self.assertLess(names.index('sumo'),names.index('speed-factors'))
        self.assertLess(names.index('speed-factors'),names.index('htc'))

    def test_driver_randomness_is_an_explicit_experiment_option(self):
        self.config['conversion']['driver_randomness']='source'
        self.save()
        config=experiment.read_configuration(self.path,self.root)
        convert=experiment.commands(config,self.root/'result',workspace=self.root)[0][1]
        self.assertEqual(convert.count('--driver-randomness'),1)
        self.assertEqual(convert[convert.index('--driver-randomness')+1],'source')

    def test_changed_executable_and_inconsistent_cohort_are_rejected(self):
        (self.root/'engine.jar').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            experiment.read_configuration(self.path, self.root)
        (self.root/'engine.jar').write_bytes(b'fixture')
        self.config['conversion']['max_vehicles'] = 2000
        self.save()
        with self.assertRaisesRegex(ValueError, 'cohort'):
            experiment.read_configuration(self.path, self.root)

    @unittest.skipUnless(importlib.util.find_spec('pyarrow'), 'optional Parquet dependency')
    def test_failure_is_recorded_and_existing_output_is_preserved(self):
        with patch.object(experiment, 'WORKSPACE', self.root), patch.object(experiment, 'read_configuration', return_value=self.config), \
                patch.object(experiment.shutil, 'disk_usage') as disk, patch.object(experiment, 'commands', return_value=[('broken', [sys.executable, '-c', 'raise SystemExit(7)'], (0,))]):
            disk.return_value.free = 20 * 1024**3
            with self.assertRaisesRegex(RuntimeError, 'broken exited 7'):
                experiment.run(self.path)
            status = json.loads((self.root/'result/status.json').read_text())
            self.assertEqual(status['state'], 'failed')
            self.assertEqual(status['active_stage'], 'broken')
            self.assertEqual(status['completed_stages'], [])
            with self.assertRaisesRegex(ValueError, 'must not exist'):
                experiment.run(self.path)
            self.assertEqual(json.loads((self.root/'result/status.json').read_text()), status)


if __name__ == '__main__':
    unittest.main()
