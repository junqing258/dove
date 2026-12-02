import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from dove import lock, read
from ledger import BudgetError, initialize, reserve, update

class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        self.batch=self.root/'batch'; self.task=self.root/'task'
        initialize(self.batch,'https://api.minimax.cn','CNY',100,{'video_second':1})
    def tearDown(self): self.tmp.cleanup()
    def test_reserve_unknown_blocks_duplicate_and_keeps_budget(self):
        with lock(self.task):
            a=reserve(self.task,self.batch,50,'video','s01','hash',40,1)
            update(self.task,self.batch,a,state='unknown')
            with self.assertRaises(BudgetError): reserve(self.task,self.batch,50,'video','s01','hash',1,1)
            self.assertEqual(read(self.batch/'ledger.json')['attempts'][a]['reserved'],40)
    def test_budget_and_mismatch_fail_closed(self):
        with lock(self.task):
            with self.assertRaises(BudgetError): reserve(self.task,self.batch,50,'tts','s01','hash',51,1)
            a=reserve(self.task,self.batch,50,'video','s01','hash',30,1)
            update(self.task,self.batch,a,state='submitted',remote_id='123')
            update(self.task,self.batch,a,state='settled',actual=20)
            b=reserve(self.task,self.batch,50,'video','s02','hash',30,1)
            (self.task/'budget.json').unlink()
            with self.assertRaises(BudgetError): reserve(self.task,self.batch,50,'tts','s03','hash',1,1)
            self.assertIn(b, read(self.batch/'ledger.json')['attempts'])

if __name__ == '__main__': unittest.main()
