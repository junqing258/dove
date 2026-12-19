# ffmpeg-skill 协同执行手册

本文件是 `dove-short-video` 调用本地伴生工具 [`kajisho5/ffmpeg-skill`](https://github.com/kajisho5/ffmpeg-skill) 的唯一命令来源。设计依据、决策记录与验收口径见 `docs/ffmpeg-skill整合方案.md`。

`dove.py` 与 `minimax.py` 仍是唯一的状态、账本与母版来源；`ffmpeg-skill` 只在下面四个节点提供无状态的本地媒体原子能力。未安装时自动跳过，主流程不受影响。

工具生成的联系表和测量结果作为[主模型审核](model-review.md)的证据，由主模型结合实际播放作出结论并写入 `reviews/`。伴生工具缺席只跳过工具调用，不能跳过审核；主模型无法查看或试听时记录缺失项并暂停对应验收。修片、单镜重做或包装后，审核记录须绑定新文件及其 SHA-256；旧结论不能直接沿用到修改后的文件。

```text
文字分镜确认 → 配音/规划/视频生成
  ├─ 节点 1 片段与母版视觉验收      look.py / check.py
  ├─ 节点 2 本地修片救镜            probe.py / cut.py / fit.py → clip-overrides.json
  ├─ 节点 3 单镜重做回归比对        check.py --compare
  └─ 节点 4 母版后置包装与多平台交付  overlay.py / graphics.py / audio.py / loudness.py / check.py / export.py
```

## 0. 定位、初始化与工具自检

项目内安装（推荐随工作区隔离，不污染全局）：

```bash
npx --yes ffmpeg-skill@4.40.5 --dir .agents/skills
```

在工作区根目录执行定位与自检：

```bash
TASK=<task-id>
V=<version>
FFMPEG_SKILL=""
for d in .agents/skills/ffmpeg-skill \
         .claude/skills/ffmpeg-skill \
         "$HOME/.claude/skills/ffmpeg-skill" \
         "$HOME/.agents/skills/ffmpeg-skill" \
         "$HOME/.cursor/skills/ffmpeg-skill"; do
  if [ -d "$d/scripts" ]; then FFMPEG_SKILL="$d"; break; fi
done
[ -n "$FFMPEG_SKILL" ] || echo "未安装 ffmpeg-skill，按降级策略跳过"
mkdir -p "outputs/$TASK/inspections" "outputs/$TASK/clips/overrides" "outputs/$TASK/deliverables/v$V"

# 首次启用、升级后或工具报错时才运行（可写入 inspections/）
python3 "$FFMPEG_SKILL/scripts/_contract.py" doctor --json \
  > "outputs/$TASK/inspections/ffmpeg-doctor.json"
```

按 JSON 中 `tools.<name>.usable == "yes"` 判断单个工具，不要只看全局 `ok`。本手册按 `ffmpeg-skill 4.40.5` 核对；升级后先复核参数。

**目录红线**：

- `clips/` 原件、`audio/` 原件、`versions/<v>/final.mp4` 只读，禁止 `--overwrite`。
- `ffmpeg-skill` 的写入位置仅限 `inspections/`、`clips/overrides/`、`deliverables/v<v>/`。
- 所有产物显式 `-o`；不能依赖工具默认的“输入文件旁”输出。
- 派生输出可显式 `--overwrite`，但覆盖 override 后必须重新登记 SHA-256。
- 调用统一用 `--json` / `--json-brief`；覆盖或复杂滤镜链先 `--dry-run`；JSON 报告重定向到 `inspections/`。

## 1. 节点 1：片段与母版视觉验收

单镜下载后初筛：

```bash
python3 "$FFMPEG_SKILL/scripts/look.py" "outputs/$TASK/clips/<attempt-id>.mp4" \
  --tiles 3x2 -o "outputs/$TASK/inspections/<shot-id>-<attempt-id>.png" --json-brief
```

读取 PNG，与已确认首尾帧/角色参考图对照：动作主体、关键接触、首尾构图、人物漂移或穿帮。按镜头 ID 和时间点记录问题。重跑同一路径时已存在 PNG 会被拒绝，可按需 `--overwrite` 或换名。

母版渲染后全片检查：

```bash
python3 "$FFMPEG_SKILL/scripts/look.py" "outputs/$TASK/versions/$V/final.mp4" \
  --tiles 4x3 --safe tiktok \
  -o "outputs/$TASK/inspections/v$V-grid.png" --json-brief
python3 "$FFMPEG_SKILL/scripts/check.py" "outputs/$TASK/versions/$V/final.mp4" \
  --platform tiktok --content --json \
  > "outputs/$TASK/inspections/v$V-content.json" || true
```

- 核查中文字幕是否落在安全区、两行换行是否自然、相邻镜头有无异常黑屏。
- `--safe tiktok` 的底部遮挡为 22%（422px），而 `dove.py` 固定 `MarginV=240`（两行 56px 字幕约占距底 240–370px）：**把海外平台色块当作参考叠层，不作为国内规格的硬性失败项**。
- `check.py` 只检查时长、画幅、分辨率、帧率、编码、像素格式、文件大小、响度与真峰值，不检查码率、封装或安全区。存在任一 `FAIL` 时退出码为 1，自动化以 JSON 的 `ok` / `failed` 为准。
- `--content` 的黑帧/冻结/静音约达全片 95% 时长才 `FAIL`；普通淡入淡出与黑场转场通常只 `WARN`。`WARN` 交人工复核，`FAIL` 是交付拦截。
- 60 秒以上成片用 4x3 或更细网格；可疑区间加 `--at` 补帧。
- 无视觉能力的 Agent 必须说明“未做像素级视觉检查”，并把 PNG 与 MP4 交给人工。

## 2. 节点 2：本地修片救镜

含原生人声时，调用 `cut.py` 或 `fit.py --method trim` 前先按[句尾与剪切点](workflow.md#句尾与剪切点)核对源音轨，尤其是计划结束点之后的声音。可用 `silence.py INPUT --list` 定位停顿候选。默认沿用真实动作和原生环境声直接切镜，不人为冻结末帧。只有剧情明确需要定格时才用 `freeze.py INPUT --mode extend --duration SECONDS`，并回放片尾确认没有静音断层。

适用：开头/结尾冗余静止帧、动作后半段漂移但前半段可用、轻微快慢放对齐旁白、末帧短暂定格。先按 `references/workflow.md#运镜设计与验收` 判断偏差是否属于可本地修正。

```bash
python3 "$FFMPEG_SKILL/scripts/probe.py" "outputs/$TASK/clips/<attempt-id>.mp4" --json

# 1) 预检截段 → 生成真实 cut 产物
python3 "$FFMPEG_SKILL/scripts/cut.py" "outputs/$TASK/clips/<attempt-id>.mp4" \
  --start 1.2 --end 4.0 --accurate \
  -o "outputs/$TASK/clips/overrides/<attempt-id>-cut.mp4" --dry-run --json-brief
python3 "$FFMPEG_SKILL/scripts/cut.py" "outputs/$TASK/clips/<attempt-id>.mp4" \
  --start 1.2 --end 4.0 --accurate \
  -o "outputs/$TASK/clips/overrides/<attempt-id>-cut.mp4" --json-brief

# 2) 对真实 cut 产物预检变速 → 执行
python3 "$FFMPEG_SKILL/scripts/fit.py" "outputs/$TASK/clips/overrides/<attempt-id>-cut.mp4" \
  --duration 3.1 --method speed --fps 30 \
  -o "outputs/$TASK/clips/overrides/<attempt-id>-fix.mp4" --dry-run --json-brief
python3 "$FFMPEG_SKILL/scripts/fit.py" "outputs/$TASK/clips/overrides/<attempt-id>-cut.mp4" \
  --duration 3.1 --method speed --fps 30 \
  -o "outputs/$TASK/clips/overrides/<attempt-id>-fix.mp4" --json-brief
```

约束：

- 修正片段必须 9:16、分辨率不低于原件、帧率稳定（建议 `--fps 30`），实测时长不低于计划窗口/帧数；`fit.py` 目标时长建议留 `+0.1s` 余量并用 `probe.py` 复核。
- 原生音效任务必须保留有效音轨；`fit.py --method speed` 变速控制在 `0.85x–1.15x` 并复听同步；`freeze.py` 定格区间填充静音，须复核环境声断层；`reverse.py` 会连同音轨反转。
- `cut.py` / `fit.py` 不得把输出写成与输入同名；第二次加工不要直接对原件运行。
- **用户确认门禁**：先用 `look.py` 展示修正前后联系表或关键帧对比，获得用户明确同意后，才写入 `clip-overrides.json`。

登记（先计算 SHA-256）：

```bash
shasum -a 256 "outputs/$TASK/clips/<attempt-id>.mp4" \
              "outputs/$TASK/clips/overrides/<attempt-id>-fix.mp4"
```

`outputs/<task>/clip-overrides.json`：

```json
{
  "<attempt-id>": {
    "path": "outputs/<task>/clips/overrides/<attempt-id>-fix.mp4",
    "source_sha256": "<原 clips/<attempt-id>.mp4 的 64 位 SHA-256>",
    "output_sha256": "<修正片段的 64 位 SHA-256>",
    "confirmed_revision": 1,
    "window": [0, 5]
  }
}
```

- `path` 必须在 `clips/overrides/` 内；`minimax.py::make_assets()` 会校验路径、双端 SHA-256、9:16 画幅、分辨率不低于原件与计划窗口时长。
- `confirmed_revision` 是登记时的确认版本（整数）。确认版本变化后，只有 `window` 与当前计划片段的 `[start, end]` 一致时才沿用；否则须重新确认并重签该条目。
- 时间轴或该镜确认稿变化后，清空或重新登记 override，避免旧修正片段被静默沿用。

重新走闭环：

```bash
python3 skills/dove-short-video/scripts/minimax.py assets "$TASK"
python3 skills/dove-short-video/scripts/dove.py prepare "$TASK" --assets "outputs/$TASK/assets.json"
python3 skills/dove-short-video/scripts/dove.py render "$TASK" --font "<字体>"
```

成片时长按任务需求确定。

## 3. 节点 3：单镜重做后的回归比对

`dove.py prepare` 会原地覆写唯一的 `prepared.json`，`render` 会覆写 `manifest.json` 的 `latest_success`。**必须在新版 `prepare` 之前**记录旧基准：

```bash
PREV=<渲染新版前 manifest.json 的 latest_success.path 绝对路径>
mkdir -p "outputs/$TASK/inspections"
cp "outputs/$TASK/prepared.json" "outputs/$TASK/inspections/v<old>-prepared.json"
```

若未提前记录，从 `versions/` 中取版本号小于 `$V` 且存在 `final.mp4` 的最大版本，不要硬编码 `v-1`。

纯旁白模式（`settings.generate_audio=false`）：

```bash
python3 "$FFMPEG_SKILL/scripts/check.py" "outputs/$TASK/versions/$V/final.mp4" \
  --compare "$PREV" --expect-changed 12-18 --change-floor 24 \
  --expect-audio-changed none --json \
  > "outputs/$TASK/inspections/v$V-diff.json" || true
```

默认原生音效模式（`generate_audio=true`）：单镜重做会替换该镜原生音轨，且全片 `loudnorm` 重塑区间外音频。**不要传 `--expect-audio-changed`**；改用备份的 `prepared.json` 比对未改动镜头的 `audio_sha256`，并用 `probe.py` 核对轨长：

```bash
python3 "$FFMPEG_SKILL/scripts/check.py" "outputs/$TASK/versions/$V/final.mp4" \
  --compare "$PREV" --expect-changed 12-18 --change-floor 24 --json \
  > "outputs/$TASK/inspections/v$V-diff.json" || true
```

- `--change-floor` 是 1–254 的最大通道差整数，默认网格 32×18 下为 24。
- `--compare` 要求两侧总帧数一致；帧数不等直接 `not_compared` 判 `FAIL`；本地修片改变时长时只能用 `--expect-removed`。
- 目标区间外可能因重编码出现轻微像素差异，须给 `--change-floor` 留出重编码容差。
- 自动验收以 JSON 的 `ok` / `failed` 为准。

## 4. 节点 4：母版后置包装与多平台交付

以 `versions/<v>/final.mp4` 为只读母版。多项包装按下列顺序串联，每一步以上一步输出为输入；只做一项时直接用母版：

> 画面叠层（`overlay.py` / `graphics.py`）→ 音频混音（`audio.py`，视频轨无损拷贝）→ 响度校验/归一化（`loudness.py`，视频轨无损拷贝）→ `check.py` → 仅必要时 `export.py`。

### 4.1 角标水印与片头卡片

```bash
python3 "$FFMPEG_SKILL/scripts/overlay.py" "outputs/$TASK/versions/$V/final.mp4" \
  --image "<logo.png>" --position top-right --platform tiktok \
  -o "outputs/$TASK/deliverables/v$V/final-logo.mp4" --json

# 已生成 final-logo.mp4 时，graphics 的输入必须是它，否则 logo 会丢失
python3 "$FFMPEG_SKILL/scripts/graphics.py" "outputs/$TASK/deliverables/v$V/final-logo.mp4" \
  --template hook --title "<Hook 文案>" \
  --font-file "<授权中文字体路径>" --lang zh \
  --write-ass "outputs/$TASK/inspections/v$V-hook_gfx.ass" \
  -o "outputs/$TASK/deliverables/v$V/final-logo-hook.mp4" --json
```

- 避开底部字幕区（`MarginV=240`，两行约占距底 240–370px）与平台右侧互动区。
- 国内交付省略 `--platform`，按需 `--margin`（单整数、统一四边）；`--platform custom` 没有边距定义。
- `graphics.py --template hook` 不受 `--platform` 影响，主卡片垂直居中、进度条在顶部，海外分发须人工核查顶栏。
- 含中文务必传 `--font-file` 与 `--lang zh`。
- `--write-ass` 防止 `_gfx.ass` 旁路文件落进 `deliverables/`；`drawtext` 路径下不会生成 `.ass`，验收以交付目录无散落 `_gfx.ass` 为准。

### 4.2 背景音乐与自动闪避

仅适用于单旁白片的轻量后置配乐。剧情片分轨混音仍按 `references/workflow.md#剧情片分轨混音`，不对已混入现场声的母版二次闪避。

```bash
python3 "$FFMPEG_SKILL/scripts/audio.py" "outputs/$TASK/deliverables/v$V/<上一步输出>.mp4" \
  --music "<工作区内bgm路径>" --music-loop --music-volume -18 \
  --duck --music-fade-out 3 \
  -o "outputs/$TASK/deliverables/v$V/final-logo-hook-bgm.mp4" --json
```

- 只做 BGM 时输入用 `versions/$V/final.mp4`、输出改名 `final-bgm.mp4`。
- 含原生音效的母版用 `--duck` 会以整条混合轨为侧链源，环境声/动作音也可能压低 BGM；出现明显抽吸感时改用独立旁白干声或下调 `--duck-amount`。
- `--music-fade-out` 只淡出 BGM；`--fade-out` 会连同旁白淡出整条混音。
- 降噪优先作用于独立人声；不要默认对含原生音效的母版降噪，也不得覆盖 `audio/` 原件。

### 4.3 响度复核与归一化

```bash
python3 "$FFMPEG_SKILL/scripts/loudness.py" "outputs/$TASK/deliverables/v$V/final-logo-hook-bgm.mp4" \
  --measure-only --json

# 仅当超出 -16 ~ -14 LUFS 或真峰值 > -1 dBTP 时归一化（视频轨无损拷贝）
python3 "$FFMPEG_SKILL/scripts/loudness.py" "outputs/$TASK/deliverables/v$V/final-logo-hook-bgm.mp4" \
  -I -15 --tp -2 \
  -o "outputs/$TASK/deliverables/v$V/final-logo-hook-bgm-norm.mp4" --json
```

`loudness.py` 默认是 `-I -14 --tp -1`，直接跑默认参数会紧贴上限；必须显式 `-I -15 --tp -2`，不得覆盖母版。

### 4.4 平台复核与按需导出

```bash
python3 "$FFMPEG_SKILL/scripts/check.py" "outputs/$TASK/deliverables/v$V/final-logo-hook-bgm.mp4" \
  --platform tiktok --content --json \
  > "outputs/$TASK/inspections/v$V-delivery-tiktok.json" || true
```

- `dove.py render` 产物已符合 1080×1920 / 30 fps / H.264 yuv420p / AAC 48 kHz 立体声 / faststart；`audio.py` 与 `loudness.py` 默认无损拷贝视频轨。
- **仅响度或真峰值 `FAIL`**：回走 `loudness.py -I -15 --tp -2`，不要用 `export.py` 重编码视频。
- **仅画幅、分辨率、帧率、编码、像素格式或显式 `--max-mb` 体积 `FAIL`** 时才 `export.py`；平台表自带的时长/体积上限只是 `WARN`：

```bash
python3 "$FFMPEG_SKILL/scripts/export.py" "outputs/$TASK/deliverables/v$V/final-logo-hook-bgm.mp4" \
  --preset reels --no-normalize \
  -o "outputs/$TASK/deliverables/v$V/final-reels.mp4" --json
```

- “视频号”不在平台表内，用 `--platform custom --max-duration 60 --aspect 9:16 --lufs -14 --tp -1`，并人工复核上传规范；`custom` 容差较宽，最终核对 JSON 中实测 `lufs` / `tp`。

## 5. 降级策略

- **未安装 `ffmpeg-skill`**：跳过节点 1/3/4 的自动调用；节点 2 如确需本地修片，提示用户确认或改用原生 `ffmpeg`，仍遵守显式 `-o`、目录与双 SHA-256 约定。`dove.py` + `minimax.py` 不受影响。
- **无视觉能力**：即使生成了联系表也要明确告知未做像素级视觉检查；可把 `check.py --content` 的黑帧/冻结/静音数值作为辅助信号，但不能等同于视觉验收。
- **工具不可用**：以 `_contract.py doctor --json` 的 `tools.<name>.usable` 为准，必要时用原生 `ffmpeg` 完成并记录原因。

## 6. 红线

| 禁止 | 原因 |
| --- | --- |
| 用 `render.py` / `join.py` / `caption.py` 替代 `dove.py prepare/render` | 破坏任务锁、SHA-256、48 kHz 采样拼接、帧量化与原文校验 |
| 用 `caption.py --transcribe` 重写字幕 | 二次 ASR 会破坏确认稿一字不差校验 |
| 覆盖 `clips/<attempt-id>.mp4`、`audio/` 或 `versions/<v>/final.mp4` | 破坏指纹校验与失败回滚 |
| 依赖默认输出路径或在原件目录生成旁路文件 | 污染原件目录，造成资产扫描与 SHA-256 歧义 |
| 把 `ffmpeg-skill` 源码并入本 Skill | 维护负担与职责混乱 |
