#!/usr/bin/env python3
"""在任务锁与保守预算预留的保护下发起 MiniMax 请求。"""

import argparse
import base64
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import bailian
import volcengine
from config import (
    load_bailian_config,
    load_config,
    load_minimax_base,
    load_volcengine_config,
)
from dove import (
    AUDIO_BYTES_PER_FRAME,
    AUDIO_RATE,
    atomic,
    decode_pcm,
    duration,
    fingerprint,
    lock,
    probe,
    read,
    task_path,
)
from ledger import BudgetError, initialize, reconcile, reserve, update
from timeline import AlignmentError, map_cues, plan_segments

ROOT = Path.cwd()
BATCH = ROOT / "outputs" / "batches" / "mvp-pilot-cn"
RATES = {"tts_character": 200, "h3_lite_second": 260000, "h3_second": 500000}
TASK_LIMIT = 35000000
BATCH_LIMIT = 280000000
MAX_DOWNLOAD = 200 * 1024 * 1024
EXTRA_ALLOWED_PUNCT = set("“”‘’—–…·〈〉《》「」『』【】〔〕")


class Stop(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise Stop("下载跳转不是有效的 HTTPS 地址")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def binary_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        d = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(d)
        finally:
            os.close(d)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def request(config, method, route, body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(
        config["base"] + route,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + config["key"],
            "Content-Type": "application/json",
        },
    )
    # 绝不打印异常文本：其中可能包含请求细节。
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=90) as r:
            return json.load(r)
    except urllib.error.HTTPError as error:
        raise Stop(f"接口返回 HTTP {error.code}；结果无法确认，保留预留并暂停，不得自动重试") from None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        raise Stop("网络请求失败或响应无法确认；保留预留并暂停，不得自动重试") from None


def download(url):
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise Stop("服务返回的下载地址不是有效的 HTTPS 地址")
    try:
        with urllib.request.build_opener(HttpsOnlyRedirect()).open(
            url, timeout=90
        ) as r:
            if urllib.parse.urlsplit(r.geturl()).scheme != "https":
                raise Stop("下载跳转不是 HTTPS")
            data = r.read(MAX_DOWNLOAD + 1)
    except Stop:
        raise
    except (urllib.error.URLError, TimeoutError, OSError):
        raise Stop("素材下载失败；保留已有结果，稍后可重新下载") from None
    if len(data) > MAX_DOWNLOAD:
        raise Stop("下载文件超过 200 MB 上限")
    return data


def setup(config):
    if config["base"] != "https://api.minimax.cn":
        raise Stop("此试跑账本仅支持国内站，国际站须另建价格快照")
    if not (BATCH / "ledger.json").exists():
        try:
            initialize(BATCH, config["base"], "CNY", BATCH_LIMIT, RATES)
        except BudgetError:
            if not (BATCH / "ledger.json").exists():
                raise
    b = read(BATCH / "ledger.json")
    if (b["site"], b["rates"], b["limit"]) != (config["base"], RATES, BATCH_LIMIT):
        raise Stop("批次价格或站点与快照不符")


def confirmed(p):
    m = read(p / "manifest.json")
    if m.get("state") == "待确认" or not m.get("confirmed_revision"):
        raise Stop("请先确认当前分镜")
    return m, read(p / "confirmed" / f"{m['confirmed_revision']}.json")


def ensure_settings(p, cfg):
    m, d = confirmed(p)
    path = p / "confirmed" / f"{m['confirmed_revision']}.settings.json"
    existing = read(path) if path.exists() else {}
    settings = {
        "revision": m["confirmed_revision"],
        "site": cfg["base"],
        "currency": "CNY",
        "model_tts": "speech-2.8-turbo",
        "voice": "male-qn-qingse",
        "speed": 1,
        "video_model": "MiniMax-H3-Lite",
        "resolution": "768P",
        "ratio": "9:16",
        "rate_snapshot": RATES,
        "task_limit_millionths": TASK_LIMIT,
        "batch_limit_millionths": BATCH_LIMIT,
    }
    selected = d.get("settings", {}).get("tts_provider", "minimax")
    if selected == "volcengine":
        settings.update(
            tts_provider="volcengine",
            model_tts="doubao-seed-tts-2.0",
            voice=volcengine.choose_speaker(d.get("settings", {}), existing),
            tts_max_cny_per_character_millionths=300,
            tts_afp_per_10000_characters=1350,
        )
    elif selected == "bailian":
        try:
            model = bailian.choose_model(d.get("settings", {}), existing)
            voice = bailian.choose_voice(d.get("settings", {}), existing)
        except bailian.BailianError as exc:
            raise Stop(str(exc)) from None
        settings.update(
            tts_provider="bailian",
            model_tts=model,
            voice=voice,
            tts_rate_millionths_per_char=bailian.TTS_RATE,
        )
    elif selected != "minimax":
        raise Stop("不支持的音频服务商")
    else:
        voice = d.get("settings", {}).get("voice", "male-qn-qingse")
        if not isinstance(voice, str) or not voice.strip():
            raise Stop("MiniMax 音色 ID 无效")
        settings["voice"] = voice
    video_provider = d.get("settings", {}).get("video_provider", "minimax")
    if video_provider not in ("minimax", "bailian"):
        raise Stop("不支持的视频服务商")
    if video_provider == "bailian":
        settings.update(
            video_provider="bailian",
            video_model="wan2.7",
            resolution="720P",
            video_rate_millionths_per_second=bailian.VIDEO_RATE,
        )
    if path.exists():
        if read(path) != settings:
            raise Stop("确认版本生成设置不一致")
    else:
        atomic(path, settings)


def attempt_for(p, kind, object_id):
    if not (p / "budget.json").exists():
        return None
    matches = [
        a
        for a in read(p / "budget.json")["attempts"].values()
        if a["kind"] == kind and a["object_id"] == object_id
    ]
    return max(matches, key=lambda a: (a["created_at"], a["id"])) if matches else None


def attempt_id_for(p, kind, object_id):
    """返回已存在的尝试 ID；缺失时直接停止，避免后续按空值继续。"""
    a = attempt_for(p, kind, object_id)
    if not a:
        raise Stop(
            ("请先生成配音：" if kind == "tts" else "请先生成视频片段：") + object_id
        )
    return a["id"]


def digest(payload):
    return hashlib.sha256(
        json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def status(p, state, **kwargs):
    m = read(p / "manifest.json")
    m.update(state=state, **kwargs)
    atomic(p / "manifest.json", m)


def cleanup_attempt(p, aid, current_step, fallback_state):
    """尝试把失败请求标记为未知或暂停；清理失败不得掩盖原始异常。"""
    try:
        item = read(p / "budget.json")["attempts"][aid]
        if item["state"] == "reserved":
            update(p, BATCH, aid, state="unknown")
            status(p, "结果未知", current_step=current_step)
        elif fallback_state:
            status(p, fallback_state, current_step=current_step)
    except Exception:  # noqa: BLE001, S110
        # 清理只是尽力而为，静默失败以保留最初的异常。
        pass


def tts(p, shot_id, cfg, retry_unknown=False):
    m, d = confirmed(p)
    shot = next((s for s in d["shots"] if s["id"] == shot_id), None)
    if not shot:
        raise Stop("分镜 ID 不存在")
    selected = d.get("settings", {}).get("tts_provider", "minimax")
    if selected == "volcengine":
        return volcengine_tts(p, shot, m, d)
    if selected == "bailian":
        return bailian_tts(p, shot, m, d, retry_unknown)
    if selected != "minimax":
        raise Stop("不支持的音频服务商")
    snapshot = p / "confirmed" / f"{m['confirmed_revision']}.settings.json"
    voice = read(snapshot)["voice"] if snapshot.exists() else d.get("settings", {}).get("voice", "male-qn-qingse")
    if not isinstance(voice, str) or not voice.strip():
        raise Stop("MiniMax 音色 ID 无效")
    body = {
        "model": "speech-2.8-turbo",
        "text": shot["narration"],
        "stream": False,
        "voice_setting": {
            "voice_id": voice,
            "speed": 1,
            "vol": 1,
            "pitch": 0,
        },
        "audio_setting": {
            "sample_rate": 32000,
            "bitrate": 128000,
            "format": "mp3",
            "channel": 1,
        },
        "subtitle_enable": True,
        "subtitle_type": "word",
        "output_format": "hex",
        "language_boost": "Chinese",
    }
    # MiniMax speech-2.8 系列支持情绪参数；仅当分镜显式给出 emotion 时提交。
    emotion = shot.get("emotion")
    if emotion is not None:
        if emotion not in {
            "happy", "sad", "angry", "fearful", "disgusted",
            "surprised", "calm", "fluent",
        }:
            raise Stop("MiniMax 情绪参数无效：" + str(emotion))
        body["voice_setting"]["emotion"] = emotion
    old = attempt_for(p, "tts", shot_id)
    if old:
        if not retry_unknown or old['state'] != 'unknown':
            raise Stop(f"该配音已有尝试 {old['id']}（{old['state']}）；禁止重复付费提交")
        path = p / "unknown-retry-authorization.json"
        authorization = read(path) if path.exists() else {"attempt_ids": []}
        if old['id'] not in authorization['attempt_ids']:
            authorization['attempt_ids'].append(old['id'])
            atomic(path, authorization)
    # 本稿仅含中文与常见标点，按 UTF-8 字节数乘二作为保守计费上界。
    if any(
        not (
            ord(c) < 128
            or "\u3000" <= c <= "\u303f"
            or "\u4e00" <= c <= "\u9fff"
            or "\uff00" <= c <= "\uffef"
            or c in EXTRA_ALLOWED_PUNCT
        )
        for c in shot["narration"]
    ):
        raise Stop("文本包含未验证计费上界的字符")
    ceiling = (
        max(1, len(shot["narration"].encode("utf-8")) * 2) * RATES["tts_character"]
    )
    aid = reserve(
        p,
        BATCH,
        TASK_LIMIT,
        "tts",
        shot_id,
        digest(body),
        ceiling,
        m["confirmed_revision"],
        retry_of=old['id'] if old else None,
    )
    status(p, "生成中", current_step=f"TTS {shot_id}", attempt_id=aid)
    try:
        response = request(cfg, "POST", "/v1/t2a_v2", body)
        data = response.get("data") or {}
        info = response.get("extra_info") or {}
        code = (response.get("base_resp") or {}).get("status_code")
        if code != 0 or not isinstance(data.get("audio"), str):
            raise Stop(f"TTS 未取得可确认结果（状态码 {code}）")
        audio = bytes.fromhex(data["audio"])
        usage = info.get("usage_characters")
        if (
            type(usage) is not int
            or usage <= 0
            or usage * RATES["tts_character"] > ceiling
        ):
            raise Stop("TTS 用量无法核对，保留预留")
        if not audio:
            raise Stop("TTS 音频为空，保留预留")
        subtitle = data.get("subtitle_file") or response.get("subtitle_file")
        binary_atomic(p / "audio" / f"{aid}.mp3", audio)
        meta = {
            "attempt_id": aid,
            "shot_id": shot_id,
            "audio": str(p / "audio" / f"{aid}.mp3"),
            "subtitle_url": subtitle,
            "trace_id": response.get("trace_id"),
            "usage_characters": usage,
        }
        atomic(p / "audio" / f"{aid}.json", meta)
        update(p, BATCH, aid, state="settled", actual=usage * RATES["tts_character"])
        if subtitle:
            sub = download(subtitle)
            binary_atomic(p / "audio" / f"{aid}.subtitle", sub)
        status(p, "生成中", current_step=f"TTS {shot_id} 完成")
        print(
            json.dumps(
                {
                    "attempt": aid,
                    "shot": shot_id,
                    "duration": duration(meta["audio"]),
                    "subtitle_saved": bool(subtitle),
                },
                ensure_ascii=False,
            )
        )
    except Exception:
        cleanup_attempt(p, aid, f"TTS {shot_id}", "暂停")
        raise


def volcengine_tts(p, shot, manifest, draft):
    cfg = load_volcengine_config(ROOT)
    snapshot = p / "confirmed" / f"{manifest['confirmed_revision']}.settings.json"
    frozen = read(snapshot) if snapshot.exists() else {}
    speaker = volcengine.choose_speaker(draft.get("settings", {}), frozen)
    body = volcengine.payload(shot["narration"], speaker, voice_direction=shot.get("voice_direction"))
    old = attempt_for(p, "tts", shot["id"])
    if old:
        path = p / "revoice-authorization.json"
        permission = read(path) if path.exists() else {}
        if (
            permission.get("revision") != manifest["confirmed_revision"]
            or shot["id"] not in permission.get("shot_ids", [])
            or old["revision"] == manifest["confirmed_revision"]
            or old["state"] not in ("settled", "completed_unsettled")
        ):
            raise Stop(f"该配音已有尝试 {old['id']}（{old['state']}）；禁止重复提交")
    # 把所有 UTF-8 字节都当作计费字符，并预留文档给出的
    # 超额后付费上界。实际现金与 AFP 的对应关系仍未确定。
    ceiling = max(1, len(shot["narration"].encode("utf-8"))) * 300
    aid = reserve(
        p,
        BATCH,
        TASK_LIMIT,
        "tts",
        shot["id"],
        digest(body),
        ceiling,
        manifest["confirmed_revision"],
    )
    status(p, "生成中", current_step=f"火山配音 {shot['id']}", attempt_id=aid)
    try:
        audio, rows, usage, logid = volcengine.synthesize(cfg, body, aid)
        audio_path = p / "audio" / f"{aid}.mp3"
        binary_atomic(audio_path, audio)
        # 按 timeline.py 使用的格式原样保存返回的词级时间戳。
        atomic(p / "audio" / f"{aid}.subtitle", rows)
        atomic(
            p / "audio" / f"{aid}.json",
            {
                "attempt_id": aid,
                "shot_id": shot["id"],
                "provider": "volcengine_agent_plan",
                "audio": str(audio_path),
                "log_id": logid,
                "usage": usage,
                "estimated_afp_upper": len(shot["narration"].encode("utf-8")) * 0.135,
                "cash_reservation_millionths": ceiling,
            },
        )
        duration(audio_path)
        update(p, BATCH, aid, state="completed_unsettled")
        status(p, "生成中", current_step=f"火山配音 {shot['id']} 完成（待账单核对）")
        print(
            json.dumps(
                {
                    "attempt": aid,
                    "shot": shot["id"],
                    "duration": duration(audio_path),
                    "usage": usage,
                    "log_id": logid,
                    "reservation_cny": ceiling / 1000000,
                },
                ensure_ascii=False,
            )
        )
    except Exception:
        cleanup_attempt(p, aid, f"火山配音 {shot['id']}", "结果未知")
        raise


def bailian_tts(p, shot, manifest, draft, retry_unknown=False):
    cfg = load_bailian_config(ROOT)
    snapshot = p / "confirmed" / f"{manifest['confirmed_revision']}.settings.json"
    frozen = read(snapshot) if snapshot.exists() else {}
    try:
        model = bailian.choose_model(draft.get("settings", {}), frozen)
        voice = bailian.choose_voice(draft.get("settings", {}), frozen)
        body = bailian.tts_payload(
            shot["narration"], voice, model, instruction=shot.get("voice_direction")
        )
    except bailian.BailianError as exc:
        raise Stop(str(exc)) from None
    old = attempt_for(p, "tts", shot["id"])
    if old:
        if not retry_unknown or old["state"] != "unknown":
            raise Stop(f"该配音已有尝试 {old['id']}（{old['state']}）；禁止重复付费提交")
        path = p / "unknown-retry-authorization.json"
        authorization = read(path) if path.exists() else {"attempt_ids": []}
        if old["id"] not in authorization["attempt_ids"]:
            authorization["attempt_ids"].append(old["id"])
            atomic(path, authorization)
    # 每个汉字最多计 2 个计费字符，其余最多 1 个；按每字符上限预留。
    ceiling = max(1, 2 * len(shot["narration"])) * bailian.TTS_RATE
    aid = reserve(
        p,
        BATCH,
        TASK_LIMIT,
        "tts",
        shot["id"],
        digest(body),
        ceiling,
        manifest["confirmed_revision"],
        retry_of=old["id"] if old else None,
    )
    status(p, "生成中", current_step=f"百炼配音 {shot['id']}", attempt_id=aid)
    try:
        audio, rows, usage, request_id = bailian.synthesize(cfg, body)
        if (
            type(usage) is not int
            or usage <= 0
            or usage * bailian.TTS_RATE > ceiling
        ):
            raise Stop("配音用量无法核对，保留预留")
        if not audio:
            raise Stop("配音音频为空，保留预留")
        audio_path = p / "audio" / f"{aid}.mp3"
        binary_atomic(audio_path, audio)
        atomic(p / "audio" / f"{aid}.subtitle", rows)
        atomic(
            p / "audio" / f"{aid}.json",
            {
                "attempt_id": aid,
                "shot_id": shot["id"],
                "provider": "bailian_tts",
                "model": model,
                "voice": voice,
                "audio": str(audio_path),
                "request_id": request_id,
                "usage_characters": usage,
            },
        )
        length = duration(audio_path)
        update(p, BATCH, aid, state="settled", actual=usage * bailian.TTS_RATE)
        status(p, "生成中", current_step=f"百炼配音 {shot['id']} 完成")
        print(
            json.dumps(
                {
                    "attempt": aid,
                    "shot": shot["id"],
                    "duration": length,
                    "usage_characters": usage,
                    "request_id": request_id,
                },
                ensure_ascii=False,
            )
        )
    except Exception:
        cleanup_attempt(p, aid, f"百炼配音 {shot['id']}", "暂停")
        raise


def recover_tts(p, shot_id):
    confirmed(p)
    a = attempt_for(p, "tts", shot_id)
    if not a:
        raise Stop("未找到该分镜配音尝试")
    meta_path = p / "audio" / f"{a['id']}.json"
    audio_path = p / "audio" / f"{a['id']}.mp3"
    if not meta_path.exists() or not audio_path.exists():
        raise Stop("没有可核验的同步配音响应，继续保留预留，禁止自动重试")
    meta = read(meta_path)
    if meta.get("attempt_id") != a["id"] or meta.get("shot_id") != shot_id:
        raise Stop("配音元数据与尝试不匹配")
    if meta.get("provider") == "volcengine_agent_plan":
        if not (p / "audio" / f"{a['id']}.subtitle").exists():
            raise Stop("时间戳素材缺失，保留预留")
        duration(audio_path)
        if a["state"] in ("reserved", "unknown"):
            update(p, BATCH, a["id"], state="completed_unsettled")
        elif a["state"] not in ("settled", "completed_unsettled"):
            raise Stop("配音尝试状态不支持恢复")
        status(p, "生成中", current_step=f"已恢复火山配音 {shot_id}")
        return
    if meta.get("provider") == "bailian_tts":
        if not (p / "audio" / f"{a['id']}.subtitle").exists():
            raise Stop("时间戳素材缺失，保留预留")
        usage = meta.get("usage_characters")
        if (
            type(usage) is not int
            or usage <= 0
            or usage * bailian.TTS_RATE > a["reserved"]
        ):
            raise Stop("配音用量不可核验")
        duration(audio_path)
        if a["state"] in ("reserved", "unknown"):
            update(
                p, BATCH, a["id"], state="settled", actual=usage * bailian.TTS_RATE
            )
        elif a["state"] != "settled":
            raise Stop("配音尝试状态不支持恢复")
        status(p, "生成中", current_step=f"已恢复百炼配音 {shot_id}")
        print(
            json.dumps(
                {"shot": shot_id, "attempt": a["id"], "subtitle_saved": True},
                ensure_ascii=False,
            )
        )
        return
    usage = meta.get("usage_characters")
    if (
        type(usage) is not int
        or usage <= 0
        or usage * RATES["tts_character"] > a["reserved"]
    ):
        raise Stop("配音用量不可核验")
    duration(audio_path)
    if a["state"] in ("reserved", "unknown"):
        update(
            p, BATCH, a["id"], state="settled", actual=usage * RATES["tts_character"]
        )
    elif a["state"] != "settled":
        raise Stop("配音尝试状态不支持恢复")
    subtitle_path = p / "audio" / f"{a['id']}.subtitle"
    if not subtitle_path.exists():
        if not meta.get("subtitle_url"):
            raise Stop("未保存字幕地址，需人工处理")
        sub = download(meta["subtitle_url"])
        binary_atomic(subtitle_path, sub)
    status(p, "生成中", current_step=f"已恢复配音 {shot_id}")
    print(
        json.dumps(
            {"shot": shot_id, "attempt": a["id"], "subtitle_saved": True},
            ensure_ascii=False,
        )
    )


def audio_total(p, d):
    total = 0
    for s in d["shots"]:
        a = attempt_for(p, "tts", s["id"])
        if not a or a["state"] not in ("settled", "completed_unsettled"):
            raise Stop("请先完成全部分镜配音")
        file = p / "audio" / f"{a['id']}.mp3"
        if not file.exists():
            raise Stop("配音素材缺失")
        total += duration(file)
    return total


def sound_windows(draft):
    settings = draft.get("settings")
    if settings is None:
        return {}
    if not isinstance(settings, dict):
        raise Stop("草稿 settings 格式无效")
    if settings.get("generate_audio") is not True:
        return {}
    sd = settings.get("sound_design")
    if not isinstance(sd, dict) or not isinstance(sd.get("shots"), list):
        raise Stop("原生音效需要 settings.sound_design.shots")
    target_seconds = settings.get("target_seconds")
    if type(target_seconds) is not int or target_seconds <= 0:
        raise Stop("原生音效需要正整数 target_seconds")
    windows = {}
    cursor = 0
    for row in sd["shots"]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("id"), str)
            or not isinstance(row.get("window"), str)
        ):
            raise Stop("原生音效分镜时间窗格式无效")
        sid = row["id"]
        if sid in windows:
            raise Stop("声音时间窗包含重复分镜 ID：" + sid)
        match = re.fullmatch(r"(\d+)\s*[–-]\s*(\d+)\s*秒", row["window"])
        if not match:
            raise Stop("原生音效分镜需要整数秒时间窗")
        start, end = map(int, match.groups())
        if start != cursor or not 4 <= end - start <= 15:
            raise Stop("原生音效分镜时间窗须连续且每镜为 4–15 秒")
        windows[sid] = end - start
        cursor = end
    if list(windows) != [s["id"] for s in draft["shots"]] or cursor != target_seconds:
        raise Stop("声音时间窗与分镜或目标时长不符")
    return windows


def read_voice_assets(path, draft, windows):
    assets = read(path)
    if not windows or assets.get("revision") != draft["revision"]:
        raise Stop("分轨人声须对应当前已确认的原生音效时间窗")
    rows = assets["shots"]
    if [row["id"] for row in rows] != list(windows):
        raise Stop("分轨人声与确认分镜的顺序不符")
    for row, shot in zip(rows, draft["shots"], strict=True):
        audio = Path(row["audio"])
        length = duration(audio)
        if not 0 < length <= windows[shot["id"]]:
            raise Stop("分轨人声时长超出已确认窗口：" + shot["id"])
        cues = row["cues"]
        if "".join(cue["text"] for cue in cues) != shot["narration"]:
            raise Stop("分轨人声字幕与确认原文不符：" + shot["id"])
        previous_end = 0.0
        for cue in cues:
            start, end = cue["start"], cue["end"]
            if not previous_end <= start < end <= length:
                raise Stop("分轨人声字幕时间无效：" + shot["id"])
            previous_end = end
    return {row["id"]: row for row in rows}


def build_plan(p, voice_assets=None):
    m, d = confirmed(p)
    windows = sound_windows(d)
    # 始终先校验全部分镜配音已完成，避免原生音效模式下短路跳过状态检查。
    external = read_voice_assets(voice_assets, d, windows) if voice_assets else {}
    narration_total = 0 if external else audio_total(p, d)
    total = sum(windows.values()) if windows else narration_total
    shots = []
    for shot in d["shots"]:
        if external:
            row = external[shot["id"]]
            audio, cues = row["audio"], row["cues"]
        else:
            aid = attempt_id_for(p, "tts", shot["id"])
            audio = p / "audio" / f"{aid}.mp3"
            subtitle = p / "audio" / f"{aid}.subtitle"
            if not subtitle.exists():
                raise Stop("缺少时间戳文件：" + shot["id"])
            try:
                cues = map_cues(shot["narration"], read(subtitle), duration(audio))
            except (AlignmentError, ValueError, KeyError, TypeError) as exc:
                raise Stop(f"字幕需人工核对 {shot['id']}: {exc}") from None
        if windows:
            length = windows[shot["id"]]
            if duration(audio) > length:
                raise Stop("旁白超过已确认声音时间窗：" + shot["id"])
            parts = [{"start": 0, "end": length, "seconds": length}]
        else:
            parts = plan_segments(duration(audio), cues)
        for i, part in enumerate(parts, 1):
            part["id"] = f"{shot['id']}-{i}"
        shots.append(
            {
                "id": shot["id"],
                "audio": str(audio),
                "audio_sha256": fingerprint(audio),
                "cues": cues,
                "parts": parts,
            }
        )
    plan = {
        "revision": m["confirmed_revision"],
        "total_duration": total,
        "shots": shots,
    }
    if external:
        plan["external_voice_assets"] = True
    path = p / "video-plan.json"
    if path.exists() and (p / "budget.json").exists() and any(
        a["kind"] == "video" for a in read(p / "budget.json")["attempts"].values()
    ):
        old = read(path)
        if (
            old["shots"] != plan["shots"]
            or old["total_duration"] != plan["total_duration"]
        ):
            authorization = p / "revoice-authorization.json"
            if (
                not authorization.exists()
                or read(authorization).get("revision") != m["confirmed_revision"]
            ):
                raise Stop("已有视频提交，不能更改片段时间轴")
    atomic(path, plan)
    status(p, "生成中", current_step="视频片段计划完成", duration_seconds=total)
    print(json.dumps(plan, ensure_ascii=False, indent=2))


def mix_native_audio(p, shot, clip, seconds):
    # 已确认时间窗覆盖画面动作及尾音，包括旁白结束后的留白。
    output = p / "audio" / f"{shot['id']}-mix.wav"
    temporary = output.with_suffix(".tmp.wav")
    filters = (
        f"[0:a]aresample=48000,apad,atrim=duration={seconds},asplit=2[n][key];"
        f"[1:a]aresample=48000,volume=0.65,apad,atrim=duration={seconds}[fx];"
        "[fx][key]sidechaincompress=threshold=0.04:ratio=3:attack=12:release=150[duck];"
        "[n][duck]amix=inputs=2:normalize=0,alimiter=limit=0.93:latency=1[out]"
    )
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                shot["audio"],
                "-i",
                str(clip),
                "-filter_complex",
                filters,
                "-map",
                "[out]",
                "-ar",
                str(AUDIO_RATE),
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                "-t",
                str(seconds),
                str(temporary),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        os.replace(temporary, output)
    except subprocess.CalledProcessError:
        raise Stop("原生音效混音失败：" + shot["id"]) from None
    finally:
        if temporary.exists():
            temporary.unlink()
    return str(output)


def resolve_clip_override(task_dir, part, source, entry, revision):
    """校验本地修正片段并返回路径。

    路径必须位于 clips/overrides/，双端 SHA-256 一致，画幅为 9:16
    且分辨率不低于原件。确认版本变化时，只有登记了与当前计划一致
    的时间窗才允许沿用；否则须重新登记。
    """
    pid = part["id"]
    if not isinstance(entry, dict):
        raise Stop("本地修正片段记录无效：" + pid)
    raw_path = entry.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise Stop("本地修正片段路径无效：" + pid)
    corrected_path = Path(raw_path)
    corrected = (
        corrected_path if corrected_path.is_absolute() else ROOT / corrected_path
    ).resolve()
    override_dir = (task_dir / "clips" / "overrides").resolve()
    if not corrected.is_relative_to(override_dir) or not corrected.is_file():
        raise Stop("本地修正片段必须位于 clips/overrides/：" + pid)
    source_sha = entry.get("source_sha256")
    output_sha = entry.get("output_sha256")
    if (
        not isinstance(source_sha, str)
        or not re.fullmatch(r"[a-f0-9]{64}", source_sha)
        or not isinstance(output_sha, str)
        or not re.fullmatch(r"[a-f0-9]{64}", output_sha)
    ):
        raise Stop("本地修正片段 SHA-256 记录无效：" + pid)
    if fingerprint(source) != source_sha:
        raise Stop("本地修正片段与原件记录不符：" + pid)
    if fingerprint(corrected) != output_sha:
        raise Stop("本地修正片段与记录不符：" + pid)
    signed = entry.get("confirmed_revision")
    if type(signed) is not int or signed < 1:
        raise Stop("本地修正片段缺少有效的 confirmed_revision：" + pid)
    if signed != revision:
        window = entry.get("window")
        expected = (part["start"], part["end"])
        if (
            not isinstance(window, (list, tuple))
            or len(window) != 2
            or any(type(value) not in (int, float) for value in window)
            or abs(float(window[0]) - float(expected[0])) > 1e-6
            or abs(float(window[1]) - float(expected[1])) > 1e-6
        ):
            raise Stop("确认版本已变化，请重新登记本地修正片段：" + pid)
    media = probe(corrected)
    video = next(
        (s for s in media.get("streams", []) if s.get("codec_type") == "video"), None
    )
    if not video or not video.get("width") or not video.get("height"):
        raise Stop("本地修正片段缺少视频流：" + pid)
    width, height = int(video["width"]), int(video["height"])
    if abs(width / height - 9 / 16) > (9 / 16) * 0.01:
        raise Stop("本地修正片段画幅必须为 9:16：" + pid)
    original = next(
        (s for s in probe(source).get("streams", []) if s.get("codec_type") == "video"),
        None,
    )
    if original and (
        width < int(original.get("width", 0))
        or height < int(original.get("height", 0))
    ):
        raise Stop("本地修正片段分辨率不得低于原件：" + pid)
    return corrected


def make_assets(p):
    m, draft = confirmed(p)
    windows = sound_windows(draft)
    plan = read(p / "video-plan.json")
    if plan["revision"] != m["confirmed_revision"]:
        raise Stop("视频计划与确认版本不符")
    output = []
    total_samples = 0
    total_window = 0.0
    overrides_path = p / "clip-overrides.json"
    overrides = read(overrides_path) if overrides_path.exists() else {}
    if not isinstance(overrides, dict):
        raise Stop("clip-overrides.json 必须是对象")
    for shot in plan["shots"]:
        if fingerprint(shot["audio"]) != shot["audio_sha256"]:
            raise Stop("配音发生变化，请重新规划")
        if windows and len(shot["parts"]) != 1:
            raise Stop("原生音效分镜仅支持单片段：" + shot["id"])
        if not windows:
            shot_samples = len(decode_pcm(shot["audio"])) // AUDIO_BYTES_PER_FRAME
            shot_start_frame = round(total_samples * 30 / AUDIO_RATE)
            shot_end_frame = round((total_samples + shot_samples) * 30 / AUDIO_RATE)
            shot_base_sec = total_samples / AUDIO_RATE
        clips = []
        native_source = None
        remaining_shot_frames = None if windows else (shot_end_frame - shot_start_frame)
        for idx, part in enumerate(shot["parts"]):
            attempt = attempt_for(p, "video", part["id"])
            if not attempt or attempt["state"] != "settled":
                raise Stop("视频片段尚未完成：" + part["id"])
            source = p / "clips" / f"{attempt['id']}.mp4"
            if not source.exists():
                raise Stop("视频片段文件缺失：" + part["id"])
            override = overrides.get(attempt["id"])
            if override is not None:
                source = resolve_clip_override(
                    p, part, source, override, m["confirmed_revision"]
                )
            if windows:
                media = probe(source)
                if not any(s.get("codec_type") == "audio" for s in media.get("streams", [])):
                    raise Stop("原生音效视频缺少音轨：" + part["id"])
                frames = round((total_window + part["end"]) * 30) - round(
                    (total_window + part["start"]) * 30
                )
                native_source = source
            else:
                if idx == len(shot["parts"]) - 1:
                    frames = remaining_shot_frames
                else:
                    frames = round((shot_base_sec + part["end"]) * 30) - round(
                        (shot_base_sec + part["start"]) * 30
                    )
                    remaining_shot_frames -= frames
            if frames <= 0:
                raise Stop("视频片段小于一帧")
            if override is not None and round(duration(source) * 30) < frames:
                raise Stop("本地修正片段短于计划窗口：" + part["id"])
            target = p / "clips" / f"{attempt['id']}-trim.mp4"
            temp = p / "clips" / f".{attempt['id']}-trim.tmp.mp4"
            try:
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-y",
                        "-i",
                        str(source),
                        *(["-map", "0:v:0", "-map", "0:a:0", "-c:a", "aac"] if windows else ["-an"]),
                        "-vf",
                        "fps=30",
                        "-frames:v",
                        str(frames),
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-pix_fmt",
                        "yuv420p",
                        str(temp),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                os.replace(temp, target)
            except subprocess.CalledProcessError:
                raise Stop("视频片段裁切失败：" + part["id"]) from None
            finally:
                if temp.exists():
                    temp.unlink()
            clips.append(str(target))
        audio = shot["audio"]
        if windows:
            audio = mix_native_audio(p, shot, native_source, windows[shot["id"]])
            total_window += windows[shot["id"]]
        else:
            total_samples += shot_samples
        output.append(
            {
                "id": shot["id"],
                "audio": audio,
                "clips": clips,
                "cues": shot["cues"],
            }
        )
    atomic(p / "assets.json", {"shots": output})
    print(str(p / "assets.json"))


def image_item(ref, role="reference_image", label=None):
    """Validate confirmed image bytes before creating any paid reservation."""
    names = {
        "reference_image": "角色参考图",
        "first_frame": "首帧图",
        "last_frame": "尾帧图",
    }
    name = label or names.get(role, "参考图")
    if not isinstance(ref, dict):
        raise Stop(f"{name}设置无效")
    path_value, expected = ref.get("path"), ref.get("sha256")
    if (
        not isinstance(path_value, str)
        or not isinstance(expected, str)
        or not re.fullmatch(r"[a-f0-9]{64}", expected)
    ):
        raise Stop(f"{name}路径或摘要无效")
    path = (ROOT / path_value).resolve()
    if not path.is_relative_to(ROOT.resolve()) or not path.is_file():
        raise Stop(f"{name}必须是工作区内的文件")
    if path.stat().st_size > 30_000_000:
        raise Stop(f"{name}超过 30 MB")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise Stop(f"{name}已变更，请重新确认草稿")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "jpeg"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "webp"
    else:
        raise Stop(f"{name}须为 PNG、JPEG 或 WebP")
    try:
        streams = probe(path)["streams"]
        stream = next(s for s in streams if s.get("codec_type") == "video")
        width, height = stream["width"], stream["height"]
        if not height:
            raise ValueError
    except (subprocess.SubprocessError, KeyError, StopIteration, ValueError, ZeroDivisionError):
        raise Stop(f"{name}无法解码") from None
    if role != "reference_image" and abs(width / height - 9 / 16) > 0.02:
        raise Stop(f"{name}须使用目标画幅 9:16")
    if not (
        256 <= width <= 5760
        and 256 <= height <= 5760
        and 0.4 <= width / height <= 2.5
    ):
        raise Stop(f"{name}尺寸或宽高比超出接口限制")
    return {
        "type": "image_url",
        "image_url": {
            "url": f"data:image/{mime};base64," + base64.b64encode(data).decode("ascii")
        },
        "role": role,
    }


def reference_image(draft, shot_id):
    ref = draft.get("settings", {}).get("character_reference")
    if ref is None:
        return None
    if not isinstance(ref, dict) or not isinstance(ref.get("shot_ids"), list):
        raise Stop("角色参考图设置无效")
    ids = ref["shot_ids"]
    valid_ids = {shot["id"] for shot in draft["shots"]}
    if (
        not ids
        or any(not isinstance(x, str) or x not in valid_ids for x in ids)
        or len(ids) != len(set(ids))
    ):
        raise Stop("角色参考图分镜列表无效")
    return image_item(ref) if shot_id in ids else None


def add_shot_images(body, draft, shot, part_number, part_count):
    endpoints = [
        role
        for role in ("first_frame", "last_frame")
        if role in shot and shot[role] is not None
    ]
    if endpoints:
        character = draft.get("settings", {}).get("character_reference")
        if character is not None and not isinstance(character, dict):
            raise Stop("角色参考图设置无效")
        char_ids = (character or {}).get("shot_ids") or []
        if not isinstance(char_ids, list):
            raise Stop("角色参考图分镜列表无效")
        if ("storyboard" in shot and shot["storyboard"] is not None) or shot["id"] in char_ids:
            raise Stop("同镜首尾帧与场景或角色参考图互斥")
        for role in endpoints:
            item = image_item(shot[role], role)
            if (role == "first_frame" and part_number == 1) or (
                role == "last_frame" and part_number == part_count
            ):
                body["content"].append(item)
                body["ratio"] = "adaptive"
        return
    reference = reference_image(draft, shot["id"])
    if reference:
        body["content"][0]["text"] += "。角色外观参考图1，保持面部、头饰、服装与道具一致。"
        body["content"].append(reference)
    storyboard = shot.get("storyboard")
    if draft.get("settings", {}).get("storyboard_required") is True and not storyboard:
        raise Stop("缺少已确认分镜图：" + shot["id"])
    if storyboard:
        body["content"].append(image_item(storyboard, "reference_image", label="分镜图"))
        number = len(body["content"]) - 1
        body["content"][0]["text"] += f"。画面构图和场景参考图{number}，按文字要求呈现动作。"


def bailian_video_body(draft, shot, seconds, part_number, part_count):
    settings = draft.get("settings", {})
    prompt = draft["visual_style"] + "。" + shot["prompt"]
    if settings.get("generate_audio") is True:
        prompt += "。声音仅有上述动作及环境音效，无人声、无配乐。"
    endpoints = [
        role
        for role in ("first_frame", "last_frame")
        if role in shot and shot[role] is not None
    ]
    if shot.get("storyboard") is not None:
        raise Stop("阿里云百炼视频暂不支持分镜图参考，请改用首帧/尾帧或切换服务商")
    if reference_image(draft, shot["id"]):
        raise Stop("阿里云百炼视频暂不支持角色参考图，请改用首帧/尾帧或切换服务商")
    media = []
    if endpoints:
        if part_count != 1:
            raise Stop("阿里云百炼首帧/尾帧视频暂不支持多片段计划")
        if "last_frame" in endpoints and "first_frame" not in endpoints:
            raise Stop("阿里云百炼图生视频提供尾帧时必须同时提供首帧")
        for role in endpoints:
            item = image_item(shot[role], role)
            media.append({"type": role, "url": item["image_url"]["url"]})
    elif settings.get("storyboard_required") is True:
        raise Stop("阿里云百炼视频需要首帧或尾帧图片：" + shot["id"])
    try:
        return bailian.video_payload(prompt, seconds, media=media or None)
    except bailian.BailianError as exc:
        raise Stop(str(exc)) from None


def video(p, shot_id, seconds, cfg, part_number=1, redo=False):
    m, d = confirmed(p)
    shot = next((s for s in d["shots"] if s["id"] == shot_id), None)
    if not shot:
        raise Stop("分镜 ID 不存在")
    sound_windows(d)
    provider = d.get("settings", {}).get("video_provider", "minimax")
    if provider not in ("minimax", "bailian"):
        raise Stop("不支持的视频服务商")
    if not 4 <= seconds <= 15:
        raise Stop("视频请求时长须为 4–15 秒")
    part_count = 1
    plan_path = p / "video-plan.json"
    plan = read(plan_path) if plan_path.exists() else None
    if not plan or plan.get("external_voice_assets") is not True:
        audio_total(p, d)
    if d.get("settings", {}).get("generate_audio") is True and not plan_path.exists():
        raise Stop("请先按确认的声音时间窗生成计划")
    if plan is not None:
        if plan["revision"] != m["confirmed_revision"]:
            raise Stop("视频计划与确认版本不符")
        planned = next((x for x in plan["shots"] if x["id"] == shot_id), None)
        if not planned or fingerprint(planned["audio"]) != planned["audio_sha256"]:
            raise Stop("配音发生变化，请重新规划")
        if part_number < 1 or part_number > len(planned["parts"]):
            raise Stop("片段序号不存在")
        part_count = len(planned["parts"])
        part = planned["parts"][part_number - 1]
        if seconds != part["seconds"]:
            raise Stop("请求时长必须等于计划时长")
    else:
        aid_audio = attempt_id_for(p, "tts", shot_id)
        required = duration(p / "audio" / f"{aid_audio}.mp3")
        if required > 15 or part_number != 1:
            raise Stop("需要先生成多片段计划")
        if seconds < math.ceil(required):
            raise Stop("画面不足以覆盖配音")
    if provider == "bailian":
        body = bailian_video_body(d, shot, seconds, part_number, part_count)
        video_rate = bailian.VIDEO_RATE
    else:
        body = {
            "model": "MiniMax-H3-Lite",
            "content": [
                {"type": "text", "text": d["visual_style"] + "。" + shot["prompt"]}
            ],
            "resolution": "768P",
            "duration": seconds,
            "ratio": "9:16",
            "generate_audio": d.get("settings", {}).get("generate_audio") is True,
        }
        if body["generate_audio"]:
            body["content"][0]["text"] += "。声音仅有上述动作及环境音效，无人声、无配乐。"
        add_shot_images(body, d, shot, part_number, part_count)
        video_rate = RATES["h3_lite_second"]
    old = attempt_for(p, "video", f"{shot_id}-{part_number}")
    if old:
        if not redo:
            raise Stop(
                f"该片段已有尝试 {old['id']}（{old['state']}）；查询原任务，不要重复提交"
            )
        if old["state"] != "settled":
            raise Stop("原片段结果未确认，不允许重做")
        if old["revision"] == m["confirmed_revision"] or old["fingerprint"] == digest(
            body
        ):
            raise Stop("重做需要已确认的新提示词版本；禁止重复提交")
        if not m.get("latest_success") and not (p / "clips" / f"{old['id']}.mp4").is_file():
            raise Stop("重做要求保留已有成功版本或原始片段")
    elif redo:
        raise Stop("没有可重做的原片段")
    aid = reserve(
        p,
        BATCH,
        TASK_LIMIT,
        "video",
        f"{shot_id}-{part_number}",
        digest(body),
        seconds * video_rate,
        m["confirmed_revision"],
    )
    status(p, "生成中", current_step=f"视频 {shot_id}", attempt_id=aid)
    try:
        if provider == "bailian":
            result = bailian.request(
                cfg, "POST", bailian.VIDEO_PATH, body, async_job=True
            )
            remote = str((result.get("output") or {}).get("task_id") or "")
        else:
            result = request(cfg, "POST", "/v2/video_generation", body)
            remote = str(result.get("task_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", remote):
            raise Stop("提交响应未包含有效远端任务 ID")
        update(p, BATCH, aid, state="submitted", remote_id=remote)
        status(p, "生成中", current_step=f"视频 {shot_id} 已提交", attempt_id=aid)
        print(
            json.dumps(
                {"attempt": aid, "remote_id": remote, "shot": shot_id},
                ensure_ascii=False,
            )
        )
    except Exception:
        cleanup_attempt(p, aid, f"视频 {shot_id}", None)
        raise


def video_provider_for_revision(p, revision):
    path = p / "confirmed" / f"{revision}.json"
    if not path.exists():
        return "minimax"
    provider = (read(path).get("settings") or {}).get("video_provider", "minimax")
    if provider not in ("minimax", "bailian"):
        raise Stop("不支持的视频服务商")
    return provider


def validate_video(path, expect_audio, usage):
    try:
        media = probe(path)
        streams = media.get("streams") or []
        stream = next((x for x in streams if x.get("codec_type") == "video"), None)
        if not stream or not stream.get("height"):
            raise Stop("视频缺少有效画面轨道；请检查素材")
        if abs(stream["width"] / stream["height"] - 9 / 16) > 0.01:
            raise Stop("视频不是竖屏 9:16；请检查素材")
        if expect_audio and not any(x.get("codec_type") == "audio" for x in streams):
            raise Stop("原生音效视频缺少音轨；请检查素材")
        if duration(path) + 0.05 < usage:
            raise Stop("视频时长不足；请检查素材")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError:
        raise Stop("视频无法完整解码；保留素材并暂停") from None


def poll_bailian(p, aid, a, cfg, path, meta_path):
    if time.time() - a["created_at"] > 86400 and not path.exists():
        if a["state"] == "submitted":
            update(p, BATCH, aid, state="unknown")
        status(p, "结果未知", current_step="百炼远端查询已超过一天")
        raise Stop("已超过一天查询窗口，保留预留")
    result = bailian.request(
        cfg,
        "GET",
        bailian.TASK_PATH + urllib.parse.quote(a["remote_id"], safe=""),
    )
    output = result.get("output") or {}
    state = output.get("task_status")
    if state in ("PENDING", "RUNNING"):
        print(json.dumps({"attempt": aid, "status": state}))
        return
    if state != "SUCCEEDED":
        if a["state"] == "submitted":
            update(p, BATCH, aid, state="unknown")
        status(p, "结果未知", current_step="百炼视频任务终态需核对")
        raise Stop(f"远端状态 {state}，保留预留")
    url = output.get("video_url")
    usage = result.get("usage") or {}
    seconds = usage.get("output_video_duration", usage.get("duration"))
    if (
        not url
        or not isinstance(seconds, (int, float))
        or isinstance(seconds, bool)
        or not math.isfinite(seconds)
        or seconds <= 0
    ):
        raise Stop("视频结果或计费用量缺失，保留预留")
    actual = math.ceil(seconds * bailian.VIDEO_RATE)
    if actual > a["reserved"]:
        raise Stop("实际用量超出预留，暂停核对")
    meta = {
        "attempt_id": aid,
        "remote_id": a["remote_id"],
        "url": url,
        "output_seconds": seconds,
    }
    atomic(meta_path, meta)
    raw = download(url)
    binary_atomic(path, raw)
    draft_path = p / "confirmed" / f"{a['revision']}.json"
    expect_audio = (
        draft_path.exists()
        and (read(draft_path).get("settings") or {}).get("generate_audio") is True
    )
    validate_video(path, expect_audio, seconds)
    if a["state"] in ("submitted", "unknown"):
        update(p, BATCH, aid, state="settled", actual=actual)
    status(p, "生成中", current_step="视频下载完成")
    print(
        json.dumps(
            {"attempt": aid, "path": str(path), "output_seconds": seconds},
            ensure_ascii=False,
        )
    )


def poll(p, aid, cfg, provider=None):
    if not (p / "budget.json").exists():
        raise Stop("尝试不存在或没有可查询的远端任务 ID")
    a = read(p / "budget.json")["attempts"].get(aid)
    if not a or a["kind"] != "video" or not a.get("remote_id"):
        raise Stop("尝试不存在或没有可查询的远端任务 ID")
    path = p / "clips" / f"{aid}.mp4"
    meta_path = p / "clips" / f"{aid}.json"
    if a["state"] == "settled" and path.exists():
        usage = read(meta_path).get("output_seconds") if meta_path.exists() else None
        print(
            json.dumps(
                {"attempt": aid, "path": str(path), "output_seconds": usage, "cached": True},
                ensure_ascii=False,
            )
        )
        return
    if provider is None:
        provider = video_provider_for_revision(p, a["revision"])
    if provider == "bailian":
        poll_bailian(p, aid, a, cfg, path, meta_path)
        return
    if time.time() - a["created_at"] > 7 * 86400 and not path.exists():
        if a["state"] == "submitted":
            update(p, BATCH, aid, state="unknown")
        status(p, "结果未知", current_step="远端查询已超过七天")
        raise Stop("已超过七天查询窗口，保留预留")
    result = request(
        cfg,
        "GET",
        "/v2/query/video_generation/" + urllib.parse.quote(a["remote_id"], safe=""),
    )
    task = result.get("task") or {}
    state = task.get("status")
    if state in ("queued", "running"):
        print(json.dumps({"attempt": aid, "status": state}))
        return
    if state != "succeeded":
        if a["state"] == "submitted":
            update(p, BATCH, aid, state="unknown")
        status(p, "结果未知", current_step="视频任务终态需核对")
        raise Stop(f"远端状态 {state}，保留预留")
    url = (task.get("content") or {}).get("url")
    usage = (task.get("usage") or {}).get("output_seconds")
    if (
        not url
        or not isinstance(usage, (int, float))
        or isinstance(usage, bool)
        or not math.isfinite(usage)
        or usage <= 0
    ):
        raise Stop("视频结果或计费用量缺失，保留预留")
    actual = math.ceil(usage * RATES["h3_lite_second"])
    if actual > a["reserved"]:
        raise Stop("实际用量超出预留，暂停核对")
    meta = {
        "attempt_id": aid,
        "remote_id": a["remote_id"],
        "url": url,
        "output_seconds": usage,
    }
    atomic(meta_path, meta)
    raw = download(url)
    binary_atomic(path, raw)
    draft_path = p / "confirmed" / f"{a['revision']}.json"
    expect_audio = (
        draft_path.exists()
        and (read(draft_path).get("settings") or {}).get("generate_audio") is True
    )
    validate_video(path, expect_audio, usage)
    if a["state"] in ("submitted", "unknown"):
        update(p, BATCH, aid, state="settled", actual=actual)
    status(p, "生成中", current_step="视频下载完成")
    print(
        json.dumps(
            {"attempt": aid, "path": str(path), "output_seconds": usage},
            ensure_ascii=False,
        )
    )


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    q = sub.add_parser("tts")
    q.add_argument("task")
    q.add_argument("shot")
    q.add_argument("--retry-unknown", action="store_true", help="允许对结果未知的配音再提交一次，原预留保留")
    q = sub.add_parser("video")
    q.add_argument("task")
    q.add_argument("shot")
    q.add_argument("--seconds", type=int, required=True)
    q.add_argument("--part", type=int, default=1)
    q.add_argument("--redo", action="store_true")
    q = sub.add_parser("poll")
    q.add_argument("task")
    q.add_argument("attempt")
    q = sub.add_parser("plan")
    q.add_argument("task")
    q.add_argument("--voice-assets", type=Path, help="已校对的分轨人声 WAV 和字幕时间轴")
    q = sub.add_parser("assets")
    q.add_argument("task")
    q = sub.add_parser("reconcile")
    q.add_argument("task")
    q = sub.add_parser("recover-tts")
    q.add_argument("task")
    q.add_argument("shot")
    args = parser.parse_args()
    p = task_path(args.task)
    if not p.is_dir():
        raise Stop("任务不存在")
    with lock(p):
        if args.command == "reconcile":
            setup({"base": load_minimax_base(ROOT)})
            print(json.dumps({"reconciled": reconcile(p, BATCH, TASK_LIMIT)}))
            return
        if args.command == "poll":
            base_cfg = {"base": load_minimax_base(ROOT)}
            setup(base_cfg)
            attempt = (
                read(p / "budget.json")["attempts"].get(args.attempt)
                if (p / "budget.json").exists()
                else None
            )
            provider = (
                video_provider_for_revision(p, attempt["revision"])
                if attempt and attempt.get("kind") == "video"
                else "minimax"
            )
            cfg = (
                load_bailian_config(ROOT)
                if provider == "bailian"
                else load_config(ROOT)
            )
            poll(p, args.attempt, cfg, provider)
            return
        if args.command == "video":
            base_cfg = {"base": load_minimax_base(ROOT)}
            setup(base_cfg)
            ensure_settings(p, base_cfg)
            m = read(p / "manifest.json")
            provider = video_provider_for_revision(p, m["confirmed_revision"])
            cfg = (
                load_bailian_config(ROOT)
                if provider == "bailian"
                else load_config(ROOT)
            )
            video(p, args.shot, args.seconds, cfg, args.part, args.redo)
            return
        if args.command == "tts":
            _, d = confirmed(p)
            selected = d.get("settings", {}).get("tts_provider", "minimax")
            cfg = (
                {"base": load_minimax_base(ROOT)}
                if selected in ("volcengine", "bailian")
                else load_config(ROOT)
            )
            setup(cfg)
            ensure_settings(p, cfg)
            tts(p, args.shot, cfg, args.retry_unknown)
            return
        base_cfg = {"base": load_minimax_base(ROOT)}
        setup(base_cfg)
        ensure_settings(p, base_cfg)
        if args.command == "plan":
            build_plan(p, args.voice_assets)
        elif args.command == "assets":
            make_assets(p)
        elif args.command == "recover-tts":
            recover_tts(p, args.shot)

if __name__ == "__main__":
    try:
        main()
    except (
        Stop,
        BudgetError,
        ValueError,
        KeyError,
        OSError,
        StopIteration,
        subprocess.CalledProcessError,
    ) as e:
        print("暂停：" + str(e), file=sys.stderr)
        sys.exit(1)
