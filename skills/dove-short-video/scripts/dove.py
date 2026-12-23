#!/usr/bin/env python3
"""dove-short-video 的本地离线草稿与媒体处理流水线。"""

import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import wave
from pathlib import Path

ROOT = Path.cwd()
FPS = 30
AUDIO_RATE = 48000
AUDIO_CHANNELS = 2
AUDIO_BYTES_PER_FRAME = AUDIO_CHANNELS * 2


def fail(message):
    raise ValueError(message)


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def atomic(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        d = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(d)
        finally:
            os.close(d)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def task_path(task):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", task):
        fail("invalid task ID")
    return ROOT / "outputs" / task


@contextlib.contextmanager
def lock(p):
    p.mkdir(parents=True, exist_ok=True)
    with open(p / ".lock", "a+") as f:
        until = time.monotonic() + 10
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    fail("task lock busy; read committed manifest and retry later")
                time.sleep(0.1)
        f.seek(0)
        f.truncate()
        f.write(f"pid={os.getpid()} acquired={time.time()}\n")
        f.flush()
        os.fsync(f.fileno())
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def resolve_workspace_file(raw_path, label):
    if not isinstance(raw_path, str) or not raw_path.strip():
        fail("missing " + label)
    path = Path(raw_path)
    resolved = (path if path.is_absolute() else ROOT / path).resolve()
    if not resolved.is_relative_to(ROOT.resolve()) or not resolved.is_file():
        fail(f"{label} must be a file inside the workspace: {raw_path}")
    return resolved


def _validate_image_ref(ref, label):
    if not isinstance(ref, dict):
        fail(f"invalid {label}")
    path_value, digest_value = ref.get("path"), ref.get("sha256")
    if (
        not isinstance(path_value, str)
        or not path_value.strip()
        or not isinstance(digest_value, str)
        or not re.fullmatch(r"[a-f0-9]{64}", digest_value)
    ):
        fail(f"invalid {label} path or sha256")


def default_new_video_audio(draft):
    settings = draft.setdefault("settings", {})
    if not isinstance(settings, dict) or settings.get("generate_audio") is False:
        return
    settings.setdefault("generate_audio", True)
    if "sound_design" in settings:
        return
    shots = draft.get("shots")
    if not isinstance(shots, list) or not shots or not all(isinstance(s, dict) for s in shots):
        return  # validate_draft reports malformed shots.
    count = len(shots)
    if "target_seconds" not in settings:
        # Rough draft timing at four characters per second for native audio.
        cursor = 0
        rows = []
        for shot in shots:
            length = len(str(shot.get("narration", "")).strip())
            end = cursor + min(15, max(4, (length + 3) // 4))
            rows.append({"id": shot.get("id"), "window": f"{cursor}–{end} 秒"})
            cursor = end
        settings.update(target_seconds=cursor, sound_design={"shots": rows})
        return
    target = settings["target_seconds"]
    if type(target) is not int or not 4 * count <= target <= 15 * count:
        fail("target_seconds must allow 4–15 seconds per native-audio shot")
    settings["sound_design"] = {"shots": [
        {"id": shot.get("id"), "window": f"{i * target // count}–{(i + 1) * target // count} 秒"}
        for i, shot in enumerate(shots)
    ]}


def validate_draft(d):
    if type(d.get("revision")) is not int or d["revision"] < 1:
        fail("revision must be a positive integer")
    if d.get("input_mode") not in ("topic", "original"):
        fail("invalid input_mode")
    for k in ("original_input", "title", "visual_style"):
        if not isinstance(d.get(k), str) or not d[k].strip():
            fail("missing " + k)
    shots = d.get("shots")
    if not isinstance(shots, list) or not shots:
        fail("shots must be nonempty")
    ids = set()
    shot_order = []
    for s in shots:
        if not isinstance(s, dict):
            fail("invalid shot")
        for k in ("id", "narration", "prompt"):
            if not isinstance(s.get(k), str) or not s[k].strip():
                fail("missing shot " + k)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", s["id"]) or s["id"] in ids:
            fail("invalid or duplicate shot ID")
        ids.add(s["id"])
        shot_order.append(s["id"])
    if (
        d["input_mode"] == "original"
        and "".join(s["narration"] for s in shots) != d["original_input"]
    ):
        fail("original narration must preserve exact original text and order")

    settings = d.get("settings")
    if settings is not None:
        if not isinstance(settings, dict):
            fail("settings must be an object")
        provider = settings.get("tts_provider")
        if provider is not None and provider not in ("minimax", "volcengine", "bailian"):
            fail("invalid settings.tts_provider")
        video_provider = settings.get("video_provider")
        if video_provider is not None and video_provider not in ("minimax", "bailian"):
            fail("invalid settings.video_provider")
        gender = settings.get("voice_gender")
        if gender is not None and gender not in ("male", "female"):
            fail("invalid settings.voice_gender")
        voice = settings.get("voice")
        if voice is not None and (not isinstance(voice, str) or not voice.strip()):
            fail("invalid settings.voice")
        if "storyboard_required" in settings and not isinstance(
            settings["storyboard_required"], bool
        ):
            fail("invalid settings.storyboard_required")
        if "generate_audio" in settings and not isinstance(
            settings["generate_audio"], bool
        ):
            fail("invalid settings.generate_audio")
        if settings.get("generate_audio") is True:
            target_seconds = settings.get("target_seconds")
            if type(target_seconds) is not int or target_seconds <= 0:
                fail("generate_audio requires positive integer settings.target_seconds")
            sd = settings.get("sound_design")
            if not isinstance(sd, dict) or not isinstance(sd.get("shots"), list):
                fail("generate_audio requires settings.sound_design.shots")
            cursor = 0
            seen_sd = []
            for row in sd["shots"]:
                if (
                    not isinstance(row, dict)
                    or not isinstance(row.get("id"), str)
                    or not isinstance(row.get("window"), str)
                ):
                    fail("invalid sound_design shot entry")
                if row["id"] in seen_sd:
                    fail("duplicate shot ID in sound_design")
                match = re.fullmatch(r"(\d+)\s*[–-]\s*(\d+)\s*秒", row["window"])
                if not match:
                    fail("invalid sound_design window: " + row["window"])
                start, end = map(int, match.groups())
                if start != cursor or not 4 <= end - start <= 15:
                    fail("sound_design windows must be contiguous and 4–15 seconds")
                seen_sd.append(row["id"])
                cursor = end
            if seen_sd != shot_order or cursor != target_seconds:
                fail("sound_design windows do not match shots or target_seconds")
        char_ref = settings.get("character_reference")
        char_shot_ids = set()
        if char_ref is not None:
            _validate_image_ref(char_ref, "settings.character_reference")
            ref_ids = char_ref.get("shot_ids")
            if (
                not isinstance(ref_ids, list)
                or not ref_ids
                or any(not isinstance(x, str) or x not in ids for x in ref_ids)
                or len(ref_ids) != len(set(ref_ids))
            ):
                fail("invalid settings.character_reference.shot_ids")
            char_shot_ids = set(ref_ids)
    else:
        settings = {}
        char_shot_ids = set()

    storyboard_required = settings.get("storyboard_required") is True
    for s in shots:
        endpoints = []
        for field in ("first_frame", "last_frame"):
            if field in s and s[field] is not None:
                _validate_image_ref(s[field], f"shot {s['id']} {field}")
                endpoints.append(field)
        has_board = False
        if "storyboard" in s and s["storyboard"] is not None:
            _validate_image_ref(s["storyboard"], f"shot {s['id']} storyboard")
            has_board = True
        if endpoints and (has_board or s["id"] in char_shot_ids):
            fail("shot endpoints cannot be combined with storyboard or character_reference: " + s["id"])
        if storyboard_required and not endpoints and not has_board:
            fail("missing storyboard or endpoint image for shot: " + s["id"])


def probe(path):
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def duration(path):
    n = float(probe(path)["format"]["duration"])
    if not math.isfinite(n) or n <= 0:
        fail("invalid duration: " + str(path))
    return n


def decode_pcm(path):
    """把音频解码为统一的 48 kHz 立体声采样流。"""
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-ar",
            str(AUDIO_RATE),
            "-ac",
            str(AUDIO_CHANNELS),
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    if not result.stdout or len(result.stdout) % AUDIO_BYTES_PER_FRAME:
        fail("invalid decoded PCM: " + str(path))
    return result.stdout


def write_pcm_wave(path, pcm):
    with wave.open(str(path), "wb") as f:
        f.setnchannels(AUDIO_CHANNELS)
        f.setsampwidth(2)
        f.setframerate(AUDIO_RATE)
        f.writeframes(pcm)


LOUDNORM_TARGET = "loudnorm=I=-15:TP=-2:LRA=11"
LOUDNORM_MIN_SECONDS = 0.4  # EBU R128 积分窗；更短素材不做第一遍测量。


def _run_audio(cmd):
    """运行音频命令并返回 stderr 文本；loudnorm 的 JSON 报告写在 stderr。"""
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode:
        raise subprocess.CalledProcessError(
            result.returncode, cmd, result.stdout, result.stderr
        )
    return result.stderr.decode("utf-8", "replace")


def loudnorm_report(stderr):
    """从 stderr 末尾解析 loudnorm 的 print_format=json 报告。"""
    start, end = stderr.rfind("{"), stderr.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        data = json.loads(stderr[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def loudnorm_measure(source, source_frames):
    """第一遍测量；静音、极短或异常测量值返回 None，调用方回退单遍。

    返回可直接传给第二遍的 measured_* / offset 参数。
    """
    if source_frames < AUDIO_RATE * LOUDNORM_MIN_SECONDS:
        return None
    stderr = _run_audio(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(source),
            "-af",
            LOUDNORM_TARGET + ":print_format=json",
            "-f",
            "null",
            "-",
        ]
    )
    report = loudnorm_report(stderr)
    if not report:
        return None
    try:
        values = {
            key: float(report[key])
            for key in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
        }
    except (KeyError, TypeError, ValueError):
        return None
    # -inf（静音）、0 或越界的测量值不能可靠地用于两遍线性归一化。
    if not all(math.isfinite(value) for value in values.values()):
        return None
    if (
        values["input_i"] <= -70
        or values["input_i"] >= -0.1
        or values["input_thresh"] >= -0.1
    ):
        return None
    return {
        "measured_I": values["input_i"],
        "measured_TP": values["input_tp"],
        "measured_LRA": values["input_lra"],
        "measured_thresh": values["input_thresh"],
        "offset": values["target_offset"],
    }


def loudnorm_second_pass(measure):
    """第二遍显式带回第一遍测量值；线性不可行时滤镜会自行回退 dynamic。"""
    params = ":".join(
        f"{key}={value:.2f}" for key, value in measure.items()
    )
    return f"{LOUDNORM_TARGET}:{params}:linear=true:print_format=json"


def create_narration(rows, output):
    """归一化拼接后的 PCM；采样数不一致时直接报错，不做裁剪。"""
    source = output.parent / "narration-source.wav"
    parts = []
    for row in rows:
        pcm = decode_pcm(row["audio"])
        frames = len(pcm) // AUDIO_BYTES_PER_FRAME
        if row.get("samples") != frames:
            fail("decoded audio sample count changed: " + row["id"])
        parts.append(pcm)
    source_frames = sum(len(part) // AUDIO_BYTES_PER_FRAME for part in parts)
    write_pcm_wave(source, b"".join(parts))
    measure = loudnorm_measure(source, source_frames)
    loudnorm = loudnorm_second_pass(measure) if measure else LOUDNORM_TARGET + ":print_format=json"
    stderr = _run_audio(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-y",
            "-i",
            str(source),
            "-af",
            loudnorm + ",aresample=48000,asetpts=N/SR/TB",
            "-ar",
            str(AUDIO_RATE),
            "-ac",
            str(AUDIO_CHANNELS),
            "-c:a",
            "pcm_s16le",
            str(output),
        ]
    )
    report = loudnorm_report(stderr) or {}
    mode = report.get("normalization_type")
    if measure and mode and mode != "linear":
        print(f"提示：loudnorm 第二遍回退为 {mode} 模式", file=sys.stderr)
    output_pcm = decode_pcm(output)
    if len(output_pcm) // AUDIO_BYTES_PER_FRAME != source_frames:
        fail("audio processing changed the narration sample count")
    return source_frames


def preview_grid(video, output):
    """best-effort 联系表：均匀抽 6 帧缩放后拼成 1080×1280。"""
    seconds = duration(video)
    rate = min(FPS, 6.0 / seconds)  # 短视频不放大帧率，由 tile 补空位。
    temporary = output.with_name("." + output.stem + ".tmp" + output.suffix)
    try:
        run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(video),
                "-vf",
                f"fps={rate:.6f},scale=360:640,tile=3x2:nb_frames=6:margin=0:padding=0",
                "-frames:v",
                "1",
                str(temporary),
            ]
        )
        os.replace(temporary, output)
    finally:
        if temporary.exists():
            temporary.unlink()
    return output


def fingerprint(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def subtitle_display_text(text):
    """仅在显示时去掉末尾标点，源字幕文本保持不变。"""
    result = text.rstrip()
    while result and unicodedata.category(result[-1]).startswith("P"):
        result = result[:-1].rstrip()
    return result


def ass_time(t):
    cs = round(t * 100)
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02}:{s:02}.{cs:02}"


def run(cmd, cwd=None):
    subprocess.run(
        cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, cwd=cwd
    )


def require_ass_filter():
    local = ROOT / "outputs" / ".tools" / "ffmpeg" / "bin" / "ffmpeg"
    for binary in ("ffmpeg", str(local)):
        if binary != "ffmpeg" and not local.is_file():
            continue
        try:
            result = subprocess.run(
                [binary, "-hide_banner", "-filters"],
                check=True, capture_output=True, text=True,
            )
        except (OSError, subprocess.CalledProcessError):
            continue
        if re.search(r"^\s*[.A-Z|]{2,3}\s+ass\s", result.stdout, re.MULTILINE):
            if binary != "ffmpeg":
                os.environ["PATH"] = str(local.parent) + os.pathsep + os.environ.get("PATH", "")
            return
    fail("FFmpeg 缺少 ASS 字幕滤镜；请安装包含 libass 的 FFmpeg（macOS 可使用 ffmpeg-full），并将其 bin 目录置于 PATH 前面")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("init")
    a.add_argument("task")
    a.add_argument("--draft", required=True)
    a = sub.add_parser("confirm")
    a.add_argument("task")
    a = sub.add_parser("status")
    a.add_argument("task")
    a = sub.add_parser("prepare")
    a.add_argument("task")
    a.add_argument("--assets", required=True)
    a = sub.add_parser("render")
    a.add_argument("task")
    a.add_argument("--font", required=True)
    a.add_argument("--size", type=int, default=56, help="字幕字号，默认 56")
    a.add_argument("--outline", type=int, default=4, help="字幕描边宽度，默认 4")
    a.add_argument("--margin-v", type=int, default=240, help="字幕底部边距，默认 240")
    a = sub.add_parser("review", help="为最新成片生成交互式 Review 页面")
    a.add_argument("task")
    args = parser.parse_args()
    p = task_path(args.task)
    manifest_path = p / "manifest.json"
    if args.cmd == "status":
        print(json.dumps(read(manifest_path), ensure_ascii=False, indent=2))
        return
    with lock(p):
        m = (
            read(manifest_path)
            if manifest_path.exists()
            else {"task_id": args.task, "state": "待确认", "latest_success": None}
        )
        if args.cmd == "review":
            from review import build_review
            latest = m.get("latest_success") or {}
            version = latest.get("version")
            if not isinstance(version, int) or version < 1:
                fail("没有可预览的成功成片")
            snapshot = p / "versions" / str(version) / "prepared.json"
            legacy = not snapshot.is_file()
            if legacy:
                snapshot = p / "prepared.json"
                if not snapshot.is_file() or read(snapshot).get("confirmed_revision") != latest.get("confirmed_revision"):
                    fail("历史成片缺少对应的时间轴快照，无法可靠生成预览")
                print("警告：历史版本缺少渲染快照，当前时间轴可能与成片不一致。", file=sys.stderr)
            page = build_review(p, version, read(snapshot), duration, probe, ROOT, legacy)
            print(json.dumps({"review": str(page), "legacy_timeline": legacy}, ensure_ascii=False))
            return
        elif args.cmd == "init":
            d = read(args.draft)
            previous = p / "draft.json"
            if not previous.exists():
                default_new_video_audio(d)
                settings = d.get("settings")
                if isinstance(settings, dict) and settings.get("tts_provider", "minimax") == "minimax":
                    settings.setdefault("voice", "Chinese_radient_storyteller_nv1")
            elif (read(previous).get("settings") or {}).get("generate_audio") is True:
                default_new_video_audio(d)
            validate_draft(d)
            if (p / "draft.json").exists() and d["revision"] <= read(p / "draft.json")[
                "revision"
            ]:
                fail("draft revision must increase")
            atomic(p / "draft.json", d)
            m["state"] = "待确认"
            m["draft_revision"] = d["revision"]
            atomic(manifest_path, m)
        elif args.cmd == "confirm":
            d = read(p / "draft.json")
            validate_draft(d)
            target = p / "confirmed" / f"{d['revision']}.json"
            if target.exists():
                fail("confirmation revision already exists")
            atomic(target, d)
            m.update(state="已确认", confirmed_revision=d["revision"])
            m.pop("prepared", None)
            atomic(manifest_path, m)
        elif args.cmd == "prepare":
            if m.get("state") == "待确认" or not m.get("confirmed_revision"):
                fail("confirm current draft first")
            d = read(p / "confirmed" / f"{m['confirmed_revision']}.json")
            assets = read(args.assets)
            items = assets.get("shots", [])
            if [x.get("id") for x in items] != [x["id"] for x in d["shots"]]:
                fail("asset shot IDs or order do not match confirmation")
            total_samples = 0
            rows = []
            for s, x in zip(d["shots"], items):
                audio = resolve_workspace_file(x.get("audio"), f"audio for {s['id']}")
                samples = len(decode_pcm(audio)) // AUDIO_BYTES_PER_FRAME
                dur = samples / AUDIO_RATE
                total = total_samples / AUDIO_RATE
                clips = [
                    str(resolve_workspace_file(c, f"clip for {s['id']}"))
                    for c in x.get("clips", [])
                ]
                if not clips:
                    fail("missing clips for " + s["id"])
                if sum(duration(c) for c in clips) + 1 / FPS + 0.001 < dur:
                    fail("clips do not cover " + s["id"])
                cues = x.get("cues", [])
                if "".join(c.get("text", "") for c in cues) != s["narration"]:
                    fail("cue text differs from confirmed narration: " + s["id"])
                last = 0.0
                for c in cues:
                    start = float(c["start"])
                    end = float(c["end"])
                    if not (
                        math.isfinite(start)
                        and math.isfinite(end)
                        and last <= start < end <= dur + 0.001
                    ):
                        fail("invalid cue boundaries: " + s["id"])
                    lines = c["text"].split("\n")
                    if len(lines) > 2 or (
                        len(lines) == 2 and any(len(line) > 22 for line in lines)
                    ) or (len(lines) == 1 and len(lines[0]) > 28):
                        fail("cue too long; split before confirmation")
                    last = end
                rows.append(
                    {
                        "id": s["id"],
                        "audio": str(audio),
                        "audio_sha256": fingerprint(audio),
                        "clips": clips,
                        "clip_sha256": [fingerprint(c) for c in clips],
                        "start": total,
                        "duration": dur,
                        "start_frame": round(total_samples * FPS / AUDIO_RATE),
                        "end_frame": round(
                            (total_samples + samples) * FPS / AUDIO_RATE
                        ),
                        "samples": samples,
                        "cues": cues,
                    }
                )
                total_samples += samples
            total = total_samples / AUDIO_RATE
            data = {
                "confirmed_revision": m["confirmed_revision"],
                "duration": total,
                "shots": rows,
            }
            atomic(p / "prepared.json", data)
            m.update(
                state="素材已准备", prepared="prepared.json", duration_seconds=total
            )
            atomic(manifest_path, m)
        elif args.cmd == "render":
            if m.get("state") == "待确认" or not m.get("prepared"):
                fail("prepare confirmed assets first")
            require_ass_filter()
            data = read(p / m["prepared"])
            if data["confirmed_revision"] != m["confirmed_revision"]:
                fail("prepared confirmation mismatch")
            for row in data["shots"]:
                for path, digest in [(row["audio"], row["audio_sha256"])] + list(
                    zip(row["clips"], row["clip_sha256"])
                ):
                    if fingerprint(path) != digest:
                        fail("asset changed; prepare again: " + path)
            version = 1
            while (p / "versions" / str(version)).exists():
                version += 1
            out = p / "versions" / str(version)
            out.mkdir(parents=True)
            atomic(out / "prepared.json", data)
            font = args.font
            if any(c in font for c in ",\n\r"):
                fail("invalid font")
            if not (1 <= args.size <= 500 and 0 <= args.outline <= 50 and 0 <= args.margin_v <= 1000):
                fail("invalid subtitle style")
            header = "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            header += f"Style: Default,{font},{args.size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,{args.outline},0,2,96,96,{args.margin_v},1\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            for row in data["shots"]:
                for c in row["cues"]:
                    text = (
                        subtitle_display_text(c["text"])
                        .replace("\\", "\\\\")
                        .replace("{", "\\{")
                        .replace("}", "\\}")
                        .replace("\n", "\\N")
                    )
                    header += f"Dialogue: 0,{ass_time(row['start']+c['start'])},{ass_time(row['start']+c['end'])},Default,,0,0,0,,{text}\n"
            (out / "subtitles.ass").write_text(header, encoding="utf-8")
            # 拼接前把每个视频片段统一为固定帧数。
            narration = out / "narration-normalized.wav"
            sample_count = create_narration(data["shots"], narration)
            if abs(sample_count / AUDIO_RATE - data["duration"]) > 1 / AUDIO_RATE:
                fail("audio timeline and samples disagree")
            pieces = []
            for row in data["shots"]:
                remaining = row["end_frame"] - row["start_frame"]
                for clip in row["clips"]:
                    frames = min(remaining, round(duration(clip) * FPS))
                    if frames <= 0:
                        continue
                    piece = out / f"piece-{len(pieces):03}.mp4"
                    run(
                        [
                            "ffmpeg",
                            "-v",
                            "error",
                            "-y",
                            "-i",
                            clip,
                            "-vf",
                            "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30",
                            "-frames:v",
                            str(frames),
                            "-an",
                            "-c:v",
                            "libx264",
                            "-preset",
                            "veryfast",
                            "-profile:v",
                            "high",
                            "-level:v",
                            "4.0",
                            "-pix_fmt",
                            "yuv420p",
                            "-maxrate",
                            "12M",
                            "-bufsize",
                            "24M",
                            str(piece),
                        ]
                    )
                    pieces.append(piece)
                    remaining -= frames
                    if remaining <= 0:
                        break
                if remaining:
                    fail("quantized clips cannot cover shot " + row["id"])
            listing = out / "concat.txt"
            listing.write_text(
                "".join(
                    "file '" + str(x).replace("'", "'\\''") + "'\n" for x in pieces
                ),
                encoding="utf-8",
            )
            joined = out / "joined.mp4"
            run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(listing),
                    "-c",
                    "copy",
                    str(joined),
                ]
            )
            # 在输出目录内用相对文件名引用字幕，避免工作区路径特殊字符干扰 FFmpeg 滤镜解析。
            temp = out / "final.tmp.mp4"
            try:
                run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-y",
                        "-i",
                        str(joined.resolve()),
                        "-i",
                        str(narration.resolve()),
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-vf",
                        "ass=subtitles.ass",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-profile:v",
                        "high",
                        "-level:v",
                        "4.0",
                        "-pix_fmt",
                        "yuv420p",
                        "-maxrate",
                        "12M",
                        "-bufsize",
                        "24M",
                        "-c:a",
                        "aac",
                        "-ar",
                        "48000",
                        "-ac",
                        "2",
                        "-b:a",
                        "128k",
                        "-movflags",
                        "+faststart",
                        str(temp.resolve()),
                    ],
                    cwd=out,
                )
                info = probe(temp)
                video = next(
                    (s for s in info["streams"] if s["codec_type"] == "video"), None
                )
                audio = next(
                    (s for s in info["streams"] if s["codec_type"] == "audio"), None
                )
                if not video or not audio:
                    fail("output missing video or audio stream")
                if (
                    video["codec_name"],
                    video["width"],
                    video["height"],
                    video["pix_fmt"],
                    video["r_frame_rate"],
                    audio["codec_name"],
                    audio["sample_rate"],
                    audio["channels"],
                ) != ("h264", 1080, 1920, "yuv420p", "30/1", "aac", "48000", 2):
                    fail("output format validation failed")
                if (
                    abs(float(info["format"]["duration"]) - data["duration"])
                    > 1 / FPS + 0.001
                ):
                    fail("output duration mismatch")
                if abs(float(audio["duration"]) - data["duration"]) > 1 / FPS + 0.001:
                    fail("output audio duration mismatch")
                if abs(float(video["duration"]) - data["duration"]) > 1 / FPS + 0.001:
                    fail("output video duration mismatch")
                run(["ffmpeg", "-v", "error", "-i", str(temp), "-f", "null", "-"])
                meter = subprocess.run(
                    [
                        "ffmpeg",
                        "-hide_banner",
                        "-nostats",
                        "-i",
                        str(temp),
                        "-filter_complex",
                        "ebur128=peak=true",
                        "-f",
                        "null",
                        "-",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    check=True,
                    text=True,
                ).stderr
                summary = meter.rsplit("Summary:", 1)[-1]
                loud = re.search(r"Integrated loudness:\s*I:\s*([-+\d.]+) LUFS", summary)
                peak = re.search(r"True peak:\s*Peak:\s*([-+\d.]+) dBFS", summary)
                if (
                    not loud
                    or not peak
                    or not (-16 <= float(loud.group(1)) <= -14)
                    or float(peak.group(1)) > -1
                ):
                    fail("output loudness or true peak validation failed")
                os.replace(temp, out / "final.mp4")
            finally:
                if temp.exists():
                    temp.unlink()
            m.update(
                state="完成",
                latest_success={
                    "version": version,
                    "path": str(out / "final.mp4"),
                    "confirmed_revision": m["confirmed_revision"],
                },
            )
            atomic(manifest_path, m)
            # 联系表仅用于视觉抽检；失败只记录警告，不影响已成功的母版。
            try:
                preview_grid(out / "final.mp4", out / "preview-grid.png")
            except Exception as e:  # noqa: BLE001 - best effort, must not fail render
                print("警告：联系表生成失败：" + str(e), file=sys.stderr)
            try:
                from review import build_review
                page = build_review(p, version, data, duration, probe, ROOT)
                print("Review: " + str(page), file=sys.stderr)
            except Exception as e:  # noqa: BLE001 - review is optional
                print("警告：Review 页面生成失败：" + str(e), file=sys.stderr)
        print(json.dumps(m, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, StopIteration, subprocess.CalledProcessError) as e:
        message = (
            e.stderr.decode(errors="replace")[-1500:]
            if isinstance(e, subprocess.CalledProcessError)
            and isinstance(e.stderr, bytes)
            else str(e)
        )
        print("错误：" + message, file=sys.stderr)
        sys.exit(1)
