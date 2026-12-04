import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from dove import lock, read
from ledger import BudgetError, initialize, reconcile, reserve, update


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        self.batch=self.root/'batch'; self.task=self.root/'task'
        initialize(self.batch,'https://api.minimax.cn','CNY',100,{'video_second':1})
    def tearDown(self): self.tmp.cleanup()
    def test_reconcile_crash_keeps_reservation_and_id(self):
        from dove import atomic
        with lock(self.task):
            aid=reserve(self.task,self.batch,50,'video','s1','hash',30,1)
            batch=read(self.batch/'ledger.json')
            batch['attempts'][aid]['state']='submitted'
            batch['attempts'][aid]['remote_id']='remote123'
            atomic(self.batch/'ledger.json',batch)
            self.assertEqual(reconcile(self.task,self.batch,50),[aid])
            a=read(self.task/'budget.json')['attempts'][aid]
            self.assertEqual((a['state'],a['remote_id'],a['reserved']),('unknown','remote123',30))
            self.assertEqual(a,read(self.batch/'ledger.json')['attempts'][aid])
            with self.assertRaises(BudgetError): reserve(self.task,self.batch,50,'tts','s2','hash',1,1)

    def test_revoice_exception_applies_only_once_per_shot_and_revision(self):
        from dove import atomic
        with lock(self.task):
            for n in range(3):
                aid=reserve(self.task,self.batch,100,'tts',f's{n}','fp',1,1)
                update(self.task,self.batch,aid,state='settled',actual=1)
            x=reserve(self.task,self.batch,100,'tts','s0','fp2',1,2); update(self.task,self.batch,x,state='settled',actual=1)
            x=reserve(self.task,self.batch,100,'tts','s1','fp2',1,2); update(self.task,self.batch,x,state='settled',actual=1)
            with self.assertRaises(BudgetError): reserve(self.task,self.batch,100,'tts','s2','fp2',1,2)
            atomic(self.task/'revoice-authorization.json',{'revision':2,'shot_ids':['s2']})
            x=reserve(self.task,self.batch,100,'tts','s2','fp2',1,2); update(self.task,self.batch,x,state='completed_unsettled')
            with self.assertRaises(BudgetError): reserve(self.task,self.batch,100,'tts','s2','fp3',1,2)

    def test_reserve_unknown_blocks_duplicate_and_keeps_budget(self):
        with lock(self.task):
            a=reserve(self.task,self.batch,50,'video','s01','hash',40,1)
            update(self.task,self.batch,a,state='unknown')
            with self.assertRaises(BudgetError): reserve(self.task,self.batch,50,'video','s01','hash',1,1)
            self.assertEqual(read(self.batch/'ledger.json')['attempts'][a]['reserved'],40)
    def test_video_redo_authorization_is_revision_and_part_scoped(self):
        from dove import atomic
        with lock(self.task):
            for name in ('a','b','c'):
                aid=reserve(self.task,self.batch,100,'video',name,'fp',1,1)
                update(self.task,self.batch,aid,state='settled',actual=1)
            for name in ('a','b'):
                aid=reserve(self.task,self.batch,100,'video',name,'fp2',1,2)
                update(self.task,self.batch,aid,state='settled',actual=1)
            atomic(self.task/'video-redo-authorization.json',{'revision':3,'part_ids':['c']})
            with self.assertRaises(BudgetError): reserve(self.task,self.batch,100,'video','a','fp3',1,3)
            aid=reserve(self.task,self.batch,100,'video','c','fp3',1,3)
            update(self.task,self.batch,aid,state='settled',actual=1)
            with self.assertRaises(BudgetError): reserve(self.task,self.batch,100,'video','c','fp4',1,3)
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
    def test_authorized_revoice_does_not_exhaust_regular_video_redos(self):
        from dove import atomic
        with lock(self.task):
            for s in ('s1','s2','s3'):
                aid=reserve(self.task,self.batch,100,'tts',s,'fp1',1,1)
                update(self.task,self.batch,aid,state='settled',actual=1)
            atomic(self.task/'revoice-authorization.json',{'revision':2,'shot_ids':['s1','s2','s3']})
            for s in ('s1','s2','s3'):
                aid=reserve(self.task,self.batch,100,'tts',s,'fp2',1,2)
                update(self.task,self.batch,aid,state='completed_unsettled')
            v1=reserve(self.task,self.batch,100,'video','s1-1','vp1',1,2)
            update(self.task,self.batch,v1,state='settled',actual=1)
            v2=reserve(self.task,self.batch,100,'video','s1-1','vp2',1,3)
            update(self.task,self.batch,v2,state='settled',actual=1)
            v3=reserve(self.task,self.batch,100,'video','s1-1','vp3',1,4)
            update(self.task,self.batch,v3,state='settled',actual=1)
            with self.assertRaises(BudgetError):
                reserve(self.task,self.batch,100,'video','s1-1','vp4',1,5)

if __name__ == '__main__': unittest.main()
