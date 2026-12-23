"""Adapt a Dove render to the optional ffmpeg-skill review page."""
import json
import subprocess
import sys
from pathlib import Path


def srt_time(value):
    ms = round(value * 1000)
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def build_review(task, version, data, duration, probe, root, legacy=False):
    skill = root / '.agents/skills/ffmpeg-skill/scripts/_review.py'
    if not skill.is_file():
        raise ValueError('未安装项目内 ffmpeg-skill，无法生成 Review 页面')
    folder = task / 'reviews' / f'v{version}'
    folder.mkdir(parents=True, exist_ok=True)
    clips, cues, refs = [], [], []
    for row in data['shots']:
        remaining = row['end_frame'] - row['start_frame']
        for index, clip in enumerate(row['clips']):
            frames = min(remaining, round(duration(clip) * 30))
            if frames > 0:
                clips.append({'src': str(clip), 'in': 0, 'out': frames / 30})
                refs.append(f"镜头 {row['id']} 片段 {index + 1}")
                remaining -= frames
            if remaining <= 0:
                break
        if remaining > 0:
            raise ValueError('片段不足以覆盖镜头 ' + row['id'])
        for index, cue in enumerate(row['cues']):
            cues.append((row['start'] + cue['start'], row['start'] + cue['end'], cue['text'], f"镜头 {row['id']} 字幕 {index + 1}"))
    srt = folder / 'captions.srt'
    srt.write_text(''.join(f'{i}\n{srt_time(a)} --> {srt_time(b)}\n{text}\n\n' for i, (a,b,text,_) in enumerate(cues, 1)), encoding='utf-8')
    final = task / 'versions' / str(version) / 'final.mp4'
    info = probe(final)
    video = next(s for s in info['streams'] if s['codec_type'] == 'video')
    audio = next((s for s in info['streams'] if s['codec_type'] == 'audio'), None)
    project = {'clips': clips, 'captions': {'srt': str(srt)}, 'frame': {'aspect': '9:16'}}
    result = {'output': str(final), 'probe': {'duration': float(info['format']['duration']), 'format': info['format'].get('format_name'), 'video': {'width': video['width'], 'height': video['height'], 'fps': 30}, 'audio': audio}}
    project_path, result_path = folder / 'project.json', folder / 'result.json'
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding='utf-8')
    result_path.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    page_dir = folder / 'page'
    proc = subprocess.run([sys.executable, str(skill), str(project_path), '--result', str(result_path), '-o', str(page_dir), '--overwrite'], capture_output=True, text=True)
    if proc.returncode:
        raise ValueError('Review 页面生成失败：' + (proc.stderr or proc.stdout).strip())
    page = page_dir / 'index.html'
    html = page.read_text(encoding='utf-8')
    # The upstream editor describes a different renderer. Keep its review interactions,
    # but make the resulting instructions identify Dove's task and immutable version.
    old = 'return tr("pHead", { f: D.project_path }) + "\\n" + D.run + "\\n"'
    heading = f"请按照以下意见修改 Dove 任务 {task.name}（成片版本 v{version}）。先核对确认稿及素材，按 Dove 工作流执行；字幕文字修改需重新确认，不要直接覆盖原片。"
    if legacy:
        heading += ' 注意：该历史版本没有保存渲染快照，时间线依据当前 prepared.json，可能与成片不一致。'
    new = 'return ' + json.dumps(heading, ensure_ascii=False) + ' + "\\n"'
    if old not in html:
        raise ValueError('Review 页面模板不兼容，未生成可用页面')
    html = html.replace(old, new, 1)
    html = html.replace('ref: "clips[" + i + "]"', 'ref: ' + json.dumps(refs, ensure_ascii=False).replace('<', '\\u003c') + '[i]', 1)
    html = html.replace('ref: D.cue_file + " #" + (i + 1)', 'ref: ' + json.dumps([c[3] for c in cues], ensure_ascii=False).replace('<', '\\u003c') + '[i]', 1)
    html = html.replace('var R = window.REVIEW_DATA;', 'var R = window.REVIEW_DATA; R.stages = []; R.stages_note = "Dove 渲染：此页面用于审阅，修改须通过 Dove 工作流执行。";', 1)
    fallback = 'function fallback() { var pre = document.querySelector("[data-prompt]"), r = document.createRange(); r.selectNodeContents(pre); var s = getSelection(); s.removeAllRanges(); s.addRange(r); }'
    replacement = ('function fallback() { var pre = document.querySelector("[data-prompt]"), r = document.createRange(); '
                   'r.selectNodeContents(pre); var s = getSelection(); s.removeAllRanges(); s.addRange(r); '
                   'try { if (document.execCommand("copy")) { done(); return; } } catch (e) {} '
                   'var foot = document.querySelector("[data-foot]"); '
                   'if (foot) foot.textContent = "已选中指令，请按 ⌘C 或 Ctrl+C 手动复制。"; }')
    if fallback not in html:
        raise ValueError('Review 页面复制功能模板不兼容')
    html = html.replace(fallback, replacement, 1)
    if legacy:
        html = html.replace('<div id="app"></div>', '<div style="padding:8px;background:#704900;color:white">历史版本缺少渲染快照：时间线来自当前素材准备记录，可能与成片不一致。</div><div id="app"></div>', 1)
    html = html.replace('</style></head>', '[data-act="save"], #add-tool { display:none !important; }</style></head>', 1)
    html = html.replace('var S = { lang: "en"', 'var S = { lang: "zh"', 1)
    page.write_text(html, encoding='utf-8')
    return page
