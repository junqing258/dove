"""把已校验的 MiniMax 时间戳映射回原文，并规划字幕分条。"""

import math
import unicodedata


class AlignmentError(ValueError):
    pass


BREAK_PUNCT = set("，。！？；：,.!?;:")
CLOSING_PUNCT = set("”’」』》】）)]\"'…—")


def significant(s):
    return "".join(c for c in unicodedata.normalize("NFKC", s).lower() if c.isalnum())


def map_cues(text, subtitles, audio_duration, max_chars=15):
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
    # 只在标点或词边界处切分原文，绝不在词内部猜测时间点。
    ends = {}
    count = 0
    for ti, (_, _, norm) in enumerate(tokens):
        count += len(norm)
        ends[count] = ti
    chars = []
    consumed = 0
    begin_token = 0
    cues = []
    max_line = max_chars
    saw_break = False
    last_word_cut = None  # (len(chars), end_token) 供超长无标点句回退到最近词边界
    for idx, ch in enumerate(text):
        chars.append(ch)
        consumed += len(significant(ch))
        last = idx == len(text) - 1
        if ch in BREAK_PUNCT:
            saw_break = True
        if consumed in ends and ends[consumed] >= begin_token and len(chars) <= max_line:
            last_word_cut = (len(chars), ends[consumed])
        next_ch = text[idx + 1] if not last else ""
        # 句末标点后紧跟连续标点或右引号时，先一起并入当前字幕再切分。
        if saw_break and not last and (next_ch in BREAK_PUNCT or next_ch in CLOSING_PUNCT):
            continue
        boundary = saw_break or last or len(chars) >= max_line
        if not boundary:
            continue
        if begin_token >= len(tokens):
            if cues and len(cues[-1]["text"]) + len(chars) <= max_line:
                cues[-1]["text"] += "".join(chars)
                chars = []
                saw_break = False
                last_word_cut = None
                continue
            raise AlignmentError("无法在词边界安全切分字幕")
        if consumed not in ends:
            if len(chars) >= max_line and last_word_cut is not None:
                cut_len, cut_token = last_word_cut
                head = "".join(chars[:cut_len])
                cues.append(
                    {
                        "text": head,
                        "start": tokens[begin_token][0],
                        "end": min(tokens[cut_token][1], audio_duration),
                    }
                )
                chars = chars[cut_len:]
                begin_token = cut_token + 1
                saw_break = any(c in BREAK_PUNCT for c in chars)
                last_word_cut = None
                if not last:
                    continue
                if consumed in ends and ends[consumed] >= begin_token and len(chars) <= max_line:
                    end_token = ends[consumed]
                    cues.append(
                        {
                            "text": "".join(chars),
                            "start": tokens[begin_token][0],
                            "end": min(tokens[end_token][1], audio_duration),
                        }
                    )
                    chars = []
                    saw_break = False
                    begin_token = end_token + 1
                    continue
            if last or len(chars) >= max_line:
                raise AlignmentError("无法在词边界安全切分字幕")
            continue
        end_token = ends[consumed]
        if end_token < begin_token:
            if cues and len(cues[-1]["text"]) + len(chars) <= max_line:
                cues[-1]["text"] += "".join(chars)
                chars = []
                saw_break = False
                last_word_cut = None
                continue
            raise AlignmentError("无法在词边界安全切分字幕")
        cue = "".join(chars)
        if len(cue) > max_line:
            if last_word_cut is not None:
                cut_len, cut_token = last_word_cut
                cues.append(
                    {
                        "text": "".join(chars[:cut_len]),
                        "start": tokens[begin_token][0],
                        "end": min(tokens[cut_token][1], audio_duration),
                    }
                )
                chars = chars[cut_len:]
                begin_token = cut_token + 1
                if len(chars) > max_line or end_token < begin_token:
                    raise AlignmentError("字幕过长，需人工拆分")
                cue = "".join(chars)
            else:
                raise AlignmentError("字幕过长，需人工拆分")
        cues.append(
            {
                "text": cue,
                "start": tokens[begin_token][0],
                "end": min(tokens[end_token][1], audio_duration),
            }
        )
        chars = []
        saw_break = False
        last_word_cut = None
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
