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

    def test_native_audio_pipeline_and_override_boundary(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); task=root/'task'; task.mkdir(); old=mm.BATCH; mm.BATCH=root/'batch'
            try:
                mm.setup({'base':'https://api.minimax.cn'})
                atomic(task/'manifest.json',{'state':'已确认','confirmed_revision':1})
                atomic(task/'confirmed'/'1.json',{
                    'revision':1,'visual_style':'风格',
                    'settings':{'generate_audio':True,'target_seconds':5,'sound_design':{'shots':[{'id':'s1','window':'0–5 秒'}]}},
                    'shots':[{'id':'s1','narration':'你好。','prompt':'画面'}],
                })
                with patch.object(mm,'ROOT',root), lock(task):
                    a=reserve(task,mm.BATCH,mm.TASK_LIMIT,'tts','s1','fp',10000,1)
                    (task/'audio').mkdir()
                    audio=task/'audio'/f'{a}.mp3'
                    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','sine=frequency=440:duration=2','-c:a','libmp3lame',str(audio)],check=True)
                    atomic(task/'audio'/f'{a}.subtitle',[{'text':'你好','time_begin':0,'time_end':1800}])
                    update(task,mm.BATCH,a,state='settled',actual=1000)
                    mm.build_plan(task)
                    (task/'clips').mkdir()
                    v=reserve(task,mm.BATCH,mm.TASK_LIMIT,'video','s1-1','fp',5*260000,1)
                    update(task,mm.BATCH,v,state='submitted',remote_id=v)
                    clip=task/'clips'/f'{v}.mp4'
                    subprocess.run([
                        'ffmpeg','-v','error','-y',
                        '-f','lavfi','-i','color=c=blue:s=90x160:r=30:d=5',
                        '-f','lavfi','-i','sine=frequency=220:duration=5',
                        '-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',str(clip),
                    ],check=True)
                    update(task,mm.BATCH,v,state='settled',actual=5*260000)
                    mm.make_assets(task)
                    assets=read(task/'assets.json')['shots'][0]
                    self.assertTrue(assets['audio'].endswith('s1-mix.wav'))
                    self.assertTrue(Path(assets['audio']).exists())
                    # clip-overrides 指向工作区外必须被拒绝
                    atomic(task/'clip-overrides.json',{v:{'path':'/etc/passwd','source_sha256':'0'*64,'output_sha256':'0'*64}})
                    with self.assertRaisesRegex(mm.Stop,'工作区内'):
                        mm.make_assets(task)
            finally: mm.BATCH=old

    def test_dove_cli_draft_validation_prepare_and_render(self):
        import dove
        script=str(Path(__file__).resolve().parents[1]/'scripts'/'dove.py')
        # 前置校验拒绝非法 sound_design 与互斥图片
        with self.assertRaisesRegex(ValueError,'duplicate shot ID'):
            dove.validate_draft({
                'revision':1,'input_mode':'topic','original_input':'x','title':'t','visual_style':'v',
                'settings':{'generate_audio':True,'target_seconds':12,'sound_design':{'shots':[
                    {'id':'s1','window':'0–6 秒'},{'id':'s1','window':'6–12 秒'}
                ]}},
                'shots':[{'id':'s1','narration':'a','prompt':'p'}],
            })
        with self.assertRaisesRegex(ValueError,'cannot be combined'):
            img={'path':'a.png','sha256':'a'*64}
            dove.validate_draft({
                'revision':1,'input_mode':'topic','original_input':'x','title':'t','visual_style':'v',
                'shots':[{'id':'s1','narration':'a','prompt':'p','first_frame':img,'storyboard':img}],
            })
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            draft={
                'revision':1,'input_mode':'original','original_input':'你好世界。','title':'测试','visual_style':'电影感',
                'shots':[{'id':'s01','narration':'你好世界。','prompt':'镜头推进'}],
            }
            draft_path=root/'draft.json'
            atomic(draft_path,draft)
            subprocess.run([sys.executable,script,'init','demo','--draft',str(draft_path)],cwd=root,check=True,stdout=subprocess.DEVNULL)
            subprocess.run([sys.executable,script,'confirm','demo'],cwd=root,check=True,stdout=subprocess.DEVNULL)
            media_dir=root/'media'; media_dir.mkdir()
            wav=media_dir/'s01.wav'; mp4=media_dir/'s01.mp4'
            subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','sine=frequency=440:duration=4','-ar','48000','-ac','2',str(wav)],check=True)
            subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','color=c=green:s=180x320:r=30:d=5','-c:v','libx264','-pix_fmt','yuv420p',str(mp4)],check=True)
            assets_path=root/'assets.json'
            atomic(assets_path,{'shots':[{'id':'s01','audio':'media/s01.wav','clips':['media/s01.mp4'],'cues':[{'text':'你好世界。','start':0,'end':3.8}]}]})
            # 4 秒低于 30 秒，应暂停而非写 prepared.json
            subprocess.run([sys.executable,script,'prepare','demo','--assets',str(assets_path)],cwd=root,check=True,stdout=subprocess.DEVNULL)
            self.assertEqual(read(root/'outputs'/'demo'/'manifest.json')['state'],'暂停')
            # 接受时长并渲染
            subprocess.run([sys.executable,script,'prepare','demo','--assets',str(assets_path),'--accept-duration'],cwd=root,check=True,stdout=subprocess.DEVNULL)
            subprocess.run([sys.executable,script,'render','demo','--font','Sans'],cwd=root,check=True,stdout=subprocess.DEVNULL)
            manifest=read(root/'outputs'/'demo'/'manifest.json')
            self.assertEqual(manifest['state'],'完成')
            final=Path(manifest['latest_success']['path'])
            self.assertTrue(final.exists())
            ass_text=(final.parent/'subtitles.ass').read_text(encoding='utf-8')
            self.assertIn('WrapStyle: 0',ass_text)

if __name__=='__main__': unittest.main()
