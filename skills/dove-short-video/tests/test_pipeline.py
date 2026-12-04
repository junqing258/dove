import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
                    with self.assertRaisesRegex(mm.Stop,'clips/overrides'):
                        mm.make_assets(task)
                    # 合法修正片段（9:16、含音轨、覆盖计划窗口）被选用，原件不变
                    fixed=task/'clips'/'overrides'/f'{v}-fix.mp4'
                    fixed.parent.mkdir()
                    subprocess.run([
                        'ffmpeg','-v','error','-y',
                        '-f','lavfi','-i','color=c=green:s=90x160:r=30:d=5',
                        '-f','lavfi','-i','sine=frequency=330:duration=5',
                        '-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',str(fixed),
                    ],check=True)
                    source_hash=mm.fingerprint(clip)
                    atomic(task/'clip-overrides.json',{v:{
                        'path':f'task/clips/overrides/{v}-fix.mp4',
                        'source_sha256':source_hash,
                        'output_sha256':mm.fingerprint(fixed),
                        'confirmed_revision':1,
                    }})
                    mm.make_assets(task)
                    self.assertEqual(mm.fingerprint(clip),source_hash)
                    trimmed=read(task/'assets.json')['shots'][0]['clips'][0]
                    self.assertTrue(Path(trimmed).exists())
            finally: mm.BATCH=old

    def test_native_override_reaches_prepare_and_render(self):
        script=str(Path(__file__).resolve().parents[1]/'scripts'/'dove.py')
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); task=root/'outputs'/'demo'; task.mkdir(parents=True); old=mm.BATCH; mm.BATCH=root/'batch'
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
                    make_media(clip,audio=True,color='blue')
                    update(task,mm.BATCH,v,state='settled',actual=5*260000)
                    fixed=task/'clips'/'overrides'/f'{v}-fix.mp4'
                    fixed.parent.mkdir()
                    make_media(fixed,audio=True,color='green')
                    atomic(task/'clip-overrides.json',{v:{
                        'path':f'outputs/demo/clips/overrides/{v}-fix.mp4',
                        'source_sha256':mm.fingerprint(clip),
                        'output_sha256':mm.fingerprint(fixed),
                        'confirmed_revision':1,
                    }})
                    mm.make_assets(task)
                # 闭环：make_assets 的产物交给 dove.py prepare / render
                subprocess.run([sys.executable,script,'prepare','demo','--assets',str(task/'assets.json'),'--accept-duration'],cwd=root,check=True,stdout=subprocess.DEVNULL)
                subprocess.run([sys.executable,script,'render','demo','--font','Sans'],cwd=root,check=True,stdout=subprocess.DEVNULL)
                manifest=read(task/'manifest.json')
                self.assertEqual(manifest['state'],'完成')
                self.assertIsNotNone(manifest['latest_success'])
                self.assertTrue(Path(manifest['latest_success']['path']).exists())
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
            self.assertTrue((final.parent/'preview-grid.png').exists())
            ass_text=(final.parent/'subtitles.ass').read_text(encoding='utf-8')
            self.assertIn('WrapStyle: 0',ass_text)

def make_media(path,s='90x160',seconds=5,audio=False,color='red'):
    cmd=['ffmpeg','-v','error','-y','-f','lavfi','-i',f'color=c={color}:s={s}:r=30:d={seconds}']
    if audio: cmd+=['-f','lavfi','-i',f'sine=frequency=220:duration={seconds}']
    cmd+=['-c:v','libx264','-pix_fmt','yuv420p']+(['-c:a','aac'] if audio else [])+[str(path)]
    subprocess.run(cmd,check=True)


class OverrideValidationTests(unittest.TestCase):
    """clip-overrides 的路径、画幅、版本与时间窗校验。"""

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.task=self.root/'task'
        (self.task/'clips'/'overrides').mkdir(parents=True)
        self.source=self.task/'clips'/'abc.mp4'
        make_media(self.source,audio=True,color='blue')
        self.part={'id':'s1-1','start':0,'end':5,'seconds':5}
        self.corrected=self.task/'clips'/'overrides'/'abc-fix.mp4'
        make_media(self.corrected,audio=True,color='green')
        self.entry={
            'path':'task/clips/overrides/abc-fix.mp4',
            'source_sha256':mm.fingerprint(self.source),
            'output_sha256':mm.fingerprint(self.corrected),
            'confirmed_revision':1,
        }

    def tearDown(self):
        self.tmp.cleanup()

    def resolve(self,entry=None,revision=1):
        with patch.object(mm,'ROOT',self.root):
            return mm.resolve_clip_override(self.task,self.part,self.source,entry or self.entry,revision)

    def test_valid_override_is_accepted(self):
        self.assertEqual(self.resolve(),self.corrected.resolve())

    def test_path_outside_overrides_is_rejected(self):
        outside=self.task/'clips'/'abc-copy.mp4'
        make_media(outside,audio=True,color='green')
        entry={**self.entry,'path':'task/clips/abc-copy.mp4','output_sha256':mm.fingerprint(outside)}
        with self.assertRaisesRegex(mm.Stop,'clips/overrides'):
            self.resolve(entry)

    def test_non_vertical_aspect_is_rejected(self):
        wide=self.task/'clips'/'overrides'/'wide.mp4'
        make_media(wide,s='160x90',audio=True)
        entry={**self.entry,'path':'task/clips/overrides/wide.mp4','output_sha256':mm.fingerprint(wide)}
        with self.assertRaisesRegex(mm.Stop,'9:16'):
            self.resolve(entry)

    def test_lower_resolution_is_rejected(self):
        small=self.task/'clips'/'overrides'/'small.mp4'
        make_media(small,s='54x96',audio=True)
        entry={**self.entry,'path':'task/clips/overrides/small.mp4','output_sha256':mm.fingerprint(small)}
        with self.assertRaisesRegex(mm.Stop,'分辨率'):
            self.resolve(entry)

    def test_missing_revision_is_rejected(self):
        entry=dict(self.entry);entry.pop('confirmed_revision')
        with self.assertRaisesRegex(mm.Stop,'confirmed_revision'):
            self.resolve(entry)

    def test_revision_change_requires_matching_window(self):
        entry=dict(self.entry)
        with self.assertRaisesRegex(mm.Stop,'重新登记'):
            self.resolve(entry,revision=2)
        entry['window']=[1,6]
        with self.assertRaisesRegex(mm.Stop,'重新登记'):
            self.resolve(entry,revision=2)
        entry['window']=[0,5]
        self.assertEqual(self.resolve(entry,revision=2),self.corrected.resolve())

    def test_changed_source_or_output_is_rejected(self):
        entry={**self.entry,'source_sha256':'0'*64}
        with self.assertRaisesRegex(mm.Stop,'原件记录不符'):
            self.resolve(entry)
        entry={**self.entry,'output_sha256':'0'*64}
        with self.assertRaisesRegex(mm.Stop,'与记录不符'):
            self.resolve(entry)


class PreviewGridTests(unittest.TestCase):
    def test_short_video_still_produces_preview(self):
        import dove
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);clip=root/'clip.mp4';grid=root/'grid.png'
            make_media(clip,s='90x160',seconds=0.1)
            dove.preview_grid(clip,grid)
            self.assertTrue(grid.exists())
            info=dove.probe(grid)
            video=next(s for s in info['streams'] if s['codec_type']=='video')
            self.assertEqual((video['width'],video['height']),(1080,1280))


if __name__=='__main__': unittest.main()