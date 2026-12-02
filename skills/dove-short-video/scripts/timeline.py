"""Map verified MiniMax timestamps back to the original text and plan clips."""

import math
import re
import unicodedata


class AlignmentError(ValueError):
    pass


def significant(s):
    return "".join(c for c in unicodedata.normalize("NFKC", s).lower() if c.isalnum())


def map_cues(text, subtitles, audio_duration, max_chars=22):
    if not isinstance(subtitles, list) or not subtitles:
        raise AlignmentError("字幕数据为空")
    tokens = []
    for row in subtitles:
        words = row.get("timestamped_words") or [row]
        for word in words:
            fragment = word.get("text", word.get("word", ""))
            if not isinstance(fragment, str):
                raise AlignmentError("字幕文本无效")
            try:
                start = float(word["time_begin"]) / 1000
                end = float(word["time_end"]) / 1000
            except (KeyError, ValueError, TypeError):
                raise AlignmentError("字幕时间戳缺失") from None
            if not (
                math.isfinite(start)
                and math.isfinite(end)
                and 0 <= start < end <= audio_duration + 0.05
            ):
                raise AlignmentError("字幕时间戳超出音频范围")
            if tokens and start < tokens[-1][1] - 0.001:
                raise AlignmentError("字幕时间戳顺序错误")
            norm = significant(fragment)
            if norm:
                tokens.append((start, end, norm))
    source = "".join(t[2] for t in tokens)
    if not source or source != significant(text):
        raise AlignmentError("时间戳文本与确认稿不一致，需人工校对")
    # Split original at punctuation or at a token boundary, never guessing a time inside a word.
    ends = []
    count = 0
    for _, _, norm in tokens:
        count += len(norm)
        ends.append(count)
    chars = []
    consumed = 0
    begin_token = 0
    cues = []
    max_line = max_chars
    for idx, ch in enumerate(text):
        chars.append(ch)
        consumed += len(significant(ch))
        last = idx == len(text) - 1
        boundary = ch in "，。！？；：,.!?;:" or last or len(chars) >= max_line
        if not boundary:
            continue
        if consumed not in ends:
            if last or len(chars) >= max_line:
                raise AlignmentError("无法在词边界安全切分字幕")
            continue
        end_token = ends.index(consumed)
        cue = "".join(chars)
        if len(cue) > max_line:
            raise AlignmentError("字幕过长，需人工拆分")
        cues.append(
            {
                "text": cue,
                "start": tokens[begin_token][0],
                "end": min(tokens[end_token][1], audio_duration),
            }
        )
        chars = []
        begin_token = end_token + 1
    if chars or "".join(c["text"] for c in cues) != text:
        raise AlignmentError("字幕无法保留确认原文")
    return cues


def plan_segments(audio_duration, cues):
    if not math.isfinite(audio_duration) or audio_duration <= 0:
        raise ValueError("音频时长无效")
    boundaries = [float(c["end"]) for c in cues if 0 < float(c["end"]) < audio_duration]
    segments = []
    start = 0.0
    while audio_duration - start > 15:
        choices = [x for x in boundaries if start + 0.2 < x <= start + 15]
        end = max(choices) if choices else start + 15
        segments.append(
            {"start": start, "end": end, "seconds": max(4, math.ceil(end - start))}
        )
        start = end
    segments.append(
        {
            "start": start,
            "end": audio_duration,
            "seconds": max(4, math.ceil(audio_duration - start)),
        }
    )
    return segments
