import base64
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bailian as b
import minimax as mm
from config import load_bailian_config
from dove import atomic, lock, read
from timeline import map_cues


def sse(*items):
    lines = [b"id:1\n", b"event:result\n", b":HTTP_STATUS/200\n"]
    for item in items:
        lines.append(
            ("data:" + json.dumps(item, ensure_ascii=False) + "\n").encode("utf-8")
        )
        lines.append(b"\n")
    return lines


def sentence(index, words):
    return {
        "output": {
            "sentence": {"index": index, "words": words},
            "finish_reason": "null",
        }
    }


class BailianUnitTests(unittest.TestCase):
    def test_config_dotenv_and_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, ".env").write_text('DASHSCOPE_API_KEY="first"\n')
            self.assertEqual(load_bailian_config(tmp, {})["key"], "first")
            self.assertEqual(
                load_bailian_config(tmp, {})["base"],
                "https://dashscope.aliyuncs.com",
            )
            self.assertEqual(
                load_bailian_config(
                    tmp,
                    {
                        "DASHSCOPE_API_KEY": "second",
                        "DASHSCOPE_API_BASE": "https://dashscope-intl.aliyuncs.com",
                    },
                ),
                {"key": "second", "base": "https://dashscope-intl.aliyuncs.com"},
            )
            with self.assertRaises(ValueError):
                load_bailian_config(tmp, {"DASHSCOPE_API_KEY": ""})
            with self.assertRaises(ValueError):
                load_bailian_config(
                    tmp,
                    {
                        "DASHSCOPE_API_KEY": "x",
                        "DASHSCOPE_API_BASE": "https://example.com",
                    },
                )

    def test_model_and_voice_selection(self):
        self.assertEqual(b.choose_model({}), "cosyvoice-v3-flash")
        self.assertEqual(b.choose_model({"tts_model": "cosyvoice-v2"}), "cosyvoice-v2")
        self.assertEqual(
            b.choose_model({}, {"model_tts": "cosyvoice-v3-plus"}), "cosyvoice-v3-plus"
        )
        with self.assertRaises(b.BailianError):
            b.choose_model({"tts_model": "unknown-model"})
        self.assertEqual(b.choose_voice({}), "longwan_v3")
        self.assertEqual(b.choose_voice({"voice_gender": "male"}), "longanyang")
        self.assertEqual(b.choose_voice({"voice": "custom_voice-1"}), "custom_voice-1")
        self.assertEqual(b.choose_voice({}, {"voice": "frozen"}), "frozen")
        with self.assertRaises(b.BailianError):
            b.choose_voice({"voice_gender": "other"})
        with self.assertRaises(b.BailianError):
            b.choose_voice({"voice": "bad voice"})

    def test_parse_stream_audio_timestamps_and_usage(self):
        audio_chunk = base64.b64encode(b"abc").decode()
        first = base64.b64encode(b"ab").decode()
        lines = sse(
            {
                "output": {
                    "type": "sentence-begin",
                    "audio": {"data": ""},
                    "finish_reason": "null",
                    "sentence": {
                        "index": 0,
                        "words": [
                            {"text": "你", "begin_time": 100, "end_time": 300},
                            {"text": "好", "begin_time": 300, "end_time": 500},
                            {"text": "。", "begin_time": 500, "end_time": 520},
                        ],
                    },
                }
            },
            {
                "output": {
                    "type": "sentence-synthesis",
                    "audio": {"data": first},
                    "finish_reason": "null",
                    "sentence": {"index": 0, "words": []},
                }
            },
            {
                "output": {
                    "type": "sentence-synthesis",
                    "audio": {"data": audio_chunk},
                    "finish_reason": "null",
                    "sentence": {"index": 0, "words": []},
                }
            },
            {
                "output": {
                    "type": "sentence-end",
                    "audio": {"data": ""},
                    "finish_reason": "null",
                    "sentence": {
                        "index": 0,
                        "words": [
                            {"text": "你", "begin_time": 100, "end_time": 300},
                            {"text": "好", "begin_time": 300, "end_time": 500},
                            {"text": "。", "begin_time": 500, "end_time": 900},
                        ],
                    },
                },
                "usage": {"characters": 5},
            },
            {
                "output": {
                    "audio": {"data": "", "url": "https://example.com/a.mp3"},
                    "finish_reason": "stop",
                },
                "usage": {"characters": 5},
                "request_id": "req-1",
            },
        )
        audio, rows, usage, request_id = b.parse_stream(lines)
        self.assertEqual(audio, b"ab" + b"abc")
        self.assertEqual(usage, 5)
        self.assertEqual(request_id, "req-1")
        cues = map_cues("你好。", rows, 1.2)
        self.assertEqual([c["text"] for c in cues], ["你好。"])
        self.assertAlmostEqual(cues[0]["end"], 0.5)

    def test_parse_stream_requires_terminal_usage_and_audio(self):
        complete = {
            "output": {
                "audio": {"data": base64.b64encode(b"abc").decode()},
                "finish_reason": "stop",
            },
            "usage": {"characters": 2},
        }
        lines = sse(complete)
        with self.assertRaises(b.BailianError):
            b.parse_stream(lines[:-2])
        with self.assertRaises(b.BailianError):
            b.parse_stream(sse({"output": {"finish_reason": "stop"}, "usage": {"characters": 2}}))
        with self.assertRaises(b.BailianError):
            b.parse_stream(sse({"output": {"audio": {"data": base64.b64encode(b"abc").decode()}, "finish_reason": "stop"}}))
        with self.assertRaisesRegex(b.BailianError, "code=500"):
            b.parse_stream(sse({"code": 500, "message": "x"}))

    def test_http_error_reports_status_without_leaking_key(self):
        from urllib.error import HTTPError
        error = HTTPError(b.TTS_PATH, 401, "secret-detail", {}, None)
        with patch.object(b.urllib.request, "build_opener") as opener:
            opener.return_value.open.side_effect = error
            with self.assertRaises(b.BailianError) as caught:
                b.synthesize({"key": "super-secret-key", "base": "https://dashscope.aliyuncs.com"}, b.tts_payload("你好", "longwan_v3"))
        self.assertIn("401", str(caught.exception))
        self.assertNotIn("super-secret-key", str(caught.exception))
        self.assertNotIn("secret-detail", str(caught.exception))

    def test_video_payload_t2v_and_i2v(self):
        body = b.video_payload("一只猫", 5)
        self.assertEqual(body["model"], b.VIDEO_T2V_MODEL)
        self.assertEqual(body["parameters"]["ratio"], "9:16")
        self.assertEqual(body["parameters"]["resolution"], "720P")
        self.assertFalse(body["parameters"]["prompt_extend"])
        self.assertFalse(body["parameters"]["watermark"])
        self.assertEqual(body["parameters"]["duration"], 5)
        media = [
            {"type": "first_frame", "url": "data:image/png;base64,AA=="},
            {"type": "last_frame", "url": "data:image/png;base64,BB=="},
        ]
        body = b.video_payload("一只猫", 6, media=media)
        self.assertEqual(body["model"], b.VIDEO_I2V_MODEL)
        self.assertEqual(body["input"]["media"], media)
        self.assertNotIn("ratio", body["parameters"])
        with self.assertRaises(b.BailianError):
            b.video_payload("一只猫", 6, media=[{"type": "last_frame", "url": "x"}])
        with self.assertRaises(b.BailianError):
            b.video_payload("x" * 5001, 5)
        with self.assertRaises(b.BailianError):
            b.video_payload("猫", 1)


class BailianIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old_batch = mm.BATCH
        mm.BATCH = self.root / "batch"
        self.p = self.root / "task"
        self.p.mkdir()
        self.cfg = {"base": "https://api.minimax.cn", "key": "do-not-log"}
        atomic(self.p / "manifest.json", {"state": "已确认", "confirmed_revision": 1})
        atomic(
            self.p / "confirmed" / "1.json",
            {
                "revision": 1,
                "visual_style": "风格",
                "shots": [
                    {"id": "s1", "narration": "你好。", "prompt": "移动"}
                ],
            },
        )
        mm.setup(self.cfg)

    def tearDown(self):
        mm.BATCH = self.old_batch
        self.tmp.cleanup()

    def test_ensure_settings_freezes_bailian_audio_and_video(self):
        draft = read(self.p / "confirmed" / "1.json")
        draft["settings"] = {
            "tts_provider": "bailian",
            "voice_gender": "male",
            "video_provider": "bailian",
        }
        atomic(self.p / "confirmed" / "1.json", draft)
        mm.ensure_settings(self.p, self.cfg)
        frozen = read(self.p / "confirmed" / "1.settings.json")
        self.assertEqual(frozen["tts_provider"], "bailian")
        self.assertEqual(frozen["model_tts"], "cosyvoice-v3-flash")
        self.assertEqual(frozen["voice"], "longanyang")
        self.assertEqual(frozen["tts_rate_millionths_per_char"], b.TTS_RATE)
        self.assertEqual(frozen["video_provider"], "bailian")
        self.assertEqual(frozen["resolution"], "720P")
        self.assertEqual(frozen["video_rate_millionths_per_second"], b.VIDEO_RATE)
        mm.ensure_settings(self.p, self.cfg)

    def test_tts_settles_and_blocks_duplicate(self):
        draft = read(self.p / "confirmed" / "1.json")
        draft["settings"] = {"tts_provider": "bailian", "voice": "longwan_v3"}
        atomic(self.p / "confirmed" / "1.json", draft)
        mm.ensure_settings(self.p, self.cfg)
        rows = [
            {
                "timestamped_words": [
                    {"word": "你", "time_begin": 100, "time_end": 300},
                    {"word": "好", "time_begin": 300, "time_end": 500},
                    {"word": "。", "time_begin": 500, "time_end": 900},
                ]
            }
        ]
        with lock(self.p), patch.object(
            mm, "load_bailian_config", return_value={"key": "secret", "base": "https://dashscope.aliyuncs.com"}
        ), patch.object(
            mm.bailian, "synthesize", return_value=(b"\xff\xfbmp3", rows, 5, "req-1")
        ) as request, patch.object(mm, "duration", return_value=1.0):
            mm.tts(self.p, "s1", self.cfg)
            with self.assertRaises(mm.Stop):
                mm.tts(self.p, "s1", self.cfg)
            self.assertEqual(request.call_count, 1)
            body = request.call_args.args[1]
            self.assertEqual(body["model"], "cosyvoice-v3-flash")
            self.assertEqual(body["input"]["voice"], "longwan_v3")
            self.assertTrue(body["input"]["word_timestamp_enabled"])
        attempt = next(iter(read(self.p / "budget.json")["attempts"].values()))
        self.assertEqual(attempt["state"], "settled")
        self.assertEqual(attempt["actual"], 5 * b.TTS_RATE)
        self.assertEqual(attempt["reserved"], 2 * len("你好。") * b.TTS_RATE)
        self.assertEqual((self.p / "audio" / f"{attempt['id']}.mp3").read_bytes(), b"\xff\xfbmp3")
        meta = read(self.p / "audio" / f"{attempt['id']}.json")
        self.assertEqual(meta["provider"], "bailian_tts")
        self.assertEqual(meta["usage_characters"], 5)
        self.assertNotIn("secret", (self.p / "budget.json").read_text())

    def test_tts_timeout_marks_unknown_and_recovers(self):
        draft = read(self.p / "confirmed" / "1.json")
        draft["settings"] = {"tts_provider": "bailian"}
        atomic(self.p / "confirmed" / "1.json", draft)
        mm.ensure_settings(self.p, self.cfg)
        with lock(self.p), patch.object(
            mm, "load_bailian_config", return_value={"key": "secret", "base": "https://dashscope.aliyuncs.com"}
        ), patch.object(
            mm.bailian, "synthesize", side_effect=b.BailianError("timeout")
        ):
            with self.assertRaises(b.BailianError):
                mm.tts(self.p, "s1", self.cfg)
        attempt = next(iter(read(self.p / "budget.json")["attempts"].values()))
        self.assertEqual(attempt["state"], "unknown")
        audio_path = self.p / "audio" / f"{attempt['id']}.mp3"
        audio_path.parent.mkdir(exist_ok=True)
        audio_path.write_bytes(b"audio")
        atomic(self.p / "audio" / f"{attempt['id']}.subtitle", [])
        atomic(
            self.p / "audio" / f"{attempt['id']}.json",
            {
                "attempt_id": attempt["id"],
                "shot_id": "s1",
                "provider": "bailian_tts",
                "usage_characters": 5,
                "audio": str(audio_path),
            },
        )
        with lock(self.p), patch.object(mm, "duration", return_value=1.0):
            mm.recover_tts(self.p, "s1")
        recovered = read(self.p / "budget.json")["attempts"][attempt["id"]]
        self.assertEqual(recovered["state"], "settled")
        self.assertEqual(recovered["actual"], 5 * b.TTS_RATE)

    def test_video_t2v_submits_wan27_and_reserves_rate(self):
        draft = read(self.p / "confirmed" / "1.json")
        draft["settings"] = {"video_provider": "bailian"}
        atomic(self.p / "confirmed" / "1.json", draft)
        mm.ensure_settings(self.p, self.cfg)
        cfg = {"key": "secret", "base": "https://dashscope.aliyuncs.com"}
        with lock(self.p), patch.object(
            mm, "audio_total", return_value=30
        ), patch.object(
            mm, "attempt_id_for", return_value="audio"
        ), patch.object(
            mm, "duration", return_value=4
        ), patch.object(
            mm.bailian, "request", return_value={"output": {"task_id": "task-1"}}
        ) as request:
            mm.video(self.p, "s1", 4, cfg)
        body = request.call_args.args[3]
        self.assertEqual(body["model"], b.VIDEO_T2V_MODEL)
        self.assertEqual(body["input"]["prompt"], "风格。移动")
        self.assertEqual(body["parameters"]["ratio"], "9:16")
        self.assertEqual(body["parameters"]["duration"], 4)
        self.assertTrue(request.call_args.kwargs["async_job"])
        attempt = mm.attempt_for(self.p, "video", "s1-1")
        self.assertEqual(attempt["reserved"], 4 * b.VIDEO_RATE)
        self.assertEqual(attempt["remote_id"], "task-1")

    def test_video_i2v_uses_first_and_last_frames_and_rejects_references(self):
        frame = self.root / "frame.png"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=blue:s=288x512",
                "-frames:v",
                "1",
                str(frame),
            ],
            check=True,
        )
        ref = {
            "path": frame.name,
            "sha256": hashlib.sha256(frame.read_bytes()).hexdigest(),
        }
        draft = read(self.p / "confirmed" / "1.json")
        draft["settings"] = {"video_provider": "bailian", "storyboard_required": True}
        draft["shots"][0]["first_frame"] = ref
        draft["shots"][0]["last_frame"] = ref
        atomic(self.p / "confirmed" / "1.json", draft)
        mm.ensure_settings(self.p, self.cfg)
        cfg = {"key": "secret", "base": "https://dashscope.aliyuncs.com"}
        with patch.object(mm, "ROOT", self.root), lock(self.p), patch.object(
            mm, "audio_total", return_value=30
        ), patch.object(
            mm, "attempt_id_for", return_value="audio"
        ), patch.object(
            mm, "duration", return_value=4
        ), patch.object(
            mm.bailian, "request", return_value={"output": {"task_id": "task-2"}}
        ) as request:
            mm.video(self.p, "s1", 4, cfg)
        body = request.call_args.args[3]
        self.assertEqual(body["model"], b.VIDEO_I2V_MODEL)
        self.assertEqual(
            [m["type"] for m in body["input"]["media"]],
            ["first_frame", "last_frame"],
        )
        self.assertTrue(
            body["input"]["media"][0]["url"].startswith("data:image/png;base64,")
        )
        # 分镜图参考模式暂不支持
        draft = read(self.p / "confirmed" / "1.json")
        del draft["shots"][0]["first_frame"]
        del draft["shots"][0]["last_frame"]
        draft["shots"][0]["storyboard"] = ref
        atomic(self.p / "confirmed" / "1.json", draft)
        dirty = self.p / "video-plan.json"
        if dirty.exists():
            dirty.unlink()
        with patch.object(mm, "ROOT", self.root), lock(self.p), patch.object(
            mm, "audio_total", return_value=30
        ), patch.object(
            mm, "attempt_id_for", return_value="audio"
        ), patch.object(
            mm, "duration", return_value=4
        ), patch.object(mm.bailian, "request") as blocked:
            with self.assertRaisesRegex(mm.Stop, "分镜图"):
                mm.video(self.p, "s1", 4, cfg)
            blocked.assert_not_called()

    def test_poll_bailian_downloads_and_settles(self):
        draft = read(self.p / "confirmed" / "1.json")
        draft["settings"] = {"video_provider": "bailian", "generate_audio": False}
        atomic(self.p / "confirmed" / "1.json", draft)
        mp4 = self.root / "ok.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=red:s=288x512:r=30:d=4",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(mp4),
            ],
            check=True,
        )
        with lock(self.p):
            aid = mm.reserve(
                self.p, mm.BATCH, mm.TASK_LIMIT, "video", "s1-1", "fp", 4 * b.VIDEO_RATE, 1
            )
            mm.update(self.p, mm.BATCH, aid, state="submitted", remote_id="r1")
        cfg = {"key": "secret", "base": "https://dashscope.aliyuncs.com"}
        running = {"output": {"task_status": "RUNNING"}}
        done = {
            "output": {"task_status": "SUCCEEDED", "video_url": "https://example.com/v.mp4"},
            "usage": {"duration": 4, "output_video_duration": 4},
        }
        with lock(self.p), patch.object(
            mm.bailian, "request", side_effect=[running, done]
        ) as request, patch.object(mm, "download", return_value=mp4.read_bytes()):
            mm.poll(self.p, aid, cfg)
            self.assertEqual(
                read(self.p / "budget.json")["attempts"][aid]["state"], "submitted"
            )
            mm.poll(self.p, aid, cfg)
            self.assertEqual(request.call_count, 2)
            mm.poll(self.p, aid, cfg)
            self.assertEqual(request.call_count, 2)
        attempt = read(self.p / "budget.json")["attempts"][aid]
        self.assertEqual(attempt["state"], "settled")
        self.assertEqual(attempt["actual"], 4 * b.VIDEO_RATE)
        self.assertTrue((self.p / "clips" / f"{aid}.mp4").exists())
        self.assertEqual(read(self.p / "clips" / f"{aid}.json")["output_seconds"], 4)


if __name__ == "__main__":
    unittest.main()
