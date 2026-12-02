import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import minimax as mm
from dove import atomic, lock, read
from ledger import reserve, update


class PipelineTests(unittest.TestCase):
    def test_long_shot_plan_and_media_trimming(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); task=root/'task'; task.mkdir(); old=mm.BATCH; mm.BATCH=root/'batch'
            try:
                mm.setup({'base':'https://api.minimax.cn'})
                atomic(task/'manifest.json',{'state':'已确认','confirmed_revision':1})
                atomic(task/'confirmed'/'1.json',{'revision':1,'visual_style':'风格','shots':[{'id':'s1','narration':'你好，世界。','prompt':'运动'}]})
                with lock(task):
                    a=reserve(task,mm.BATCH,mm.TASK_LIMIT,'tts','s1','fp',10000,1)
                    (task/'audio').mkdir()
                    audio=task/'audio'/f'{a}.mp3'
                    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','sine=frequency=440:duration=16','-c:a','libmp3lame',str(audio)],check=True)
                    atomic(task/'audio'/f'{a}.subtitle',[{'text':'你好','time_begin':0,'time_end':8000},{'text':'世界','time_begin':8100,'time_end':15800}])
                    update(task,mm.BATCH,a,state='settled',actual=1000)
                    mm.build_plan(task); plan=read(task/'video-plan.json')
                    self.assertEqual(len(plan['shots'][0]['parts']),2)
                    (task/'clips').mkdir()
                    for part in plan['shots'][0]['parts']:
                        v=reserve(task,mm.BATCH,mm.TASK_LIMIT,'video',part['id'],'fp',part['seconds']*260000,1)
                        update(task,mm.BATCH,v,state='submitted',remote_id=v)
                        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',f"color=c=red:s=90x160:r=30:d={part['seconds']}",'-c:v','libx264','-pix_fmt','yuv420p',str(task/'clips'/f'{v}.mp4')],check=True)
                        update(task,mm.BATCH,v,state='settled',actual=part['seconds']*260000)
                    mm.make_assets(task)
                    assets=read(task/'assets.json')['shots'][0]
                    self.assertEqual(''.join(x['text'] for x in assets['cues']),'你好，世界。')
                    self.assertEqual(len(assets['clips']),2)
                    self.assertTrue(all(Path(p).exists() for p in assets['clips']))
            finally: mm.BATCH=old

if __name__=='__main__': unittest.main()
