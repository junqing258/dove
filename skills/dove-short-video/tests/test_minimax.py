import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import minimax as mm
from dove import atomic, lock, read


class APITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        self.old_batch=mm.BATCH; mm.BATCH=self.root/'batch'; self.p=self.root/'task'; self.p.mkdir()
        self.cfg={'base':'https://api.minimax.cn','key':'do-not-log'}
        atomic(self.p/'manifest.json',{'state':'已确认','confirmed_revision':1})
        atomic(self.p/'confirmed'/'1.json',{'revision':1,'visual_style':'风格','shots':[{'id':'s1','narration':'测试文字。','prompt':'移动'}]})
        mm.setup(self.cfg)
    def tearDown(self): mm.BATCH=self.old_batch; self.tmp.cleanup()

    def test_external_dialogue_plan_validates_cues_and_binds_audio_before_submission(self):
        draft_path = self.p / "confirmed/1.json"
        draft = read(draft_path)
        draft["settings"] = {
            "generate_audio": True,
            "target_seconds": 8,
            "sound_design": {"shots": [{"id": "s1", "window": "0–8 秒"}]},
        }
        atomic(draft_path, draft)
        audio = self.p / "voice.wav"
        audio.write_bytes(b"verified original dialogue")
        assets = self.p / "voice-assets.json"
        rows = [{"id": "s1", "audio": str(audio),
                 "cues": [{"text": "测试文字。", "start": 1, "end": 2}]}]
        atomic(assets, {"revision": 1, "shots": rows})
        with lock(self.p), patch.object(mm, "duration", return_value=8):
            mm.build_plan(self.p, assets)
            self.assertEqual(read(self.p / "video-plan.json")["shots"][0]["audio_sha256"],
                             mm.fingerprint(audio))
            audio.write_bytes(b"changed after planning")
            with patch.object(mm, "request") as request:
                with self.assertRaisesRegex(mm.Stop, "配音发生变化"):
                    mm.video(self.p, "s1", 8, self.cfg)
                request.assert_not_called()
            rows[0]["cues"][0]["text"] = "字幕不一致。"
            atomic(assets, {"revision": 1, "shots": rows})
            with self.assertRaisesRegex(mm.Stop, "字幕与确认原文不符"):
                mm.build_plan(self.p, assets)

    def test_confirmed_minimax_voice_is_used_and_frozen(self):
        draft=read(self.p/'confirmed'/'1.json')
        draft['settings']={'voice':'Chinese_radient_storyteller_nv1'}
        atomic(self.p/'confirmed'/'1.json',draft)
        mm.ensure_settings(self.p,self.cfg)
        self.assertEqual(read(self.p/'confirmed'/'1.settings.json')['voice'],'Chinese_radient_storyteller_nv1')
        resp={'base_resp':{'status_code':0},'data':{'audio':'abcd'},'extra_info':{'usage_characters':4}}
        with lock(self.p), patch.object(mm,'request',return_value=resp) as req, patch.object(mm,'duration',return_value=1):
            mm.tts(self.p,'s1',self.cfg)
        self.assertEqual(req.call_args.args[3]['voice_setting']['voice_id'],'Chinese_radient_storyteller_nv1')

    def test_http_error_shows_status_without_exposing_credentials(self):
        from urllib.error import HTTPError
        error=HTTPError('https://api.minimax.cn/v1/t2a_v2',401,'secret-detail',{},None)
        with patch.object(mm.urllib.request,'build_opener') as opener:
            opener.return_value.open.side_effect=error
            with self.assertRaises(mm.Stop) as caught:
                mm.request(self.cfg,'POST','/v1/t2a_v2',{})
        self.assertIn('401',str(caught.exception))
        self.assertNotIn('secret-detail',str(caught.exception))
        self.assertNotIn(self.cfg['key'],str(caught.exception))

    def test_reference_image_is_bound_to_confirmed_bytes_and_shots(self):
        import hashlib
        import subprocess
        image=self.root/'reference.png'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=red:s=512x512','-frames:v','1','-y',str(image)],check=True)
        draft=read(self.p/'confirmed'/'1.json')
        draft['settings']={'character_reference':{'path':'reference.png','sha256':hashlib.sha256(image.read_bytes()).hexdigest(),'shot_ids':['s1']}}
        atomic(self.p/'confirmed'/'1.json',draft)
        with patch.object(mm,'ROOT',self.root), lock(self.p), patch.object(mm,'audio_total',return_value=30), patch.object(mm,'attempt_id_for',return_value='audio'), patch.object(mm,'duration',return_value=4), patch.object(mm,'request',return_value={'task_id':'ref1'}) as req:
            mm.video(self.p,'s1',4,self.cfg)
            content=req.call_args.args[3]['content']
            self.assertEqual(content[1]['role'],'reference_image')
            self.assertTrue(content[1]['image_url']['url'].startswith('data:image/png;base64,'))
            self.assertIn('参考图1',content[0]['text'])
            image.write_bytes(b'changed')
            with self.assertRaisesRegex(mm.Stop,'已变更'): mm.reference_image(draft,'s1')
            self.assertIsNone(mm.reference_image(draft,'other'))

    def test_storyboard_and_character_references_are_both_submitted(self):
        import hashlib
        import subprocess
        image=self.root/'board.png'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=blue:s=512x512','-frames:v','1','-y',str(image)],check=True)
        ref={'path':'board.png','sha256':hashlib.sha256(image.read_bytes()).hexdigest()}
        draft=read(self.p/'confirmed'/'1.json')
        draft['settings']={'storyboard_required':True,'character_reference':dict(ref,shot_ids=['s1'])}
        draft['shots'][0]['storyboard']=ref
        atomic(self.p/'confirmed'/'1.json',draft)
        with patch.object(mm,'ROOT',self.root), lock(self.p), patch.object(mm,'audio_total',return_value=30), patch.object(mm,'attempt_id_for',return_value='audio'), patch.object(mm,'duration',return_value=4), patch.object(mm,'request',return_value={'task_id':'ref2'}) as req:
            mm.video(self.p,'s1',4,self.cfg)
            content=req.call_args.args[3]['content']
            self.assertEqual([x['role'] for x in content[1:]],['reference_image','reference_image'])
            self.assertIn('角色外观参考图1',content[0]['text'])
            self.assertIn('构图和场景参考图2',content[0]['text'])
            del draft['shots'][0]['storyboard']
            atomic(self.p/'confirmed'/'1.json',draft)
            with self.assertRaisesRegex(mm.Stop,'缺少已确认分镜图'):
                mm.video(self.p,'s1',4,self.cfg)
            self.assertEqual(req.call_count,1)
    def test_endpoint_images_follow_shot_boundaries(self):
        import hashlib
        import subprocess

        path = self.root / "frame.png"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "color=blue:s=288x512", "-frames:v", "1", str(path)], check=True)
        frame = {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        shot = {"id": "s1", "first_frame": frame, "last_frame": frame}
        draft = {"settings": {"storyboard_required": True}}
        with patch.object(mm, "ROOT", self.root):
            for part, count, expected in [(1, 1, ["first_frame", "last_frame"]),
                                          (1, 3, ["first_frame"]), (2, 3, []),
                                          (3, 3, ["last_frame"])]:
                body = {"content": [{"type": "text"}], "ratio": "9:16"}
                mm.add_shot_images(body, draft, shot, part, count)
                self.assertEqual([item["role"] for item in body["content"][1:]], expected)
                self.assertEqual(body["ratio"], "adaptive" if expected else "9:16")
            with self.assertRaisesRegex(mm.Stop, "互斥"):
                mm.add_shot_images({}, draft, dict(shot, storyboard=frame), 1, 1)
            draft["settings"]["character_reference"] = dict(frame, shot_ids=["s1"])
            with self.assertRaisesRegex(mm.Stop, "互斥"):
                mm.add_shot_images({}, draft, shot, 1, 1)

    def test_unknown_tts_never_resubmits(self):
        with lock(self.p), patch.object(mm,'request',side_effect=mm.Stop('timeout')) as call:
            with self.assertRaises(mm.Stop): mm.tts(self.p,'s1',self.cfg)
            with self.assertRaises(mm.Stop): mm.tts(self.p,'s1',self.cfg)
            self.assertEqual(call.call_count,1)
        a=next(iter(read(self.p/'budget.json')['attempts'].values()))
        self.assertEqual(a['state'],'unknown'); self.assertGreater(a['reserved'],0)
    def test_explicit_retry_retains_unknown_reservation_and_does_not_repeat(self):
        resp={'base_resp':{'status_code':0},'data':{'audio':'abcd'},'extra_info':{'usage_characters':4}}
        with lock(self.p), patch.object(mm,'request',side_effect=[mm.Stop('timeout'),resp]) as call, patch.object(mm,'duration',return_value=1):
            with self.assertRaises(mm.Stop): mm.tts(self.p,'s1',self.cfg)
            mm.tts(self.p,'s1',self.cfg,retry_unknown=True)
            with self.assertRaises(mm.Stop): mm.tts(self.p,'s1',self.cfg,retry_unknown=True)
            self.assertEqual(call.call_count,2)
        attempts=list(read(self.p/'budget.json')['attempts'].values())
        old=next(a for a in attempts if a['state']=='unknown')
        new=next(a for a in attempts if a['state']=='settled')
        self.assertEqual(new['retry_of'],old['id'])
        self.assertGreater(old['reserved'],0)
    def test_tts_saves_and_settles_and_rejects_duplicate(self):
        resp={'base_resp':{'status_code':0},'data':{'audio':'abcd'},'extra_info':{'usage_characters':4},'trace_id':'trace'}
        with lock(self.p), patch.object(mm,'request',return_value=resp) as call, patch.object(mm,'duration',return_value=3):
            mm.tts(self.p,'s1',self.cfg)
            with self.assertRaises(mm.Stop): mm.tts(self.p,'s1',self.cfg)
            self.assertEqual(call.call_count,1)
        a=next(iter(read(self.p/'budget.json')['attempts'].values()))
        self.assertEqual(a['state'],'settled'); self.assertEqual(a['actual'],800)
        self.assertEqual((self.p/'audio'/f"{a['id']}.mp3").read_bytes(),b'\xab\xcd')
    def test_duration_gate_occurs_before_video_submission(self):
        with lock(self.p), patch.object(mm,'audio_total',return_value=25), patch.object(mm,'request') as request:
            with self.assertRaises(mm.Stop): mm.video(self.p,'s1',4,self.cfg)
            request.assert_not_called()
    def test_expired_video_marks_unknown_without_request(self):
        with lock(self.p):
            aid=mm.reserve(self.p,mm.BATCH,mm.TASK_LIMIT,'video','s1-1','fp',1040000,1)
            mm.update(self.p,mm.BATCH,aid,state='submitted',remote_id='123')
            with patch.object(mm.time,'time',return_value=10**12), patch.object(mm,'request') as request:
                with self.assertRaises(mm.Stop): mm.poll(self.p,aid,self.cfg)
                request.assert_not_called()
            self.assertEqual(read(self.p/'budget.json')['attempts'][aid]['state'],'unknown')

    def test_redo_needs_new_confirmation_and_never_duplicates(self):
        resp={'base_resp':{'status_code':0},'data':{'audio':'abcd'},'extra_info':{'usage_characters':4}}
        with lock(self.p), patch.object(mm,'request',return_value=resp), patch.object(mm,'duration',return_value=4): mm.tts(self.p,'s1',self.cfg)
        with lock(self.p), patch.object(mm,'audio_total',return_value=30), patch.object(mm,'duration',return_value=4), patch.object(mm,'request',return_value={'task_id':'one'}):
            mm.video(self.p,'s1',4,self.cfg)
            old=mm.attempt_for(self.p,'video','s1-1')
            if not old: self.fail('missing video attempt')
            mm.update(self.p,mm.BATCH,old['id'],state='settled',actual=1040000)
            with self.assertRaises(mm.Stop): mm.video(self.p,'s1',4,self.cfg,redo=True)
            manifest=read(self.p/'manifest.json'); manifest.update(confirmed_revision=2,latest_success={'path':'old.mp4'}); atomic(self.p/'manifest.json',manifest)
            atomic(self.p/'confirmed'/'2.json',{'revision':2,'visual_style':'风格','shots':[{'id':'s1','narration':'测试文字。','prompt':'水平的城市'}]})
            mm.video(self.p,'s1',4,self.cfg,redo=True)
            with self.assertRaises(mm.Stop): mm.video(self.p,'s1',4,self.cfg,redo=True)
            attempt=mm.attempt_for(self.p,'video','s1-1')
            if not attempt: self.fail('missing redo attempt')
            self.assertEqual(attempt['revision'],2)

    def test_video_resume_uses_id_and_never_reposts(self):
        resp={'base_resp':{'status_code':0},'data':{'audio':'abcd'},'extra_info':{'usage_characters':4}}
        with lock(self.p), patch.object(mm,'request',return_value=resp), patch.object(mm,'duration',return_value=4): mm.tts(self.p,'s1',self.cfg)
        with lock(self.p), patch.object(mm,'audio_total',return_value=30), patch.object(mm,'duration',return_value=4), patch.object(mm,'request',return_value={'task_id':'123'}) as req:
            mm.video(self.p,'s1',4,self.cfg)
            with self.assertRaises(mm.Stop): mm.video(self.p,'s1',4,self.cfg)
            self.assertEqual(req.call_count,1)
        attempt=mm.attempt_for(self.p,'video','s1-1')
        if not attempt: self.fail('missing video attempt')
        with lock(self.p), patch.object(mm,'request',return_value={'task':{'status':'running'}}) as req:
            mm.poll(self.p,attempt['id'],self.cfg)
            self.assertEqual(req.call_args.args[1],'GET')

    def test_tts_allows_common_chinese_typography_punctuation(self):
        draft=read(self.p/'confirmed'/'1.json')
        draft['shots'][0]['narration']='“为什么——天空会变红……·”'
        atomic(self.p/'confirmed'/'1.json',draft)
        resp={'base_resp':{'status_code':0},'data':{'audio':'abcd'},'extra_info':{'usage_characters':20}}
        with lock(self.p), patch.object(mm,'request',return_value=resp) as req, patch.object(mm,'duration',return_value=2):
            mm.tts(self.p,'s1',self.cfg)
            self.assertEqual(req.call_count,1)

    def test_sound_windows_rejects_duplicate_ids_and_validates_tts_state(self):
        bad_draft={
            'revision':1,'visual_style':'风格',
            'settings':{
                'generate_audio':True,'target_seconds':16,
                'sound_design':{'shots':[
                    {'id':'s1','window':'0–6 秒'},
                    {'id':'s1','window':'6–10 秒'},
                    {'id':'s2','window':'10–16 秒'},
                ]},
            },
            'shots':[{'id':'s1','narration':'一。','prompt':'画面'},{'id':'s2','narration':'二。','prompt':'画面'}],
        }
        with self.assertRaisesRegex(mm.Stop,'重复'):
            mm.sound_windows(bad_draft)
        good_draft={
            'revision':1,'visual_style':'风格',
            'settings':{
                'generate_audio':True,'target_seconds':10,
                'sound_design':{'shots':[{'id':'s1','window':'0–10 秒'}]},
            },
            'shots':[{'id':'s1','narration':'测试。','prompt':'画面'}],
        }
        atomic(self.p/'confirmed'/'1.json',good_draft)
        # TTS 未完成时，即便启用了原生音效窗口也不可短路跳过校验。
        with lock(self.p):
            with self.assertRaisesRegex(mm.Stop,'先完成全部分镜配音'):
                mm.build_plan(self.p)
            with self.assertRaisesRegex(mm.Stop,'先完成全部分镜配音'):
                mm.video(self.p,'s1',10,self.cfg)

    def test_endpoint_ratio_allows_ai_9_16_and_uses_accurate_error_label(self):
        import hashlib
        import subprocess
        img_ai=self.root/'ai_9_16.png'
        img_sq=self.root/'square.png'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=blue:s=768x1344','-frames:v','1','-y',str(img_ai)],check=True)
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=blue:s=512x512','-frames:v','1','-y',str(img_sq)],check=True)
        with patch.object(mm,'ROOT',self.root):
            item=mm.image_item({'path':'ai_9_16.png','sha256':hashlib.sha256(img_ai.read_bytes()).hexdigest()},'first_frame')
            self.assertEqual(item['role'],'first_frame')
            with self.assertRaisesRegex(mm.Stop,'首帧图须使用目标画幅'):
                mm.image_item({'path':'square.png','sha256':hashlib.sha256(img_sq.read_bytes()).hexdigest()},'first_frame')

    def test_poll_is_idempotent_when_settled_and_checks_native_audio(self):
        import subprocess
        with lock(self.p):
            aid=mm.reserve(self.p,mm.BATCH,mm.TASK_LIMIT,'video','s1-1','fp',1040000,1)
            mm.update(self.p,mm.BATCH,aid,state='submitted',remote_id='r1')
            mm.update(self.p,mm.BATCH,aid,state='settled',actual=1040000)
            (self.p/'clips').mkdir()
            (self.p/'clips'/f'{aid}.mp4').write_bytes(b'cached')
            with patch.object(mm,'request') as req:
                mm.poll(self.p,aid,self.cfg)
                req.assert_not_called()
        # generate_audio=True 时 poll 应拒绝无音轨视频
        draft=read(self.p/'confirmed'/'1.json')
        draft['settings']={'generate_audio':True,'target_seconds':4,'sound_design':{'shots':[{'id':'s1','window':'0–4 秒'}]}}
        atomic(self.p/'confirmed'/'1.json',draft)
        silent_mp4=self.root/'silent.mp4'
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','color=c=red:s=90x160:r=30:d=4','-c:v','libx264','-pix_fmt','yuv420p',str(silent_mp4)],check=True)
        with lock(self.p):
            aid2=mm.reserve(self.p,mm.BATCH,mm.TASK_LIMIT,'video','s2-1','fp',1040000,1)
            mm.update(self.p,mm.BATCH,aid2,state='submitted',remote_id='r2')
            resp={'task':{'status':'succeeded','content':{'url':'https://example.com/v.mp4'},'usage':{'output_seconds':4}}}
            with patch.object(mm,'request',return_value=resp), patch.object(mm,'download',return_value=silent_mp4.read_bytes()):
                with self.assertRaisesRegex(mm.Stop,'缺少音轨'):
                    mm.poll(self.p,aid2,self.cfg)

    def test_https_only_redirect_blocks_http_downgrade(self):
        handler=mm.HttpsOnlyRedirect()
        with self.assertRaisesRegex(mm.Stop,'HTTPS'):
            handler.redirect_request(None,None,302,'Found',{},'http://insecure.example.com/a.mp4')

if __name__=='__main__': unittest.main()

# Workers share a task directory and exercise real kernel locks without a network call.
def _concurrent_tts(task, batch, queue):
    import time
    from pathlib import Path
    from unittest.mock import patch

    import minimax as m
    from dove import lock
    m.BATCH=Path(batch)
    def fake(*args,**kwargs):
        queue.put('sent'); time.sleep(.2)
        return {'base_resp':{'status_code':0},'data':{'audio':'abcd'},'extra_info':{'usage_characters':4}}
    with lock(Path(task)), patch.object(m,'request',side_effect=fake), patch.object(m,'duration',return_value=1):
        try: m.tts(Path(task),'s1',{'base':'https://api.minimax.cn','key':'test'})
        except m.Stop: queue.put('blocked')

class ConcurrencyTests(unittest.TestCase):
    def test_two_sessions_submit_only_once(self):
        import multiprocessing
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); p=root/'task'; p.mkdir(); batch=root/'batch'
            mm.initialize(batch,'https://api.minimax.cn','CNY',mm.BATCH_LIMIT,mm.RATES)
            atomic(p/'manifest.json',{'state':'已确认','confirmed_revision':1})
            atomic(p/'confirmed'/'1.json',{'shots':[{'id':'s1','narration':'测试。','prompt':'画面'}]})
            ctx=multiprocessing.get_context('fork'); q=ctx.Queue()
            workers=[ctx.Process(target=_concurrent_tts,args=(str(p),str(batch),q)) for _ in range(2)]
            for w in workers: w.start()
            for w in workers: w.join(10); self.assertEqual(w.exitcode,0)
            self.assertEqual(sorted([q.get(timeout=2),q.get(timeout=2)]),['blocked','sent'])
            self.assertEqual(len(read(p/'budget.json')['attempts']),1)
