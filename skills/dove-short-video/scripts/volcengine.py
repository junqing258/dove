"""火山 Agent Plan TTS 2.0 的 HTTP 传输与时间戳转换。"""

import base64
import binascii
import json
import math
import re
import unicodedata
import urllib.error
import urllib.request

URL = "https://openspeech.bytedance.com/api/v3/plan/tts/unidirectional"
RESOURCE = "seed-tts-2.0"
DEFAULT_SPEAKER = "zh_male_sophie_uranus_bigtts"
DEFAULT_MALE_SPEAKER = "zh_male_shaonianzixin_uranus_bigtts"
MAX_OUTPUT = 200 * 1024 * 1024


class VolcengineError(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def choose_speaker(settings, frozen=None):
    gender = settings.get("voice_gender", "female")
    if gender not in ("male", "female"):
        raise VolcengineError("voice_gender 必须是 male 或 female")
    if "voice" in settings:
        return settings["voice"]
    if frozen and frozen.get("voice"):
        return frozen["voice"]
    return DEFAULT_MALE_SPEAKER if gender == "male" else DEFAULT_SPEAKER


def payload(text, speaker=None, *, voice_direction=None):
    if speaker is None:
        speaker = DEFAULT_SPEAKER
    if not isinstance(text, str) or not text.strip():
        raise VolcengineError("配音文本为空")
    if not isinstance(speaker, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,120}", speaker
    ):
        raise VolcengineError("音色 ID 无效")
    body = {
        "req_params": {
            "text": text,
            "speaker": speaker,
            "audio_params": {
                "format": "mp3",
                "sample_rate": 24000,
                "enable_subtitle": True,
            },
        }
    }
    if voice_direction is not None:
        if not isinstance(voice_direction, str) or not voice_direction.strip():
            raise VolcengineError("表演指令必须是非空文本")
        body["req_params"]["additions"] = json.dumps(
            {"context_texts": [voice_direction.strip()]}, ensure_ascii=False
        )
    return body


def parse_stream(lines):
    audio = bytearray()
    rows = []
    complete = False
    usage = None
    for line in lines:
        if len(line) > MAX_OUTPUT:
            raise VolcengineError("语音响应过大")
        if not line.strip():
            continue
        if complete:
            raise VolcengineError("终态后仍有响应")
        try:
            item = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            raise VolcengineError("语音响应格式无效") from None
        if not isinstance(item, dict):
            raise VolcengineError("语音响应格式无效")
        code = item.get("code")
        if code == 20000000:
            complete = True
            usage = item.get("usage")
            continue
        if code != 0:
            raise VolcengineError(f"语音服务返回错误（code={code}），结果须核对")
        if item.get("data"):
            try:
                audio.extend(base64.b64decode(item["data"], validate=True))
            except (binascii.Error, TypeError, ValueError):
                raise VolcengineError("音频数据格式无效") from None
            if len(audio) > MAX_OUTPUT:
                raise VolcengineError("语音响应过大")
        sentence = item.get("sentence")
        if sentence:
            if not isinstance(sentence, dict):
                raise VolcengineError("时间戳格式无效")
            words = []
            for word in sentence.get("words") or []:
                try:
                    begin = float(word["startTime"])
                    end = float(word["endTime"])
                    text = word["word"]
                    if (
                        not isinstance(text, str)
                        or not math.isfinite(begin)
                        or not math.isfinite(end)
                        or not 0 <= begin <= end
                    ):
                        raise ValueError
                except (TypeError, KeyError, ValueError):
                    raise VolcengineError("时间戳格式无效") from None
                has_significant = any(
                    c.isalnum() for c in unicodedata.normalize("NFKC", text)
                )
                if end > begin:
                    words.append(
                        {
                            "word": text,
                            "time_begin": begin * 1000,
                            "time_end": end * 1000,
                        }
                    )
                elif has_significant:
                    words.append(
                        {
                            "word": text,
                            "time_begin": begin * 1000,
                            "time_end": begin * 1000 + 1,
                        }
                    )
            if words:
                rows.append({"timestamped_words": words})
    if not complete or not audio:
        raise VolcengineError("语音结果不完整，保留预留并停止重试")
    return bytes(audio), rows, usage


def synthesize(config, body, request_id):
    req = urllib.request.Request(
        URL,
        method="POST",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "X-Api-Key": config["key"],
            "X-Api-Resource-Id": RESOURCE,
            "X-Api-Request-Id": request_id,
            "X-Control-Require-Usage-Tokens-Return": "*",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(
            req, timeout=90
        ) as response:
            logid = response.headers.get("X-Tt-Logid")
            audio, rows, usage = parse_stream(response)
            return audio, rows, usage, logid
    except urllib.error.HTTPError as error:
        raise VolcengineError(
            f"语音服务返回 HTTP {error.code}；结果未知，保留预留并停止重试"
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise VolcengineError("语音请求失败或结果未知；保留预留并停止重试") from None
