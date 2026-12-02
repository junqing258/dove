import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from dove import subtitle_display_text


class SubtitleDisplayTests(unittest.TestCase):
    def test_trailing_punctuation_only(self):
        self.assertEqual(subtitle_display_text('为什么，天空会变红？！'), '为什么，天空会变红')
        self.assertEqual(subtitle_display_text('你好，世界。  '), '你好，世界')
        self.assertEqual(subtitle_display_text('没有标点'), '没有标点')
        self.assertEqual(subtitle_display_text('第一行，\n第二行。'), '第一行，\n第二行')

if __name__ == '__main__': unittest.main()
