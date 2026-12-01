import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as E
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from prepare import select_trips,seconds,htc_inputs
from measure import matsim,htc,initial,compare

class SourceSelection(unittest.TestCase):
    def source(self,directory,route='a b c',depart='00:01:40'):
        root=E.Element('population');person=E.SubElement(root,'person',id='original')
        plan=E.SubElement(person,'plan',selected='yes');E.SubElement(plan,'activity',type='home')
        leg=E.SubElement(plan,'leg',mode='car',dep_time=depart)
        E.SubElement(leg,'route',type='links',start_link='a',end_link='c',distance='600').text=route
        E.SubElement(plan,'activity',type='work')
        path=Path(directory)/'plans.xml.gz'
        with gzip.open(path,'wb') as out:out.write(E.tostring(root))
        return path
    def test_source_identity_departure_and_repeated_roads_survive_selection(self):
        with tempfile.TemporaryDirectory() as d:
            trips,counts=select_trips(self.source(d,'a b a c'),1)
            self.assertEqual(trips[0]['roads'],['a','b','a','c'])
            self.assertEqual(trips[0]['depart'],100);self.assertEqual(trips[0]['source_person'],'original')
            self.assertEqual(counts['eligible_car_trips'],1)
    def test_invalid_route_boundary_is_rejected_instead_of_repaired(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError,'boundary encoding'):select_trips(self.source(d,'b c'),1)
    def test_insufficient_cohort_and_fractional_time_are_explicit(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError,'Only 0 eligible'):select_trips(self.source(d,depart='100.5'),1)
        with self.assertRaises(ValueError):seconds('undefined')
        with self.assertRaises(ValueError):seconds('100.5')
        self.assertEqual(seconds('25:00:00'),90000)

class EventBoundaries(unittest.TestCase):
    def events(self,directory,repeated=False):
        root=E.Element('events')
        def add(t,kind,**a):E.SubElement(root,'event',time=str(t),type=kind,**a)
        add(100,'departure',person='trip',legMode='car',link='a')
        add(100,'vehicle enters traffic',person='trip',vehicle='trip',networkMode='car',link='a',relativePosition='1.0')
        add(101,'left link',vehicle='trip',link='a');add(101,'entered link',vehicle='trip',link='b')
        add(122,'left link',vehicle='trip',link='b')
        if repeated:
            add(122,'entered link',vehicle='trip',link='a');add(132,'left link',vehicle='trip',link='a')
        add(132 if repeated else 122,'entered link',vehicle='trip',link='c')
        add(162 if repeated else 152,'vehicle leaves traffic',person='trip',vehicle='trip',link='c',relativePosition='1.0')
        add(162 if repeated else 152,'arrival',person='trip',legMode='car',link='c')
        p=Path(directory)/'events.xml.gz'
        with gzip.open(p,'wb') as out:out.write(E.tostring(root))
        return p
    def trip(self,roads=None):return dict(id='trip',source_person='original',source_plan_element=1,depart=100,roads=roads or ['a','b','c'])
    def test_origin_is_untraversed_and_final_link_closes_without_a_left_link_event(self):
        with tempfile.TemporaryDirectory() as d:
            r=matsim(self.events(d),[self.trip()],dict(a=100,b=200,c=300))['trip']
            self.assertEqual(r['distance_m'],500);self.assertEqual(r['arrival'],152)
            self.assertEqual(r['exits'],['b','c']);self.assertEqual(r['intervals'][-1]['duration'],30)
            self.assertEqual(r['errors'],[])
    def test_revisiting_the_origin_road_is_counted_after_the_initial_boundary(self):
        with tempfile.TemporaryDirectory() as d:
            r=matsim(self.events(d,True),[self.trip(['a','b','a','c'])],dict(a=100,b=200,c=300))['trip']
            self.assertEqual(r['distance_m'],600);self.assertEqual(r['entries'],['b','a','c']);self.assertEqual(r['errors'],[])
    def test_missing_trips_remain_in_coverage(self):
        trip=self.trip();other=dict(trip,id='missing');trips=[trip,other]
        a=initial(trips);b=initial(trips)
        result,rows,_=compare(trips,a,b)
        self.assertEqual(result['selected'],2);self.assertEqual(len(rows),2);self.assertEqual(result['paired_complete'],0)
        self.assertEqual(result['counts']['MATSim']['not_departed'],2)
        self.assertIsNone(result['metrics']['journey_time_s']['mae'])

class SeparateCapacityInput(unittest.TestCase):
    def test_separate_units_origin_boundary_and_legacy_input_remain_explicit(self):
        nodes={str(i):dict(id=str(i),x=str(390000+i*100),y='5820000') for i in range(4)}
        links={name:dict(id=name,**{'from':str(i),'to':str(i+1)},length='100',freespeed='10',capacity='1800',permlanes='1',modes='car') for i,name in enumerate(['a','b','c'])}
        trips=[dict(id='trip',source_person='original',source_plan_element=1,depart=100,roads=['a','b','c'])]
        protocol=dict(origin_link_position='end',capacity_factor=.01,storage_factor=.01,horizon_seconds=500,seed=21801)
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);legacy=base/'legacy';new=base/'new'
            htc_inputs(legacy,trips,nodes,links,protocol)
            mapping=htc_inputs(new,trips,nodes,links,dict(protocol,native_capacity_model='separate',effective_cell_size_m=7.5))
            def actors(path,pattern):return [a for f in (path/'data').glob(pattern) for a in json.loads(f.read_text())]
            old_car=actors(legacy,'cars_*.json')[0]['data']['content'];car=actors(new,'cars_*.json')[0]['data']['content']
            self.assertEqual(len(old_car['precomputedRoute']),2);self.assertNotIn('mesoOriginLinkId',old_car)
            self.assertEqual(len(car['precomputedRoute']),3);self.assertEqual(car['mesoOriginLinkId'],car['precomputedRoute'][0]['linkId'])
            for link in actors(new,'links_*.json'):
                self.assertEqual(link['data']['content']['mesoCapacity'],dict(flowVehiclesPerHour=18,storageVehicles=1))
            self.assertEqual(mapping[0]['htc_roads'],['b','c']);self.assertEqual(mapping[0]['htc_origin_road'],'a')

    def test_native_origin_delay_is_separate_from_physical_distance_and_censoring(self):
        trip=dict(id='trip',source_person='original',source_plan_element=1,depart=100,roads=['a','b','c'])
        mapping=[dict(id='trip',htc_id=42,htc_roads=['b','c'],htc_origin_road='a')]
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'events.jsonl'
            def row(kind,tick,**data):return dict(event_type=kind,simulation_id='one',data=dict(car_id='42',vehicle_id='42',tick=tick,mode='MESO',**data))
            rows=[row('meso_origin_admitted',105,link_id=1,link_length=0),row('meso_origin_left',106,link_id=1,link_length=0),
                row('enter_link',106,link_id=2,link_length=100),row('leave_link',116,link_id=2,link_length=100),
                row('enter_link',117,link_id=3,link_length=100),row('leave_link',127,link_id=3,link_length=100),
                row('sumo_tripinfo',127,depart=105,arrival=127,duration=22,routeLength=200,completion_reason='reached_destination')]
            path.write_text('\n'.join(json.dumps(r) for r in rows))
            result=htc(path,[trip],mapping,dict(links={'a':1,'b':2,'c':3}))['trip']
            self.assertEqual(result['traffic_entry'],105);self.assertEqual(result['distance_m'],200)
            self.assertEqual(result['entries'],['b','c']);self.assertEqual(result['errors'],[])
            path.write_text(json.dumps(row('sumo_tripinfo',110,depart=-1,arrival=-1,duration=-1,routeLength=0,completion_reason='not_departed',horizon_truncated=True)))
            result=htc(path,[trip],mapping,dict(links={'a':1,'b':2,'c':3}))['trip']
            self.assertEqual(result['status'],'not_departed');self.assertIsNone(result['traffic_entry'])

if __name__=='__main__':unittest.main()
