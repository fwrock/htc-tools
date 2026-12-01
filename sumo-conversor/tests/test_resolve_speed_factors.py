import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from resolve_speed_factors import resolve
from run_reference import sha256
import test_convert_sumo as fixtures


class SpeedFactorResolutionTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.ConverterTests()
        self.fixture.setUp()
        self.root,_=self.fixture.run_conversion('resolved','--speed-factors','reference')
        self.trips=self.root/'sumo/tripinfo.xml'
        self.trips.write_text('<tripinfos>'+''.join(f'<tripinfo id="v{i}" speedFactor="{value}"/>'
            for i,value in enumerate((.83,1.12,1.01)))+'</tripinfos>')
        self.record=self.root/'sumo/reference_run.json'
        self.record.write_text(json.dumps(dict(returncode=0,
            input_sha256={str(p.resolve()):sha256(p) for p in (self.root/'sumo/reference.sumocfg',self.root/'sumo/selected.rou.xml')},
            output_sha256={'tripinfo.xml':sha256(self.trips)})))

    def tearDown(self):
        self.fixture.tearDown()

    def update_hash(self):
        d=json.loads(self.record.read_text());d['output_sha256']['tripinfo.xml']=sha256(self.trips)
        self.record.write_text(json.dumps(d))

    def test_verified_factors_are_bound_once_without_modifying_reference_demand(self):
        source=self.root/'sumo/selected.rou.xml';original=source.read_bytes()
        proof=resolve(self.root)
        self.assertEqual(proof['vehicles'],3)
        self.assertEqual([c['data']['content']['microSpeedFactor'] for c in self.fixture.cars(self.root)],[.83,1.12,1.01])
        self.assertEqual(source.read_bytes(),original)
        self.assertEqual(resolve(self.root),proof)
        parity=json.loads((self.root/'parity_report.json').read_text())
        self.assertNotIn('source_speed_factors_await_reference',parity['differences_requiring_review'])
        self.assertEqual(parity['statistics']['htc_reference_speed_factors'],3)
        car=next((self.root/'data').glob('cars_*.json'));car.write_text(car.read_text()+' ')
        with self.assertRaisesRegex(ValueError,'Previously resolved'):
            resolve(self.root)

    def test_malformed_or_incomplete_factors_never_mutate_native_inputs(self):
        before={p:p.read_bytes() for p in (self.root/'data').glob('cars_*.json')}
        original=self.trips.read_text()
        for bad in (original.replace('id="v1"','id="missing"'),original.replace('speedFactor="0.83"','speedFactor="nan"'),
                    original.replace('id="v1"','id="v0"'),'<tripinfos><tripinfo id="v0" speedFactor="1"/></tripinfos>'):
            self.trips.write_text(bad);self.update_hash()
            with self.assertRaises(ValueError):resolve(self.root)
            self.assertEqual({p:p.read_bytes() for p in before},before)
            self.assertFalse((self.root/'speed-factor-resolution.json').exists())

    def test_changed_reference_inputs_and_outputs_are_rejected(self):
        self.trips.write_text(self.trips.read_text()+' ')
        with self.assertRaisesRegex(ValueError,'output'):
            resolve(self.root)
        self.update_hash()
        cfg=self.root/'sumo/reference.sumocfg';cfg.write_text(cfg.read_text()+' ')
        with self.assertRaisesRegex(ValueError,'inputs have changed'):
            resolve(self.root)

    def test_bad_later_native_shards_do_not_partially_update_earlier_ones(self):
        paths=sorted((self.root/'data').glob('cars_*.json'))
        original={p:p.read_bytes() for p in paths}
        for malformed in ('content','identity'):
            for p,data in original.items():p.write_bytes(data)
            actors=json.loads(paths[1].read_text())
            if malformed=='content':actors[0]['data']['content']=None
            else:actors[0]['id']=-123
            paths[1].write_text(json.dumps(actors))
            before={p:p.read_bytes() for p in paths}
            with self.assertRaises(ValueError):resolve(self.root)
            self.assertEqual({p:p.read_bytes() for p in paths},before)
            self.assertFalse((self.root/'speed-factor-resolution.json').exists())
    def test_failed_reference_and_low_precision_are_rejected(self):
        d=json.loads(self.record.read_text());d['returncode']=1;self.record.write_text(json.dumps(d))
        with self.assertRaisesRegex(ValueError,'successful'):
            resolve(self.root)
        d['returncode']=0
        cfg=self.root/'sumo/reference.sumocfg';cfg.write_text(cfg.read_text().replace('value="12"','value="2"'))
        d['input_sha256'][str(cfg.resolve())]=sha256(cfg);self.record.write_text(json.dumps(d))
        with self.assertRaisesRegex(ValueError,'precision'):
            resolve(self.root)
