import contextlib
import gzip
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("convert_sumo", ROOT / "convert_sumo.py")
converter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(converter)
reference_spec = importlib.util.spec_from_file_location("run_reference", ROOT / "run_reference.py")
reference = importlib.util.module_from_spec(reference_spec)
reference_spec.loader.exec_module(reference)

NET = '''<net>
<location netOffset="0,0" projParameter="!"/>
<edge id="west#0" from="a" to="b"><lane id="west#0_0" index="0" speed="10" length="100"/></edge>
<edge id="east" from="b" to="c"><lane id="east_0" index="0" speed="20" length="200"/></edge>
<edge id="back" from="c" to="a"><lane id="back_0" index="0" speed="10" length="300"/></edge>
<edge id=":b_0" function="internal"><lane id=":b_0_0" speed="5" length="7"/></edge>
<edge id="walk" from="a" to="c"><lane id="walk_0" allow="pedestrian" speed="1" length="50"/></edge>
<junction id="a" x="0" y="0"/><junction id="b" x="100" y="0"/><junction id="c" x="300" y="0"/>
<connection from="west#0" to="east" fromLane="0" toLane="0" tl="tls" linkIndex="0"/>
<connection from="east" to="back" fromLane="0" toLane="0"/>
<connection from="back" to="west#0" fromLane="0" toLane="0"/>
<tlLogic id="tls" type="static" programID="0" offset="3"><phase duration="10" state="G"/><phase duration="10" state="r"/></tlLogic>
</net>'''
DEMAND = '''<routes>
<vType id="car" length="5" accel="1.5" decel="4.5" minGap="2" tau="1" sigma="0.5"/>
<route id="shared" edges="west#0 east"/>
<vehicle id="v0" type="car" depart="0" route="shared" departPos="12"/>
<vehicle id="v1" type="car" depart="2"><route edges="west#0 east back west#0 east"/></vehicle>
<vehicle id="v2" type="car" depart="8" route="shared"/>
</routes>'''


class ConverterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / "map.net.xml").write_text(NET)
        with gzip.open(self.base / "cars.rou.gz", "wt") as f:
            f.write(DEMAND)
        (self.base / "source.sumocfg").write_text('''<configuration><input>
          <net-file value="map.net.xml"/><route-files value="cars.rou.gz"/></input>
          <time><step-length value="0.5"/></time><random_number><seed value="251920"/></random_number>
          <processing><time-to-teleport value="120"/></processing></configuration>''')

    def tearDown(self):
        self.tmp.cleanup()

    def run_conversion(self, name="result", *flags):
        args = converter.parser().parse_args(["--sumocfg", str(self.base / "source.sumocfg"),
                   "--output", str(self.base / name), "--end", "10", "--duration", "20",
                   "--items-per-file", "1", *flags])
        with contextlib.redirect_stdout(io.StringIO()):
            result = converter.convert(args)
        return self.base / name, result

    def cars(self, path):
        return [a for f in sorted((path / "data").glob("cars_*.json")) for a in json.loads(f.read_text())]

    def test_fixed_routes_units_signals_and_unchanged_reference(self):
        out, report = self.run_conversion()
        cars = self.cars(out)
        self.assertEqual(len(cars), 3)
        self.assertEqual(len(cars[1]["data"]["content"]["precomputedRoute"]), 5)
        self.assertFalse(report["strict_validation_ready"])
        links = json.loads((out / "data/links_0.json").read_text())
        self.assertEqual(links[0]["data"]["content"]["speedLimit"], 36)
        mapping = json.loads((out / "id_map.json").read_text())
        self.assertNotIn(":b_0", mapping["link"])
        self.assertNotIn("walk", mapping["link"])
        ids = [i for group in mapping.values() for i in group.values()]
        self.assertEqual(len(ids), len(set(ids)))
        signal = json.loads((out / "data/traffic_signals_0.json").read_text())[0]
        self.assertEqual(signal["data"]["content"]["offset"], 3)
        cfg = ET.parse(out / "sumo/reference.sumocfg").getroot()
        self.assertEqual(cfg.find("time/step-length").get("value"), "0.5")
        self.assertEqual(cfg.find("random_number/seed").get("value"), "251920")
        reference = ET.parse(out / "sumo/selected.rou.xml").getroot()
        self.assertEqual(reference.find("vType").get("accel"), "1.5")
        self.assertEqual(reference.find("vehicle").get("departPos"), "12")
        self.assertEqual(reference.find("vehicle/route").get("edges"), "west#0 east")
        sim = json.loads((out / "simulation.json").read_text())
        for source in sim["actorsDataSources"]:
            self.assertTrue(Path(source["dataSource"]["info"]["path"]).is_file())
        self.assertTrue((out / "streets.csv").exists())

    def test_import_defaults_enable_lane_changes_only_in_micro_mode(self):
        micro, _ = self.run_conversion("default-micro")
        meso, _ = self.run_conversion("default-meso", "--simulation-mode", "MESO", "--signals", "off")
        for path, model in ((micro,"Mobil"),(meso,"Disabled")):
            link = json.loads((path / "data/links_0.json").read_text())[0]["data"]["content"]
            self.assertEqual(link["laneChanging"]["model"],model)
            self.assertEqual(link['microEntry']['enabled'],model=='Mobil')

    def test_source_vehicle_gap_reaction_and_speed_caps_are_imported(self):
        with gzip.open(self.base / 'cars.rou.gz', 'wt') as stream:
            stream.write(DEMAND.replace('minGap="2" tau="1"',
                'minGap="3.5" tau="1.7" maxSpeed="7"'))
        out, report = self.run_conversion('source-parameters')
        for car in self.cars(out):
            content = car['data']['content']
            self.assertEqual([content[k] for k in ('microMinGap','microReactionTime','microMaxSpeed')], [3.5,1.7,7])
        gaps = report['differences_requiring_review']
        self.assertNotIn('vtypes_with_unmapped_minGap', gaps)
        self.assertNotIn('vtypes_with_unmapped_tau', gaps)
        self.assertNotIn('source_vtype_max_speed_not_configurable_in_htc', gaps)
        source = ET.parse(out/'sumo/selected.rou.xml').find('vType')
        self.assertEqual(source.get('maxSpeed'),'7')
        legacy, legacy_report = self.run_conversion('legacy-parameters','--vehicle-parameters','legacy')
        self.assertNotIn('microMinGap',self.cars(legacy)[0]['data']['content'])
        self.assertEqual(legacy_report['differences_requiring_review']['vtypes_with_unmapped_minGap'],1)

    def test_source_vehicle_defaults_and_invalid_values(self):
        with gzip.open(self.base/'cars.rou.gz','wt') as stream:
            stream.write(DEMAND.replace(' minGap="2" tau="1"',''))
        out, _ = self.run_conversion('default-parameters')
        c = self.cars(out)[0]['data']['content']
        self.assertEqual([c[k] for k in ('microMinGap','microReactionTime','microMaxSpeed')],[2.5,1,55.55])
        for i, attribute in enumerate(('minGap="-1"','tau="0"','maxSpeed="nan"')):
            with gzip.open(self.base/'cars.rou.gz','wt') as stream:
                stream.write(DEMAND.replace('minGap="2" tau="1"',attribute))
            with self.assertRaisesRegex(ValueError,'Invalid'):
                self.run_conversion(f'invalid-parameters-{i}')

    def test_fixed_speed_factors_and_desired_caps_preserve_source_values(self):
        with gzip.open(self.base/'cars.rou.gz','wt') as stream:
            stream.write(DEMAND.replace('sigma="0.5"','sigma="0" speedFactor="0.8" speedDev="0" desiredMaxSpeed="6"'))
        out,report=self.run_conversion('fixed-speeds')
        for car in self.cars(out):
            self.assertEqual(car['data']['content']['microSpeedFactor'],.8)
            self.assertEqual(car['data']['content']['microDesiredMaxSpeed'],6)
        self.assertNotIn('vtypes_with_unmapped_speed_distribution',report['differences_requiring_review'])

    def test_reference_speed_factors_are_explicitly_pending_until_resolved(self):
        out,report=self.run_conversion('reference-speeds','--speed-factors','reference')
        self.assertEqual(report['differences_requiring_review']['source_speed_factors_await_reference'],3)
        self.assertEqual(ET.parse(out/'sumo/reference.sumocfg').find('output/precision').get('value'),'12')
        self.assertNotIn('microSpeedFactor',self.cars(out)[0]['data']['content'])
        with self.assertRaisesRegex(ValueError,'require source'):
            self.run_conversion('bad-reference','--speed-factors','reference','--vehicle-parameters','legacy')

    def test_source_sigma_and_seed_are_optional_native_inputs(self):
        out,report=self.run_conversion('stochastic','--driver-randomness','source','--sumo-step','0.1','--seed','123')
        for car in self.cars(out):
            self.assertEqual(car['data']['content']['microSigma'],.5)
            self.assertEqual(car['data']['content']['microRandomSeed'],123)
        self.assertEqual(report['statistics']['htc_stochastic_cars'],3)
        self.assertNotIn('vtypes_with_unmapped_sigma',report['differences_requiring_review'])
        self.assertIn('driver_randomness_uses_native_counter_stream',report['differences_requiring_review'])
        legacy,_=self.run_conversion('no-noise')
        self.assertNotIn('microSigma',self.cars(legacy)[0]['data']['content'])

    def test_native_lc2013_is_selectable_with_source_parameters_and_explicit_limits(self):
        with gzip.open(self.base/'cars.rou.gz','wt') as stream:
            stream.write(DEMAND.replace('sigma="0.5"','sigma="0.5" lcStrategic="2" lcCooperative="0.3" lcKeepRight="0" lcAssertive="0.5"'))
        out,report=self.run_conversion('lc2013','--lane-changing','lc2013')
        self.assertEqual(json.loads((out/'data/links_0.json').read_text())[0]['data']['content']['laneChanging']['model'],'Lc2013')
        for car in self.cars(out):
            params=car['data']['content']['microLc2013']
            self.assertEqual([params[k] for k in ('strategic','cooperative','keepRight')],[2,.3,0])
        self.assertIn('native_lc2013_is_supported_subset',report['differences_requiring_review'])
        self.assertNotIn('sumo_lc2013_differs_from_native_mobil',report['differences_requiring_review'])
        self.assertEqual(report['differences_requiring_review']['unsupported_lc2013_parameters_require_review'],1)
        with self.assertRaisesRegex(ValueError,'requires MICRO'):
            self.run_conversion('lc-meso','--lane-changing','lc2013','--simulation-mode','MESO')

    def test_source_randomness_rejects_unsupported_cadence_and_invalid_sigma(self):
        with self.assertRaisesRegex(ValueError,'sigmaStep'):
            self.run_conversion('cadence','--driver-randomness','source')
        for index,value in enumerate(('nan','-0.1','1.1')):
            with gzip.open(self.base/'cars.rou.gz','wt') as stream:
                stream.write(DEMAND.replace('sigma="0.5"',f'sigma="{value}"'))
            with self.assertRaisesRegex(ValueError,'Invalid sigma'):
                self.run_conversion(f'bad-sigma-{index}','--driver-randomness','source','--sumo-step','0.1')
        with gzip.open(self.base/'cars.rou.gz','wt') as stream:
            stream.write(DEMAND.replace('sigma="0.5"','sigma="0.5" sigmaStep="1"'))
        with self.assertRaisesRegex(ValueError,'sigmaStep'):
            self.run_conversion('slow-cadence','--driver-randomness','source','--sumo-step','0.1')

    def test_queued_entry_is_an_explicit_native_input_option(self):
        queued,_=self.run_conversion('queued','--micro-entry','queued')
        legacy,_=self.run_conversion('legacy','--micro-entry','legacy')
        for path,expected in ((queued,True),(legacy,False)):
            for file in (path/'data').glob('links_*.json'):
                for actor in json.loads(file.read_text()):
                    self.assertEqual(actor['data']['content']['microEntry']['enabled'],expected)
        with self.assertRaisesRegex(ValueError,'Queued entry requires MICRO'):
            self.run_conversion('bad-meso-entry','--simulation-mode','MESO','--micro-entry','queued')

    def test_fine_clock_scales_ticks_and_preserves_physical_reference_times(self):
        out, report = self.run_conversion("fine", "--tick-duration", "0.1", "--sumo-step", "0.1")
        simulation=json.loads((out/"simulation.json").read_text())
        self.assertEqual((simulation["tickDuration"],simulation["endTick"],simulation["duration"]),(.1,200,200))
        self.assertEqual([c["data"]["content"]["startTick"] for c in self.cars(out)],[0,20,80])
        for path in (out/"data").glob("links_*.json"):
            self.assertTrue(all(a["data"]["content"]["microTicksPerGlobalTick"]==1 for a in json.loads(path.read_text())))
        signal=json.loads((out/"data/traffic_signals_0.json").read_text())[0]["data"]["content"]
        self.assertEqual((signal["cycleDuration"],signal["offset"]),(200,30))
        self.assertEqual(signal["program"]["initialElapsedSeconds"],7)
        self.assertEqual(signal["program"]["stages"][0]["durationSeconds"],10)
        self.assertEqual(report["time_parameters"]["htc_global_tick_seconds"],.1)
        self.assertEqual(ET.parse(out/"sumo/reference.sumocfg").find("time/end").get("value"),"20")
        self.assertEqual([float(v.get("depart")) for v in ET.parse(out/"sumo/selected.rou.xml").findall("vehicle")],[0,2,8])

    def test_fractional_departures_must_align_with_the_selected_clock(self):
        with gzip.open(self.base/"cars.rou.gz","wt") as stream:
            stream.write(DEMAND.replace('depart="0"','depart="0.3"'))
        out,_=self.run_conversion("fractional", "--tick-duration","0.1")
        self.assertEqual(self.cars(out)[0]["data"]["content"]["startTick"],3)
        with gzip.open(self.base/"cars.rou.gz","wt") as stream:
            stream.write(DEMAND.replace('depart="0"','depart="0.25"'))
        with self.assertRaisesRegex(ValueError,"not aligned"):
            self.run_conversion("off-grid","--tick-duration","0.1")

    def test_invalid_runtime_clocks_and_micro_step_ratios_are_rejected(self):
        for index,flags in enumerate((('--tick-duration','0.3'),('--tick-duration','0'),
            ('--tick-duration','0.1','--micro-step','0.2'),('--tick-duration','0.1','--simulation-mode','MESO'))):
            with self.subTest(flags=flags),self.assertRaises(ValueError):
                self.run_conversion(f"invalid-clock-{index}",*flags)
        out,_=self.run_conversion("two-substeps","--tick-duration","0.1","--micro-step","0.05")
        link=json.loads((out/"data/links_0.json").read_text())[0]["data"]["content"]
        self.assertEqual(link["microTicksPerGlobalTick"],2)

    def test_short_approach_detector_is_written_on_its_uncontrolled_predecessor(self):
        source=NET.replace('type="static"','type="actuated"').replace('offset="3"','offset="0"')
        source=source.replace('id="west#0_0" index="0" speed="10" length="100"','id="west#0_0" index="0" speed="10" length="10"')
        source=source.replace('<phase duration="10" state="G"/>','<phase duration="10" minDur="3" maxDur="20" state="G"/>')
        (self.base/"map.net.xml").write_text(source)
        with gzip.open(self.base/"cars.rou.gz","wt") as stream:stream.write(DEMAND.replace('departPos="12"','departPos="0"'))
        out,report=self.run_conversion("upstream")
        mapping=json.loads((out/"id_map.json").read_text())
        links={a["id"]:a["data"]["content"] for p in (out/"data").glob("links_*.json") for a in json.loads(p.read_text())}
        self.assertFalse(links[mapping["link"]["west#0"]].get("detectors"))
        detector=links[mapping["link"]["back"]]["detectors"][0]
        self.assertAlmostEqual(detector["positionMeters"],310-(3/1.9+.5)*7.5)
        evidence=json.loads((out/"detector_map.json").read_text())[str(detector["id"])]
        self.assertEqual(evidence["source_path"],["west#0_0","back_0"])
        self.assertEqual(evidence["source_placement_lane"],"back_0")
        self.assertEqual(report["statistics"]["htc_detectors_on_predecessor_lanes"],1)
        self.assertNotIn("short_approach_detector_clamped_to_link_entry",report["differences_requiring_review"])

    def test_routing_option_preserves_selected_demand(self):
        a, _ = self.run_conversion("fixed", "--sample", "0.8", "--seed", "123")
        b, _ = self.run_conversion("routing", "--sample", "0.8", "--seed", "123", "--no-precomputed-routes")
        self.assertEqual((a / "vehicle_map.jsonl").read_text(), (b / "vehicle_map.jsonl").read_text())
        for car in self.cars(b):
            self.assertIsNone(car["data"]["content"]["precomputedRoute"])

    def test_imported_physics_endpoints_and_matched_reference_step(self):
        out, report = self.run_conversion("matched", "--sumo-step", "0.1")
        car = self.cars(out)[0]["data"]["content"]
        self.assertEqual(car["microAcceleration"], 1.5)
        self.assertEqual(car["microDeceleration"], 4.5)
        self.assertEqual(car["microDepartPosition"], 12)
        self.assertEqual(car["microArrivalPosition"], 200)
        self.assertAlmostEqual(self.cars(out)[1]["data"]["content"]["microDepartPosition"], 5.1)
        self.assertNotIn("vtypes_with_unmapped_accel", report["differences_requiring_review"])
        self.assertNotIn("sumo_and_htc_micro_integration_steps_differ", report["differences_requiring_review"])
        self.assertEqual(ET.parse(out / "sumo/reference.sumocfg").find("time/step-length").get("value"), "0.1")
        self.assertEqual(report["time_parameters"]["sumo_step_seconds"], .1)

    def destination_lane_network(self, different_signal=False):
        net=NET.replace('<edge id="east" from="b" to="c">',
            '<edge id="east" from="b" to="c"><lane id="east_1" index="1" speed="20" length="200"/>')
        net=net.replace('id=":b_0_0" speed="5" length="7"',
            'id=":b_0_0" index="0" speed="5" length="7" shape="100,0 107,0"')
        net=net.replace('tl="tls" linkIndex="0"/>', 'tl="tls" linkIndex="0" via=":b_0_0"/>')
        net=net.replace('</net>', '''<edge id=":b_1" function="internal"><lane id=":b_1_0" index="0" speed="5" length="9" shape="100,0 109,1"/></edge>
          <connection from="west#0" to="east" fromLane="0" toLane="1" tl="tls" linkIndex="1" via=":b_1_0"/>
          <connection from=":b_0" to="east" fromLane="0" toLane="0"/>
          <connection from=":b_1" to="east" fromLane="0" toLane="1"/>
          <connection from="east" to="back" fromLane="1" toLane="0"/></net>''')
        net=net.replace('state="G"','state="Gr"' if different_signal else 'state="GG"').replace('state="r"','state="rG"' if different_signal else 'state="rr"')
        (self.base/'map.net.xml').write_text(net)

    def test_route_destination_lanes_preserve_legal_alternatives_and_audit_the_chosen_path(self):
        self.destination_lane_network()
        first,old=self.run_conversion('first')
        out,report=self.run_conversion('route','--destination-lanes','route')
        self.assertEqual(old['statistics']['junction_connectors'],1)
        self.assertEqual(report['statistics']['junction_connectors'],2)
        self.assertNotIn('multiple_destination_lanes_use_first_legal_target_lane',report['differences_requiring_review'])
        nodes=[a['data']['content'] for f in (out/'data').glob('nodes_*.json') for a in json.loads(f.read_text())]
        movements=[m for n in nodes for m in n.get('junctionMovements',[])]
        self.assertEqual({m['outgoingLane'] for m in movements},{0,1})
        self.assertTrue(all(n['routeAwareJunctionLanes'] for n in nodes))
        self.assertTrue(all(m['continuationLanes'] for m in movements))
        self.assertEqual([c['data']['content']['precomputedRoute'] for c in self.cars(first)],
                         [c['data']['content']['precomputedRoute'] for c in self.cars(out)])
        # Audit a legal connector other than the first, including a repeated movement.
        chosen=next(m for m in movements if m['outgoingLane']==1)
        links={a['id']:a['data']['content'] for f in (out/'data').glob('links_*.json') for a in json.loads(f.read_text())}
        events=[]
        for a in self.cars(out):
            car=a['data']['content']; roads=[r['linkId'] for r in car['precomputedRoute']]; physical=[roads[0]]
            for incoming,outgoing in zip(roads,roads[1:]):
                if (incoming,outgoing)==(chosen['incomingLinkId'],chosen['outgoingLinkId']):physical.append(chosen['connectorLinkId'])
                physical.append(outgoing)
            for link in physical:
                for label in ('enter_micro_link','leave_micro_link'):
                    events.append({'event_type':label,'data':{'car_id':str(a['id']),'link_id':link,'lane':0,
                        'initial_position':car['microDepartPosition'] if link==physical[0] else 0}})
            distance=sum(links[l]['length'] for l in physical)-car['microDepartPosition']
            events.append({'event_type':'sumo_tripinfo','data':{'vehicle_id':str(a['id']),'depart':0,'arrival':10,'duration':10,'routeLength':distance}})
        candidate=self.base/'events.jsonl';candidate.write_text('\n'.join(json.dumps(e) for e in events))
        from audit_import import audit
        self.assertTrue(audit(out,candidate)['passed'])
        events[1]['data']['lane']=1  # That approach lane has no legal connector.
        candidate.write_text('\n'.join(json.dumps(e) for e in events))
        self.assertFalse(audit(out,candidate)['passed'])

    def test_identity_reference_keeps_driver_ids_when_connectors_are_added(self):
        self.destination_lane_network()
        before,_=self.run_conversion('before')
        after,report=self.run_conversion('after','--destination-lanes','route',
            '--id-map-reference',str(before/'id_map.json'))
        old=json.loads((before/'id_map.json').read_text());new=json.loads((after/'id_map.json').read_text())
        for category,entries in old.items():
            for name,ident in entries.items():self.assertEqual(new[category][name],ident)
        all_ids=[i for entries in new.values() for i in entries.values()]
        self.assertEqual(len(all_ids),len(set(all_ids)))
        self.assertEqual(report['identity_reference']['path'],str((before/'id_map.json').resolve()))
        for value in [{'car':{'a':True}}, {'car':{'a':1},'junction':{'b':1}}, {'car':{'a':-1}}]:
            invalid=self.base/'invalid-identities.json';invalid.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError,'globally unique positive Long'):
                converter.Ids(invalid)

    def test_route_destination_lanes_require_micro_junction_geometry(self):
        for flags in [('--no-junction-geometry',), ('--simulation-mode','MESO')]:
            with self.assertRaisesRegex(ValueError,'require MICRO junction geometry'):
                self.run_conversion('invalid-'+str(len(flags)),'--destination-lanes','route',*flags)

    def test_route_destination_lanes_restrict_different_signal_aspects(self):
        self.destination_lane_network(different_signal=True)
        out,report=self.run_conversion('route','--destination-lanes','route')
        self.assertEqual(report['statistics']['junction_connectors'],1)
        self.assertEqual(report['differences_requiring_review']['destination_lane_signal_variants_restrict_choice'],1)

    def test_junction_chain_adds_physical_connectors_without_changing_source_routes(self):
        net = NET.replace('id=":b_0_0" speed="5" length="7"',
                          'id=":b_0_0" index="0" speed="5" length="7" shape="100,0 107,0"')
        net = net.replace('tl="tls" linkIndex="0"', 'tl="tls" linkIndex="0" via=":b_0_0"')
        net = net.replace('</net>', '''<edge id=":b_1" function="internal">
          <lane id=":b_1_0" index="0" speed="5" length="3" shape="107,0 110,0"/></edge>
          <connection from=":b_0" to="east" fromLane="0" toLane="0" via=":b_1_0"/>
          <connection from=":b_1" to="east" fromLane="0" toLane="0"/></net>''')
        (self.base / "map.net.xml").write_text(net)
        out, report = self.run_conversion("geometry")
        ids = json.loads((out / "id_map.json").read_text())
        self.assertEqual(report["statistics"]["junction_connectors"], 1)
        connectors = [a for p in (out / "data").glob("links_*.json") for a in json.loads(p.read_text())
                      if "junctionGeometry" in a["data"]["content"]]
        geometry = connectors[0]["data"]["content"]["junctionGeometry"]
        self.assertEqual(geometry["lengthMeters"], 10)
        self.assertEqual(geometry["speedLimitMps"], 5)
        self.assertEqual(geometry["incomingLinkId"], ids["link"]["west#0"])
        self.assertEqual(geometry["outgoingLinkId"], ids["link"]["east"])
        self.assertEqual(len(self.cars(out)[1]["data"]["content"]["precomputedRoute"]), 5)
        mapping = json.loads((out / "junction_map.json").read_text())
        self.assertEqual(next(iter(mapping.values()))["source_lanes"], [":b_0_0", ":b_1_0"])
        self.assertNotIn("sumo_internal_junction_geometry_not_imported", report["differences_requiring_review"])
        from audit_import import audit
        links = {a["id"]: a["data"]["content"] for p in (out / "data").glob("links_*.json")
                 for a in json.loads(p.read_text())}
        connector_id = connectors[0]["id"]
        incoming, outgoing = geometry["incomingLinkId"], geometry["outgoingLinkId"]
        events = []
        for actor in self.cars(out):
            car = actor["data"]["content"]
            physical = []
            roads = [r["linkId"] for r in car["precomputedRoute"]]
            for index, link in enumerate(roads):
                if index and (roads[index-1], link) == (incoming, outgoing):
                    physical.append(connector_id)
                physical.append(link)
            for index, link in enumerate(physical):
                for label in ("enter_micro_link", "leave_micro_link"):
                    events.append({"event_type": label, "data": {"car_id": str(actor["id"]),
                        "link_id": link, "initial_position": car["microDepartPosition"] if index == 0 else 0}})
            distance = sum(links[link]["length"] for link in physical) - car["microDepartPosition"]
            events.append({"event_type": "sumo_tripinfo", "data": {"vehicle_id": str(actor["id"]),
                "depart": 0, "arrival": 10, "duration": 10, "routeLength": distance}})
        candidate = self.base / "events.jsonl"
        candidate.write_text("\n".join(json.dumps(e) for e in events))
        self.assertTrue(audit(out, candidate)["passed"])
        missing = next(i for i, e in enumerate(events) if e["event_type"] == "enter_micro_link"
                       and e["data"]["link_id"] == connector_id)
        events.pop(missing)
        candidate.write_text("\n".join(json.dumps(e) for e in events))
        result = audit(out, candidate)
        self.assertFalse(result["passed"])
        self.assertEqual(result["entry_sequence_mismatches"], 1)
        self.assertEqual(result["distance_mae_m"], 0)

    def test_random_positions_and_invalid_acceleration_fail_explicitly(self):
        with gzip.open(self.base / "cars.rou.gz", "wt") as f:
            f.write(DEMAND.replace('departPos="12"', 'departPos="random"'))
        with self.assertRaisesRegex(ValueError, "Unsupported departure position"):
            self.run_conversion("random")
        with gzip.open(self.base / "cars.rou.gz", "wt") as f:
            f.write(DEMAND.replace('accel="1.5"', 'accel="-1"'))
        with self.assertRaisesRegex(ValueError, "Invalid microAcceleration"):
            self.run_conversion("invalid")

    def test_collapsed_internal_shape_keeps_nominal_physical_length(self):
        net = NET.replace('id=":b_0_0" speed="5" length="7"',
                          'id=":b_0_0" index="0" speed="5" length="0.1" shape="100,0 100,0"')
        net = net.replace('tl="tls" linkIndex="0"', 'tl="tls" linkIndex="0" via=":b_0_0"')
        net = net.replace('</net>', '<connection from=":b_0" to="east" fromLane="0" toLane="0"/></net>')
        (self.base / "map.net.xml").write_text(net)
        out, report = self.run_conversion("collapsed")
        mapping = json.loads((out / "junction_map.json").read_text())
        connector_id = int(next(iter(mapping)))
        connector = next(a["data"]["content"] for p in (out / "data").glob("links_*.json")
                         for a in json.loads(p.read_text()) if a["id"] == connector_id)
        self.assertEqual(connector["length"], .1)
        self.assertNotIn("junctionGeometry", connector)
        self.assertFalse(next(iter(mapping.values()))["metric_coordinates_available"])
        self.assertEqual(report["differences_requiring_review"]["internal_connector_metric_coordinates_unavailable"], 1)

    def test_cap_filter_and_nonempty_output_refusal(self):
        out, _ = self.run_conversion("bounded", "--begin", "1", "--max-vehicles", "1")
        self.assertEqual(self.cars(out)[0]["data"]["content"]["startTick"], 2)
        with self.assertRaisesRegex(ValueError, "Output must be empty"):
            self.run_conversion("bounded")

    def test_fractional_departures_are_not_silently_rounded(self):
        with gzip.open(self.base / "cars.rou.gz", "wt") as f:
            f.write(DEMAND.replace('depart="0"', 'depart="0.25"'))
        with self.assertRaisesRegex(ValueError, "Fractional departure"):
            self.run_conversion()

    def test_invalid_turn_rejected(self):
        with gzip.open(self.base / "cars.rou.gz", "wt") as f:
            f.write(DEMAND.replace('edges="west#0 east"', 'edges="east west#0"'))
        with self.assertRaisesRegex(ValueError, "illegal route"):
            self.run_conversion()

    def test_signal_off_changes_both_inputs_explicitly(self):
        out, report = self.run_conversion("off", "--signals", "off")
        self.assertFalse(list((out / "data").glob("traffic_signals*")))
        cfg = ET.parse(out / "sumo/reference.sumocfg").getroot()
        self.assertEqual(cfg.find("processing/tls.all-off").get("value"), "true")
        self.assertEqual(report["signals"], "off")

    def test_gap_actuated_program_and_detectors_are_native_input_options(self):
        source = NET.replace('type="static"', 'type="actuated"').replace('offset="3"', 'offset="0"')
        source = source.replace('<phase duration="10" state="G"/>','<phase duration="10" minDur="3" maxDur="20" state="G"/>')
        (self.base / "map.net.xml").write_text(source)
        out, report = self.run_conversion("actuated", "--lane-changing", "mobil")
        signal = json.loads((out / "data/traffic_signals_0.json").read_text())[0]["data"]["content"]
        self.assertEqual(signal["program"]["control"],"GapActuated")
        self.assertEqual(signal["program"]["stages"][0]["minDurationSeconds"],3)
        detector = signal["program"]["stages"][0]["detectors"][0]
        links = [a["data"]["content"] for p in (out / "data").glob("links_*.json") for a in json.loads(p.read_text())]
        approach = next(l for l in links if l.get("detectors"))
        self.assertEqual(approach["laneChanging"]["model"],"Mobil")
        self.assertEqual(approach["detectors"][0]["id"],detector)
        self.assertAlmostEqual(approach["detectors"][0]["positionMeters"],100-(3/1.9+.5)*7.5)
        self.assertNotIn("unsupported_signal_program",report["differences_requiring_review"])

    def test_lane_dependent_signal_is_preserved_per_native_lane(self):
        altered = NET.replace('<phase duration="10" state="G"/><phase duration="10" state="r"/>',
                              '<phase duration="10" state="Gr"/><phase duration="10" state="rG"/>')
        altered = altered.replace('id="west#0_0" index="0" speed="10" length="100"/>',
            'id="west#0_0" index="0" speed="10" length="100"/><lane id="west#0_1" index="1" speed="10" length="100"/>')
        altered = altered.replace('</net>', '<connection from="west#0" to="east" fromLane="1" toLane="0" tl="tls" linkIndex="1"/></net>')
        (self.base / "map.net.xml").write_text(altered)
        out, report = self.run_conversion()
        signal = json.loads((out / "data/traffic_signals_0.json").read_text())[0]["data"]["content"]["program"]
        self.assertEqual([m["laneIds"] for m in signal["movements"]],[[0],[1]])
        self.assertNotEqual(signal["stages"][0]["green"],signal["stages"][1]["green"])
        self.assertNotIn("movement_dependent_signals",report["differences_requiring_review"])

    def test_source_detector_parameters_and_permissive_geometry_minimum(self):
        source=NET.replace('type="static"','type="actuated"').replace('offset="3"','offset="0"')
        source=source.replace('<phase duration="10" state="G"/><phase duration="10" state="r"/>',
            '<phase duration="10" minDur="8" maxDur="20" state="G"/>'
            '<phase duration="5" minDur="2" maxDur="10" state="g"/>'
            '<phase duration="10" state="r"/>'
            '<param key="passing-time" value="2.5"/>'
            '<param key="detector-gap" value="1.5"/>'
            '<param key="max-gap" value="4"/>')
        (self.base/'map.net.xml').write_text(source)
        out,_=self.run_conversion('parameters','--tick-duration','0.1')
        signal=json.loads((out/'data/traffic_signals_0.json').read_text())[0]['data']['content']['program']
        self.assertEqual(signal['maxGapSeconds'],4)
        self.assertEqual(signal['extensionSeconds'],1.5)
        self.assertEqual(len(signal['stages'][0]['detectors']),1)
        self.assertEqual(signal['stages'][1]['detectors'],[])
        detector=next(iter(json.loads((out/'detector_map.json').read_text()).values()))
        self.assertAlmostEqual(detector['setback_meters'],(2/2.5+.5)*7.5)
        self.assertAlmostEqual(detector['source_position'],100-(2/2.5+.5)*7.5)
        (self.base/'map.net.xml').write_text(source.replace('value="2.5"','value="0"'))
        with self.assertRaisesRegex(ValueError,'invalid actuated timing'):
            self.run_conversion('invalid-parameters')

    def test_control_audit_scales_fractional_runtime_ticks(self):
        from audit_traffic_controls import audit
        out,_=self.run_conversion('fine-audit','--tick-duration','0.1')
        ident=json.loads((out/'id_map.json').read_text())['signal']['tls']
        events=[dict(event_type='signal_program_stage',simulation_id='fine',
            data=dict(signal_id=str(ident),stage=stage,tick=tick))
            for tick,stage in [(0,1),(30,0),(130,1)]]
        candidate=self.write_events(events)
        self.assertTrue(audit(out,candidate)['passed'])

    def write_events(self,events):
        path=self.base/'events.jsonl'
        path.write_text('\n'.join(map(json.dumps,events))+'\n')
        return path

    def test_custom_signal_conditions_fail_instead_of_changing_the_program(self):
        (self.base / "map.net.xml").write_text(NET.replace('state="G"','state="G" next="1 0"'))
        with self.assertRaisesRegex(ValueError,"custom conditions"):
            self.run_conversion()

    def test_control_audit_checks_stage_bounds_and_lane_ranges(self):
        from audit_traffic_controls import audit
        out, _ = self.run_conversion()
        mapping = json.loads((out / "id_map.json").read_text())
        controller = mapping["signal"]["tls"]
        events = [dict(event_type="signal_program_stage",simulation_id="run",data=dict(signal_id=str(controller),stage=stage,tick=tick))
                  for tick,stage in [(0,1),(3,0),(13,1)]]
        candidate = self.base / "events.jsonl"
        candidate.write_text("\n".join(map(json.dumps,events))+"\n")
        result = audit(out,candidate)
        self.assertTrue(result["passed"])
        self.assertEqual(result["checked_stage_intervals"],2)
        events.append(dict(event_type="signal_program_stage",simulation_id="run",data=dict(signal_id=str(controller),stage=0,tick=15)))
        candidate.write_text("\n".join(map(json.dumps,events))+"\n")
        self.assertFalse(audit(out,candidate)["passed"])

    def test_projected_control_audit_still_rejects_a_second_run_with_only_placement_events(self):
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
        except ImportError:
            self.skipTest('Optional pyarrow not installed')
        from audit_traffic_controls import audit
        out,_=self.run_conversion('mixed-controls')
        ident=json.loads((out/'id_map.json').read_text())['signal']['tls']
        rows=[dict(event_type='signal_program_stage',simulation_id='one',
            data=json.dumps(dict(signal_id=str(ident),stage=1,tick=0))),
            dict(event_type='actor_placement',simulation_id='two',data='{}')]
        path=self.base/'events.parquet';pq.write_table(pa.Table.from_pylist(rows),path)
        with self.assertRaisesRegex(ValueError,'exactly one simulation ID'):
            audit(out,path)

    def test_sorted_files_are_merged(self):
        (self.base / "other.rou.xml").write_text('<routes><vehicle id="middle" depart="1"><route edges="west#0 east"/></vehicle></routes>')
        out, _ = self.run_conversion("merged", "--route-files", str(self.base / "cars.rou.gz"), str(self.base / "other.rou.xml"))
        self.assertEqual([c["data"]["content"]["startTick"] for c in self.cars(out)], [0, 1, 2, 8])

    def test_reference_summary_distinguishes_unfinished_and_not_inserted(self):
        out, _ = self.run_conversion()
        (out / "sumo/tripinfo.xml").write_text('''<tripinfos>
          <tripinfo id="v0" arrival="10" duration="10" routeLength="100" departDelay="2"/>
          <tripinfo id="v1" arrival="-1" duration="18" routeLength="100" departDelay="0"/>
          </tripinfos>''')
        (out / "sumo/summary.xml").write_text('<summary><step time="19" inserted="2" arrived="1" teleports="0" collisions="0"/></summary>')
        stats = reference.summarize(out)
        self.assertEqual(stats["completed_tripinfo_records"], 1)
        self.assertEqual(stats["unfinished_tripinfo_records"], 1)
        self.assertEqual(stats["not_inserted_by_horizon"], 1)
        self.assertEqual(stats["mean_duration_seconds"], 10)
        self.assertEqual(stats["vehicles_with_delayed_insertion"], 1)
        self.assertEqual(stats["mean_departure_delay_seconds"], 1)

    def test_strict_failure_retains_diagnostics(self):
        with self.assertRaisesRegex(ValueError, "Strict parity failed"):
            self.run_conversion("strict", "--strict-parity")
        self.assertTrue((self.base / "strict/parity_report.json").exists())


if __name__ == "__main__":
    unittest.main()
