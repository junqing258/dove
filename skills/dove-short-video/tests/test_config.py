import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from config import load_config


class ConfigTests(unittest.TestCase):
    def test_dotenv_default_and_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, '.env').write_text('MINIMAX_API_KEY="sample key"\nMINIMAX_API_BASE=https://api.minimax.io\n')
            self.assertEqual(load_config(tmp, {}), {'key':'sample key','base':'https://api.minimax.io'})
            self.assertEqual(load_config(tmp, {'MINIMAX_API_KEY':'override','MINIMAX_API_BASE':'https://api.minimax.cn'}), {'key':'override','base':'https://api.minimax.cn'})
            Path(tmp, '.env').write_text('MINIMAX_API_KEY=sample\n')
            self.assertEqual(load_config(tmp, {})['base'], 'https://api.minimax.cn')
    def test_rejects_unknown_base_and_missing_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError): load_config(tmp, {})
            with self.assertRaises(ValueError): load_config(tmp, {'MINIMAX_API_KEY':'x','MINIMAX_API_BASE':'https://example.com'})

if __name__ == '__main__': unittest.main()
