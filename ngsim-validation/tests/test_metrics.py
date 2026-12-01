import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from metrics import measured_speed,crossing,validate_samples,summaries

class Measurements(unittest.TestCase):
    def test_shared_causal_operator(self):
        prefix=[i*.5 for i in range(11)]
        result=measured_speed(prefix,[5,5.5,6,100])
        self.assertAlmostEqual(result[0],5);self.assertAlmostEqual(result[2],5)
        self.assertGreater(result[3],5)
    def test_crossing_interpolation_and_missing(self):
        self.assertAlmostEqual(crossing([0,1,3],2),.15)
        self.assertIsNone(crossing([0,1,1],2))
    def test_missing_and_duplicate_never_dropped(self):
        episode=dict(id='a',followers=[dict(id=1)],leader=[{},{}])
        row=dict(episode='a',vehicle=1,tick=0,position=0,velocity=0,acceleration=0)
        with self.assertRaises(ValueError):validate_samples([episode],[row])
        with self.assertRaises(ValueError):validate_samples([episode],[row,row])
    def test_equal_episode_weight_and_missing_headway(self):
        base=dict(cohort='v2',kind='queue',model='HTC',variant='stochastic',primary=True,minimum_gap_m=2,crossing_coverage=1)
        def row(e,v,h):return dict(base,episode=e,position_rmse_m=v,speed_rmse_mps=v,gap_rmse_m=v,position_bias_m=v,headway_mae_s=h)
        result=summaries([row('a',1,1),row('a',3,3),row('b',10,None)])[0]
        self.assertEqual(result['position_rmse_m'],6);self.assertIsNone(result['headway_mae_s'])

if __name__=='__main__':unittest.main()
