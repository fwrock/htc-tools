"""Adapter checks on synthetic inputs, independent of any field accuracy result."""
import copy
import shutil
import sys
import tempfile
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sumo_replay import build_network,replay

@unittest.skipUnless(shutil.which('sumo') and shutil.which('netconvert'),'SUMO tools unavailable')
class SourceBoundary(unittest.TestCase):
    def test_future_head_frame_does_not_change_previous_interval(self):
        physics=dict(stepSeconds=.1,speedLimitKmh=56.32704,maxAcceleration=2.6,maxDeceleration=4.5,minGap=2,reactionTime=1)
        episode=dict(id='synthetic',ids=[0,1],followers=[dict(id=1,position=100,velocity=10,length=5)],
            leader=[dict(tick=t,position=112+t,velocity=10,length=5) for t in range(4)])
        changed=copy.deepcopy(episode);changed['leader'][1]['velocity']=0
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);build_network(root/'net',physics)
            a,receipt=replay([episode],root/'a',root/'net/network.net.xml',physics,0,42)
            b,_=replay([changed],root/'b',root/'net/network.net.xml',physics,0,42)
            self.assertEqual(a[:2],b[:2]);self.assertNotEqual(a[2]['position'],b[2]['position'])
            self.assertEqual(a[0]['position'],100);self.assertEqual(a[0]['velocity'],10)
            self.assertEqual(receipt['episodes'][0]['followers_repositioned_after_initialization'],0)
            p=receipt['actual_parameters'][1]
            self.assertEqual(p['sigma'],0);self.assertEqual(p['tau'],1);self.assertEqual(p['speedFactor'],1)

if __name__=='__main__':unittest.main()
