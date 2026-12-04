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
    def test_closing_quotes_and_consecutive_punctuation_stay_attached(self):
        subtitles=[{'timestamped_words':[{'text':'你好','time_begin':0,'time_end':500}]}]
        cues=map_cues('你好。”',subtitles,1.0)
        self.assertEqual([c['text'] for c in cues],['你好。”'])
        subtitles2=[{'timestamped_words':[
            {'text':'你好','time_begin':0,'time_end':500},
            {'text':'他说','time_begin':600,'time_end':1200},
        ]}]
        cues2=map_cues('“你好。”他说。',subtitles2,1.5)
        self.assertEqual([c['text'] for c in cues2],['“你好。”','他说。'])
        subtitles3=[{'timestamped_words':[
            {'text':'为什么','time_begin':0,'time_end':600},
            {'text':'因为光照','time_begin':700,'time_end':1400},
        ]}]
        cues3=map_cues('为什么？！因为光照。',subtitles3,1.5)
        self.assertEqual([c['text'] for c in cues3],['为什么？！','因为光照。'])
    def test_default_max_chars_protects_single_line_width(self):
        words=[{'text':'一二三四五六七八','time_begin':0,'time_end':500},{'text':'九十一二三四五六七八','time_begin':500,'time_end':1000}]
        cues=map_cues('一二三四五六七八九十一二三四五六七八',words,1.2)
        self.assertTrue(all(len(c['text'])<=15 for c in cues))
if __name__=='__main__': unittest.main()
