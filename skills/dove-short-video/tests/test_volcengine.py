import base64,json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import volcengine as v
import minimax as mm
from config import load_volcengine_config
from dove import atomic,lock,read
from timeline import map_cues

def stream(*items): return [json.dumps(x,ensure_ascii=False).encode() for x in items]

class VolcengineTests(unittest.TestCase):
    def test_config_dotenv_and_override(self):
        with tempfile.TemporaryDirectory() as t:
            Path(t,'.env').write_text('VOLCENGINE_AGENT_PLAN_API_KEY="first"\n')
            self.assertEqual(load_volcengine_config(t,{})['key'],'first')
            self.assertEqual(load_volcengine_config(t,{'VOLCENGINE_AGENT_PLAN_API_KEY':'second'})['key'],'second')
            with self.assertRaises(ValueError): load_volcengine_config(t,{'VOLCENGINE_AGENT_PLAN_API_KEY':''})
    def test_stream_converts_timestamps_and_requires_terminal(self):
        chunks=stream({'code':0,'data':base64.b64encode(b'abc').decode()}, {'code':0,'sentence':{'words':[{'word':'你','startTime':0.1,'endTime':0.4},{'word':'好','startTime':0.4,'endTime':0.8}]}}, {'code':20000000,'usage':{'text_words':2}})
        audio,rows,usage=v.parse_stream(chunks)
        self.assertEqual(audio,b'abc'); self.assertEqual(usage['text_words'],2)
        self.assertEqual(map_cues('你好。',rows,1)[0]['end'],.8)
        with self.assertRaises(v.VolcengineError): v.parse_stream(chunks[:-1])
        with self.assertRaises(v.VolcengineError): v.parse_stream(stream({'code':500,'message':'x'}))
    def test_ledger_preserves_reservation_and_blocks_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); p=root/'task'; p.mkdir(); previous=mm.BATCH; mm.BATCH=root/'batch'
            try:
                cfg={'base':'https://api.minimax.cn','key':'mm'}; mm.setup(cfg)
                atomic(p/'manifest.json',{'state':'已确认','confirmed_revision':1})
                atomic(p/'confirmed'/'1.json',{'revision':1,'visual_style':'风格','settings':{'tts_provider':'volcengine'},'shots':[{'id':'s1','narration':'你好。','prompt':'画面'}]})
                data=(b'fake mp3',[{'timestamped_words':[{'word':'你好','time_begin':0,'time_end':1000}]}],{'text_words':3},'test-log-id')
                with lock(p), patch.object(mm,'load_volcengine_config',return_value={'key':'secret'}), patch.object(v,'synthesize',return_value=data) as request, patch.object(mm,'duration',return_value=1.5):
                    mm.ensure_settings(p,cfg); mm.tts(p,'s1',cfg)
                    with self.assertRaises(mm.Stop): mm.tts(p,'s1',cfg)
                    self.assertEqual(request.call_count,1)
                    self.assertEqual(mm.audio_total(p,read(p/'confirmed'/'1.json')),1.5)
                a=next(iter(read(p/'budget.json')['attempts'].values()))
                self.assertEqual(a['state'],'completed_unsettled'); self.assertNotIn('actual',a)
                self.assertEqual(a['reserved'],len('你好。'.encode())*300)
                self.assertNotIn('secret',(p/'budget.json').read_text())
            finally: mm.BATCH=previous
    def test_timeout_marked_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); p=root/'task'; p.mkdir(); old=mm.BATCH; mm.BATCH=root/'batch'
            try:
                cfg={'base':'https://api.minimax.cn','key':'mm'}; mm.setup(cfg)
                atomic(p/'manifest.json',{'state':'已确认','confirmed_revision':1})
                atomic(p/'confirmed'/'1.json',{'settings':{'tts_provider':'volcengine'},'shots':[{'id':'s1','narration':'你好。'}]})
                with lock(p), patch.object(mm,'load_volcengine_config',return_value={'key':'secret'}), patch.object(v,'synthesize',side_effect=v.VolcengineError('timeout')):
                    with self.assertRaises(v.VolcengineError): mm.tts(p,'s1',cfg)
                    with self.assertRaises(mm.Stop): mm.tts(p,'s1',cfg)
                a=next(iter(read(p/'budget.json')['attempts'].values()))
                self.assertEqual(a['state'],'unknown')
            finally: mm.BATCH=old

if __name__=='__main__': unittest.main()
