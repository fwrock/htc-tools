import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from detector_placement import DetectorPlacement, connector_placements


def network(lengths):
    return {name:dict(length=length,lanes=[dict(id=name+'_0',index='0',length=str(length))]) for name,length in lengths.items()}


def connection(source,target,**attributes):
    return dict({'from':source,'to':target,'fromLane':'0','toLane':'0'},**attributes)


class DetectorPlacementTests(unittest.TestCase):
    def test_internal_lane_distance_and_entry_control_are_preserved(self):
        edges=network(dict(approach=6.8,parent=100))
        lanes={lane['id']:dict(lane,edge=edge,kind='normal') for edge,data in edges.items() for lane in data['lanes']}
        lanes[':junction_0_0']=dict(id=':junction_0_0',edge=':junction_0',index='0',kind='internal',length='8.81')
        connections=[connection('parent','approach',via=':junction_0_0'),connection(':junction_0','approach')]
        indices={edge:{'0':0} for edge in edges}
        setback=(3/1.9+.5)*7.5
        result=DetectorPlacement(connections,edges,indices,lanes,connections).locate('approach','0',setback)
        self.assertEqual(result['kind'],'internal')
        self.assertAlmostEqual(result['source_position'],6.8+8.81-setback)
        connections[0]['tl']='upstream'
        stopped=DetectorPlacement(connections,edges,indices,lanes,connections).locate('approach','0',setback)
        self.assertEqual(stopped['source_placement_lane'],'approach_0')
        self.assertEqual(stopped['position'],0)
        self.assertEqual(stopped['stop_reason'],'controlled_predecessor')

    def test_shared_internal_lanes_project_to_all_native_connector_aliases(self):
        lanes={'first':{'length':'4.5'},'shared':{'length':'3'}}
        result=connector_placements({'10':{'source_lanes':['first','shared']},'11':{'source_lanes':['shared']}},lanes)
        self.assertEqual(result['shared'],[dict(linkId=10,laneId=0,offsetMeters=4.5),dict(linkId=11,laneId=0,offsetMeters=0)])

    def locate(self,edges,connections,setback):
        indices={edge:{lane['index']:i for i,lane in enumerate(data['lanes'])} for edge,data in edges.items()}
        return DetectorPlacement(connections,edges,indices).locate('approach','0',setback)

    def test_unique_predecessor_preserves_the_distance_from_the_stop_line(self):
        result=self.locate(network(dict(approach=10,parent=20)),[connection('parent','approach')],25)
        self.assertEqual((result['edge'],result['position']),('parent',5))
        self.assertEqual(result['source_path'],['approach_0','parent_0'])
        self.assertFalse(result['clamped'])

    def test_multi_link_chain_and_controlled_boundary(self):
        edges=network(dict(approach=4,middle=6,parent=100))
        result=self.locate(edges,[connection('middle','approach'),connection('parent','middle')],25)
        self.assertEqual((result['edge'],result['position']),('parent',85))
        stopped=self.locate(edges,[connection('middle','approach'),connection('parent','middle',tl='other')],25)
        self.assertEqual((stopped['edge'],stopped['position']),('middle',0))
        self.assertEqual(stopped['stop_reason'],'controlled_predecessor')

    def test_an_excluded_predecessor_still_makes_a_merge_nonunique(self):
        edges=network(dict(approach=5,parent=100))
        result=self.locate(edges,[connection('parent','approach'),connection('excluded','approach')],20)
        self.assertEqual((result['edge'],result['position']),('approach',0))
        self.assertTrue(result['clamped'])
        unavailable=self.locate(edges,[connection('excluded','approach')],20)
        self.assertFalse(unavailable['imported'])
        self.assertEqual(unavailable['reason'],'excluded_predecessor_lane')

    def test_a_cycle_consumes_physical_distance_instead_of_stopping_at_a_repeated_lane(self):
        edges=network(dict(approach=5,parent=5))
        result=self.locate(edges,[connection('parent','approach'),connection('approach','parent')],22)
        self.assertEqual((result['edge'],result['position']),('approach',3))
        self.assertEqual(len(result['source_path']),5)
