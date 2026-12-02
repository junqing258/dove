import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from timeline import AlignmentError, map_cues, plan_segments


class TimelineTests(unittest.TestCase):
    def test_two_phrases_preserves_punctuation(self):
        subtitles=[{'timestamped_words':[{'text':'你好','time_begin':0,'time_end':600},{'text':'世界','time_begin':700,'time_end':1400}]}]
        cues=map_cues('你好，世界。',subtitles,1.5)
        self.assertEqual([c['text'] for c in cues],['你好，','世界。'])
        self.assertEqual(cues[1]['start'],.7)
    def test_mismatch_fails_closed(self):
        with self.assertRaises(AlignmentError): map_cues('数字一。',[{'text':'1','time_begin':0,'time_end':900}],1)
    def test_long_audio_splits_at_sentence_boundaries(self):
        parts=plan_segments(31,[{'end':12},{'end':26},{'end':31}])
        self.assertEqual([(x['start'],x['end'],x['seconds']) for x in parts],[(0,12,12),(12,26,14),(26,31,5)])
    def test_short_audio_uses_minimum_four(self):
        self.assertEqual(plan_segments(2,[])[0]['seconds'],4)
if __name__=='__main__': unittest.main()
