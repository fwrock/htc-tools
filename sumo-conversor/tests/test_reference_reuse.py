import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from run_reference import reuse_reference, sha256


class ReferenceReuseTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory()
        self.root=Path(self.temporary.name)
        self.old,self.new=self.root/'old',self.root/'new'
        self.net=self.root/'network.xml';self.net.write_text('<net/>')
        for root in (self.old,self.new):
            (root/'sumo').mkdir(parents=True)
            (root/'sumo/selected.rou.xml').write_text('<routes/>')
            (root/'sumo/reference.sumocfg').write_text(f'''<configuration><input><net-file value="{self.net}"/>
                <route-files value="{root/'sumo/selected.rou.xml'}"/></input><time><end value="100"/></time>
                <output><tripinfo-output value="{root/'sumo/tripinfo.xml'}"/>
                <summary-output value="{root/'sumo/summary.xml'}"/><tripinfo-output.write-unfinished value="true"/></output></configuration>''')
        for name in ('tripinfo.xml','summary.xml'):(self.old/'sumo'/name).write_text('<completed/>')
        inputs=[self.net,self.old/'sumo/selected.rou.xml',self.old/'sumo/reference.sumocfg']
        (self.old/'sumo/reference_run.json').write_text(json.dumps(dict(returncode=0,sumo_version='fixture version',
            input_sha256={str(p):sha256(p) for p in inputs})))
        self.mock=patch('run_reference.subprocess.run');self.process=self.mock.start();self.process.return_value.stdout='fixture version\n'

    def tearDown(self):
        self.mock.stop();self.temporary.cleanup()

    def test_matching_reference_is_copied_with_explicit_reuse_provenance(self):
        result=reuse_reference(self.new,self.old)
        self.assertTrue(result['reference_reuse']['passed'])
        self.assertEqual(sha256(self.new/'sumo/tripinfo.xml'),sha256(self.old/'sumo/tripinfo.xml'))
        with self.assertRaisesRegex(ValueError,'must not already exist'):
            reuse_reference(self.new,self.old)

    def test_changed_demand_source_or_effective_options_are_rejected(self):
        path=self.new/'sumo/selected.rou.xml';path.write_text('<changed/>')
        with self.assertRaisesRegex(ValueError,'Selected demand differs'):
            reuse_reference(self.new,self.old)
        path.write_text('<routes/>')
        cfg=self.new/'sumo/reference.sumocfg';original=cfg.read_text();cfg.write_text(original.replace('value="true"','value="false"'))
        with self.assertRaisesRegex(ValueError,'Effective SUMO configuration differs'):
            reuse_reference(self.new,self.old)
        cfg.write_text(original);self.net.write_text('<changed/>')
        with self.assertRaisesRegex(ValueError,'inputs have changed'):
            reuse_reference(self.new,self.old)
