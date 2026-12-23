"""阿里云百炼（DashScope）语音合成与万相视频生成的 HTTP 传输。"""

import base64
import binascii
import json
import math
import re
import unicodedata
import urllib.error
import urllib.request

TTS_PATH = "/api/v1/services/audio/tts/SpeechSynthesizer"
VIDEO_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"
TASK_PATH = "/api/v1/tasks/"

DEFAULT_TTS_MODEL = "cosyvoice-v3-flash"
TTS_MODELS = {
    "cosyvoice-v3-flash",
    "cosyvoice-v3-plus",
    "cosyvoice-v3.5-flash",
    "cosyvoice-v3.5-plus",
    "cosyvoice-v2",
}
DEFAULT_FEMALE_VOICE = "longwan_v3"
DEFAULT_MALE_VOICE = "longanyang"
# 百万分之一元/计费字符：cosyvoice-v3-flash 为 1 元/万字符。
TTS_RATE = 100
# 百万分之一元/秒：wan2.7 720P 有声视频为 0.6 元/秒。
VIDEO_RATE = 600000
VIDEO_T2V_MODEL = "wan2.7-t2v"
VIDEO_I2V_MODEL = "wan2.7-i2v-2026-04-25"
MAX_OUTPUT = 200 * 1024 * 1024
VOICE_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,120}")


class BailianError(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def choose_model(settings, frozen=None):
    model = settings.get("tts_model")
    if model is None and frozen and frozen.get("model_tts"):
        model = frozen["model_tts"]
    if model is None:
        model = DEFAULT_TTS_MODEL
    if not isinstance(model, str) or model not in TTS_MODELS:
        raise BailianError("百炼语音模型无效")
    return model


def choose_voice(settings, frozen=None):
    gender = settings.get("voice_gender", "female")
    if gender not in ("male", "female"):
        raise BailianError("voice_gender 必须是 male 或 female")
    if "voice" in settings:
        voice = settings["voice"]
        if not isinstance(voice, str) or not VOICE_PATTERN.fullmatch(voice):
            raise BailianError("百炼音色 ID 无效")
        return voice
    if frozen and frozen.get("voice"):
        return frozen["voice"]
    return DEFAULT_MALE_VOICE if gender == "male" else DEFAULT_FEMALE_VOICE


def tts_payload(text, voice, model=DEFAULT_TTS_MODEL, instruction=None):
    if not isinstance(text, str) or not text.strip():
        raise BailianError("配音文本为空")
    if not isinstance(voice, str) or not VOICE_PATTERN.fullmatch(voice):
        raise BailianError("百炼音色 ID 无效")
    if model not in TTS_MODELS:
        raise BailianError("百炼语音模型无效")
    body = {
        "model": model,
        "input": {
            "text": text,
            "voice": voice,
            "format": "mp3",
            "sample_rate": 24000,
            "word_timestamp_enabled": True,
        },
    }
    if instruction is not None:
        if not isinstance(instruction, str) or not instruction.strip():
            raise BailianError("表演指令必须是非空文本")
        body["input"]["instruction"] = instruction.strip()
    return body


def _word_items(words):
    """把百炼返回的字级时间戳转换为 timeline.py 使用的行格式。"""
    if not isinstance(words, list):
        raise BailianError("时间戳格式无效")
    result = []
    for word in words:
        if not isinstance(word, dict):
            raise BailianError("时间戳格式无效")
        text = word.get("text")
        try:
            begin = float(word["begin_time"])
            end = float(word["end_time"])
        except (TypeError, KeyError, ValueError):
            raise BailianError("时间戳格式无效") from None
        if (
            not isinstance(text, str)
            or not math.isfinite(begin)
            or not math.isfinite(end)
            or not 0 <= begin <= end
        ):
            raise BailianError("时间戳格式无效")
        has_significant = any(
            c.isalnum() for c in unicodedata.normalize("NFKC", text)
        )
        if end > begin:
            result.append(
                {"word": text, "time_begin": begin, "time_end": end}
            )
        elif has_significant:
            result.append(
                {"word": text, "time_begin": begin, "time_end": begin + 1}
            )
    return result


def parse_stream(lines):
    """解析 CosyVoice SSE：拼接音频块并取每句最终时间戳与累计用量。"""
    audio = bytearray()
    words_by_sentence = {}
    usage = None
    finished = False
    request_id = None
    for raw in lines:
        if isinstance(raw, bytes):
            try:
                line = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise BailianError("语音响应格式无效") from None
        else:
            line = raw
        if len(line) > MAX_OUTPUT:
            raise BailianError("语音响应过大")
        line = line.strip()
        if not line or not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload:
            continue
        if finished:
            raise BailianError("终态后仍有响应")
        try:
            item = json.loads(payload)
        except ValueError:
            raise BailianError("语音响应格式无效") from None
        if not isinstance(item, dict):
            raise BailianError("语音响应格式无效")
        if item.get("request_id"):
            request_id = str(item["request_id"])
        code = item.get("code")
        if code not in (None, "", 200):
            raise BailianError(f"语音服务返回错误（code={code}），结果须核对")
        if isinstance(item.get("usage"), dict):
            usage = item["usage"].get("characters")
        output = item.get("output")
        if output is None:
            output = {}
        if not isinstance(output, dict):
            raise BailianError("语音响应格式无效")
        audio_info = output.get("audio")
        if isinstance(audio_info, dict) and audio_info.get("data"):
            if not isinstance(audio_info["data"], str):
                raise BailianError("音频数据格式无效")
            try:
                chunk = base64.b64decode(audio_info["data"], validate=True)
            except (binascii.Error, ValueError):
                raise BailianError("音频数据格式无效") from None
            audio.extend(chunk)
            if len(audio) > MAX_OUTPUT:
                raise BailianError("语音响应过大")
        sentence = output.get("sentence")
        if isinstance(sentence, dict):
            index = sentence.get("index")
            if type(index) is not int or index < 0:
                raise BailianError("时间戳格式无效")
            words = sentence.get("words")
            if words:
                words_by_sentence[index] = _word_items(words)
        if output.get("finish_reason") == "stop":
            finished = True
    if not finished or not audio:
        raise BailianError("语音结果不完整，保留预留并停止重试")
    if type(usage) is not int or usage <= 0:
        raise BailianError("语音用量无法核对，保留预留")
    rows = [
        {"timestamped_words": words_by_sentence[index]}
        for index in sorted(words_by_sentence)
    ]
    return bytes(audio), rows, usage, request_id


def synthesize(config, body):
    req = urllib.request.Request(
        config["base"] + TTS_PATH,
        method="POST",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + config["key"],
            "Content-Type": "application/json",
            "X-DashScope-SSE": "enable",
        },
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(
            req, timeout=120
        ) as response:
            audio, rows, usage, request_id = parse_stream(response)
            return audio, rows, usage, request_id
    except urllib.error.HTTPError as error:
        raise BailianError(
            f"语音服务返回 HTTP {error.code}；结果未知，保留预留并停止重试"
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise BailianError("语音请求失败或结果未知；保留预留并停止重试") from None


def request(config, method, path, body=None, *, async_job=False):
    """发起百炼 JSON 请求；绝不输出响应正文或凭据。"""
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    headers = {
        "Authorization": "Bearer " + config["key"],
        "Content-Type": "application/json",
    }
    if async_job:
        headers["X-DashScope-Async"] = "enable"
    req = urllib.request.Request(
        config["base"] + path, data=data, method=method, headers=headers
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=90) as r:
            return json.load(r)
    except urllib.error.HTTPError as error:
        raise BailianError(
            f"接口返回 HTTP {error.code}；结果无法确认，保留预留并暂停，不得自动重试"
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        raise BailianError(
            "网络请求失败或响应无法确认；保留预留并暂停，不得自动重试"
        ) from None


def video_payload(prompt, seconds, *, media=None, resolution="720P"):
    """构造万相 2.7 视频请求；有首帧/尾帧素材时走图生视频。"""
    if not isinstance(prompt, str) or not prompt.strip():
        raise BailianError("视频提示词为空")
    if len(prompt) > 5000:
        raise BailianError("视频提示词超过 5000 字上限")
    if type(seconds) is not int or not 2 <= seconds <= 15:
        raise BailianError("视频请求时长须为 2–15 秒")
    if resolution not in ("720P", "1080P"):
        raise BailianError("视频分辨率无效")
    parameters = {
        "resolution": resolution,
        "duration": seconds,
        "prompt_extend": False,
        "watermark": False,
    }
    if media:
        seen = set()
        for item in media:
            if (
                not isinstance(item, dict)
                or item.get("type") not in ("first_frame", "last_frame")
                or not isinstance(item.get("url"), str)
                or not item["url"]
            ):
                raise BailianError("视频输入素材格式无效")
            if item["type"] in seen:
                raise BailianError("视频输入素材类型重复")
            seen.add(item["type"])
        if "first_frame" not in seen:
            raise BailianError("图生视频必须提供首帧")
        return {
            "model": VIDEO_I2V_MODEL,
            "input": {"prompt": prompt, "media": media},
            "parameters": parameters,
        }
    parameters["ratio"] = "9:16"
    return {
        "model": VIDEO_T2V_MODEL,
        "input": {"prompt": prompt},
        "parameters": parameters,
    }
