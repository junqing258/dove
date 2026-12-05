# `dove-short-video` 整合 `ffmpeg-skill` 实施方案

更新日期　2026-12-04  
当前状态　已实施（阶段 1、4 完成；阶段 2、3 已用合成样片验证，见 `docs/ffmpeg-skill整合验证记录.md`）  
适用范围　`skills/dove-short-video` 与本地伴生工具 [`kajisho5/ffmpeg-skill`](https://github.com/kajisho5/ffmpeg-skill) 的协同工作流

## 1. 目标与整合原则

本方案明确 `dove-short-video` 与 `kajisho5/ffmpeg-skill` 的协同边界与落地路径。核心结论为：**采用松耦合伴生协同，不替换 `dove.py` 与 `minimax.py` 的核心编排及确定性渲染管线。**

两者职责天然互补：

| 维度 | `dove-short-video`（制片编排与母版引擎） | `ffmpeg-skill`（本地 FFmpeg 执行与自检工具箱） |
| --- | --- | --- |
| 核心角色 | 有状态的端到端制片管线（Brain + 账本 + 确定性合片） | 无状态的本地媒体原子工具（Hands + 结构化探测/验收） |
| 负责范围 | 草稿版本与确认门禁、静态分镜/首尾帧绑定、MiniMax/火山付费调用与双账本预留、48 kHz 采样级精准时间轴、确认稿原文一字不差字幕校验、`versions/<v>/final.mp4` 母版合成 | 联系表抽帧视觉检查、差异区间比对、安全防覆写的局部修片（裁切/变速/定格）、母版后置包装（BGM 闪避、降噪、水印/贴片、多平台导出与规范复核） |
| 依赖关系 | 独立运行，不强依赖 `ffmpeg-skill` | 可选伴生 Skill 或 MCP；缺席时自动降级，不阻塞主流程 |

整合须遵守四条铁律：

1. **零硬依赖**：不将 `ffmpeg-skill` 源码拷贝进 `skills/dove-short-video/`，也不在 `dove.py`/`minimax.py` 中直接 `import` 其模块。
2. **母版与原件只读**：任何 `ffmpeg-skill` 命令不得覆写 `outputs/<task-id>/clips/<attempt-id>.mp4` 原件、`audio/` 原件或已发布的 `versions/<v>/final.mp4`。`ffmpeg-skill` 不得在 `clips/` 根目录或 `versions/<v>/` 内新增衍生文件；`clips/overrides/` 是本地修片的唯一允许落点，`versions/<v>/` 内只允许 `dove.py render` 自身写出的产物（含 `final.mp4` 及其字幕、音频、分片拼接中间文件，以及阶段 4 落地后的可选 `preview-grid.png`）。所有产物必须显式 `-o` 到 `inspections/`、`clips/overrides/` 或 `deliverables/v<v>/`，禁止依赖工具默认的“输入文件旁”输出，禁止对原件或母版使用 `--overwrite`。对派生输出（`inspections/`、`clips/overrides/`、`deliverables/`）可以显式 `--overwrite`，但覆盖 override 后必须重新登记 SHA-256。
3. **账本与确认优先**：所有付费提交、确认快照、资产 SHA-256 校验仍唯一由 `dove.py` 和 `minimax.py` 控制。
4. **结构化校验闭环**：调用 `ffmpeg-skill` 时统一启用 `--json` / `--json-brief`；涉及覆盖或复杂滤镜链先用 `--dry-run` 预检；`check.py` 的 JSON 报告须重定向写入 `inspections/`，不能只留在终端。

> 命令约定：以下命令均从工作区根目录执行。先定位已安装的 `ffmpeg-skill` 目录并设置 `FFMPEG_SKILL`（按实际 Agent 环境依次检查 `.agents/skills/ffmpeg-skill`（`npx ffmpeg-skill --dir .agents/skills` 的项目内安装）、`.claude/skills/ffmpeg-skill`（`npx ffmpeg-skill --project` 的项目内安装）、`~/.claude/skills/ffmpeg-skill`、`~/.agents/skills/ffmpeg-skill`、`~/.cursor/skills/ffmpeg-skill`，或由用户显式指定，脚本位于 `$FFMPEG_SKILL/scripts/`）；新增目录先 `mkdir -p`；所有产物显式 `-o` 到任务子目录。核查本地已安装副本时执行 `python3 "$FFMPEG_SKILL/scripts/_contract.py" doctor --json`，按 `tools.<name>.usable == "yes"` 判断单工具可用性。

## 2. 架构与协同数据流

`ffmpeg-skill` 仅在四个明确节点介入。输出严格限定在任务目录的子目录；输入允许工作区内已确认素材（如 BGM、Logo、字体），但不得回写任务目录之外。

```text
文字分镜确认 (dove.py init / confirm)
    │
    ▼
配音、规划与动态视频生成 (minimax.py tts / plan / video / poll)
    │
    ├──► [节点 1：片段视觉抽检]  ffmpeg-skill look.py ──► outputs/<task>/inspections/
    │
    ├──► [节点 2：本地修片救镜]  ffmpeg-skill cut.py / fit.py
    │                            ──► outputs/<task>/clips/overrides/*.mp4
    │                            ──► 校验 SHA-256 登记至 clip-overrides.json
    ▼
素材汇总、时间轴与母版合成 (minimax.py assets → dove.py prepare / render)
    │                            ──► outputs/<task>/versions/<v>/final.mp4（只读母版）
    │
    ├──► [节点 3：母版视觉与差异验收]  ffmpeg-skill look.py / check.py --compare
    │                                  ──► outputs/<task>/inspections/
    │
    └──► [节点 4：母版后置包装]  ffmpeg-skill audio.py / overlay.py / graphics.py / export.py
                                 ──► outputs/<task>/deliverables/v<v>/*.mp4
```

## 3. 三个核心整合场景与操作规约

### 3.1 场景 A：片段与成片视觉验收（`look.py` + `check.py`）

解决当前工作流中“Agent 无法直接播放 MP4，只能依赖编码校验或完全交由人工肉眼检查”的缺口。

1. **单镜下载后初筛**：
   - `minimax.py poll` 完成后，对 `clips/<attempt-id>.mp4` 执行：
     ```bash
     mkdir -p outputs/<task>/inspections
     python3 "$FFMPEG_SKILL/scripts/look.py" outputs/<task>/clips/<attempt-id>.mp4 \
       --tiles 3x2 -o outputs/<task>/inspections/<shot-id>-<attempt-id>.png --json-brief
     ```
   - Agent 读取生成的网格联系表 PNG，与已确认的首尾帧/角色参考图对照，检查动作主体、关键接触、首尾构图、明显人物漂移或穿帮；将发现的问题按镜头 ID 和时间点记录给用户。联系表抽取区间中间帧，不能保证覆盖首尾或关键动作；另用 `--at` 抽取首尾附近及关键接触点，并记录实际审看的时间点。
   - `look.py` 不会创建输出目录，`-o` 的父目录必须先 `mkdir -p`；也不能省略 `-o`，否则默认把 `<name>_sheet.png` 写在 `clips/` 旁边，污染原件目录。重跑到同一 `inspections/` 路径时，已存在的 PNG 默认会被拒绝；联系表与 `.ass` 归档属于派生输出，可按需传 `--overwrite` 或换名（`check.py` 的 JSON 由 shell 重定向覆盖，不受此限）。
2. **母版渲染后字幕与全片检查**：
   - `dove.py render` 产出 `versions/<v>/final.mp4` 后，生成联系表，重点核查中文字幕是否落入安全区、两行换行是否自然、相邻镜头切换有无异常黑屏：
     ```bash
     mkdir -p outputs/<task>/inspections
     python3 "$FFMPEG_SKILL/scripts/look.py" outputs/<task>/versions/<v>/final.mp4 \
       --tiles 4x3 --safe tiktok \
       -o outputs/<task>/inspections/v<v>-grid.png --json-brief
     python3 "$FFMPEG_SKILL/scripts/check.py" outputs/<task>/versions/<v>/final.mp4 \
       --platform tiktok --content --json \
       > outputs/<task>/inspections/v<v>-content.json || true
     ```
   - **安全区规格差异说明**：`dove.py` 当前按 MVP 规格写死 `MarginL=96, MarginR=96, MarginV=240`（1080×1920 下两行 56px 字幕实际占据距底约 `240–370px`）；而 `ffmpeg-skill` 内置的 `tiktok` / `reels` / `shorts` 安全区下边遮挡为 `22%`（**`422px`**），`tiktok` / `reels` 右边遮挡为 `17%`（**`184px`**）。因此 `--safe tiktok` 在当前母版上必然会将字幕标入底部色块内：**应将其视为海外短片平台 UI 参考叠层，不作为现有国内规格（`MarginV=240`）的硬性失败项**；国内渠道（抖音/视频号）仍结合实际界面人工核查，若未来主要面向海外平台再评估调整 `dove.py` 字幕边距（见 §5）。
   - `check.py --platform` 校验的是时长、画幅、分辨率、帧率、编码、像素格式、色彩标签、文件大小、响度与真峰值；**不校验码率、封装或安全区**。安全区用 `look.py --safe` 叠色块或 `graphics.py` / `overlay.py --platform` 留边辅助检查；码率由 `probe.py` 读取、由 `dove.py render` 的 12 Mbps 上限保证。
   - **退出码约定**：`check.py` 只要存在任一 `FAIL` 项就会返回退出码 `1`（在 `--json` 下失败报告仍会完整输出到 `stdout` 重定向文件）。自动化脚本中应以 JSON 报告的 `ok` / `failed` 字段为准，避免 `set -e` 或 `&&` 在检查出问题时直接中断。
   - `--content` 会额外给出黑帧、冻结、静音、闪帧等行，比只看联系表更适合检查“异常黑屏”“静音尾段”这类问题。注意其阈值：黑帧与静音约达到全片 95% 时长、或整片冻结时才 `FAIL`；普通淡入淡出、黑场转场通常只触发 `WARN`（闪帧、丢帧、首帧也仅为 `WARN`）。因此 `WARN` 可作为人工复核信号，而 `FAIL` 是交付拦截项，不能以“有意转场/留白”为由跳过。
   - 60 秒以上的成片只用 3x2 时约每 10 秒才一帧，偏粗；母版改用 4x3 或更大网格，并对字幕变化点、每个切镜前后和可疑区间用 `--at` 补帧，记录审看者及覆盖时间点；未覆盖区间不能视为已通过视觉验收。
3. **单镜重做后的回归比对**：
   - **基准版本 `PREV` 与 `prepared.json` 的记录时机**：`dove.py prepare` 会原地覆写唯一的 `outputs/<task>/prepared.json`（`versions/<v>/` 不保留历史副本），`dove.py render` 成功后会直接覆写 `manifest.json` 的 `latest_success` 且不保留历史列表。因此必须在**执行新版 `dove.py prepare` 之前**，先从 `manifest.json` 读取并保存旧的 `latest_success.path` 作为 `PREV`（若未提前记录，则从 `outputs/<task>/versions/` 中查找版本号小于 `<v>` 且存在 `final.mp4` 的最大版本，不要硬编码 `versions/<v-1>`，避免命中失败渲染留下的空目录），同时将旧 `prepared.json` 备份到 `outputs/<task>/inspections/v<old>-prepared.json` 供后续核对。
   - 仅重做某一时间段（例如 `12–18 秒`）生成新版本后，按声音模式区分画面与音频差异检查（参见上游 [`check.py`](https://raw.githubusercontent.com/kajisho5/ffmpeg-skill/main/scripts/check.py)）：
     ```bash
     # 须在运行新版 dove.py prepare 之前记录旧的 latest_success.path 并备份旧 prepared.json
     PREV="<渲染新版前 manifest.json 中 latest_success.path 的绝对路径>"
     mkdir -p outputs/<task>/inspections
     cp outputs/<task>/prepared.json outputs/<task>/inspections/v<old>-prepared.json

     # 情况 1：纯旁白模式（settings.generate_audio=false），纯换画不改音频
     python3 "$FFMPEG_SKILL/scripts/check.py" outputs/<task>/versions/<v>/final.mp4 \
       --compare "$PREV" \
       --expect-changed 12-18 --change-floor 24 \
       --expect-audio-changed none \
       --json > outputs/<task>/inspections/v<v>-diff.json || true

     # 情况 2：默认原生音效模式（settings.generate_audio=true），重做单镜会同步替换该镜原生音轨，
     # 且全片 loudnorm 会重塑区间外音频；建议不传 --expect-audio-changed，仅用 check.py 检查画面变更范围，
     # 音频改用 prepare 前备份的 prepared.json 核对未改动镜头 audio_sha256 与 probe.py 轨长
     python3 "$FFMPEG_SKILL/scripts/check.py" outputs/<task>/versions/<v>/final.mp4 \
       --compare "$PREV" \
       --expect-changed 12-18 --change-floor 24 \
       --json > outputs/<task>/inspections/v<v>-diff.json || true
     ```
   - `--change-floor` 是 **1–254 的整数**，表示网格块内最大通道差值（默认随 `--change-grid` 变化），不是小数或百分比；默认网格 32×18 下的默认值就是 `24`，显式写 24 只是便于审计。
   - **`--compare` 的前置条件**：两侧总帧数必须一致；帧数不等时 `check.py` 直接以 `not_compared` 判 `FAIL`。若本地修片改变了时长，只有 `--expect-removed` 能处理被裁掉的段，不能直接比。
   - **边界说明**：
     - 画面侧：`--expect-changed` 仅按网格像素差检查画面变化范围；由于 `dove.py render` 会对全片重新编码并重烧录字幕，目标区间外可能出现编码级轻微像素差异，须用同源重编码基线确定并记录 `--change-floor` 和容差，区间外 FAIL 须复核，不能直接忽略。另独立比较总时长及逐帧时间戳；比较无法完成或发现未预期偏移时标记未通过。
     - 音频侧：在默认的原生音效模式（`generate_audio=true`）下，单镜重做视频后会重新执行 `mix_native_audio()`（每次 `minimax.py assets` 都会重写各镜的 `audio/<shot>-mix.wav`），且 `dove.py` 的 `create_narration()` 会对**整条拼接音轨**重跑 `loudnorm`；因此该时段音频必然变化，且区间外全片电平也会变。上游 `check.py` 的 `audio_change_scope` 对“声明区间外的变化”直接判 `FAIL`（不是只给 WARN），而声明整片 `0-<总时长>` 既几乎不提供有效约束、若向下取整小于实测音频轨长还会误报尾段 `FAIL`。因此情况 2 建议省略 `--expect-audio-changed`，改以 `prepare` 前备份的旧 `prepared.json` 与新版 `prepared.json` 比对未改动镜头的 `audio_sha256`（并辅以 `probe.py` 音视频轨长核对）；不要一边声明 `12-18`、一边把区间外 `FAIL` 解释为“微漂误判”（`--expect-audio-changed` 也仅在两侧总时长一致时可比）。
     - 纯旁白模式（情况 1）若音频 PCM 不变，`--expect-audio-changed none` 可以保留；自动验收仍以 JSON 的 `ok` / `failed` 为准。

> 注：网格联系表属于抽帧初筛，仅能发现抽中画面中可见的构图、人物变形与字幕溢出问题，但仍不能替代流畅度、音画细节与手机实机播放的最终人工验收。

### 3.2 场景 B：本地剪辑修正片段（`cut.py` / `fit.py` → `clip-overrides.json`）

对应 `references/workflow.md` 中“涉及关键动作或端点偏差时，先检查是否能用本地剪辑修正，再决定是否付费重做”的策略，帮助省下每任务默认 2 次的付费重做额度。

1. **适用问题**：片段开头/结尾有冗余静止帧、动作后半段漂移但前半段可用、轻微快慢放可对齐旁白节奏、末帧需要短暂定格等。
2. **操作步骤**：
   - 先用 `probe.py` 读取 `clips/<attempt-id>.mp4` 实测时长、帧率与音轨：
     ```bash
     python3 "$FFMPEG_SKILL/scripts/probe.py" outputs/<task>/clips/<attempt-id>.mp4 --json
     ```
   - 先 `--dry-run` 预检 `cut.py` 的截段点；`cut.py` 的 dry-run 不会写出文件，因此若 `fit.py` 以其尚未生成的输出为输入，上游只能按 pending input 做结构预检（时长未知，speed 因子退化为 1.0，无法验证实际变速）。要预检变速，先真实生成 cut 产物，再对其跑 `fit.py --dry-run`；确认后去掉 `--dry-run` 执行。所有输出显式 `-o` 到 `clips/overrides/`：
     ```bash
     mkdir -p outputs/<task>/clips/overrides
     # 1) 先预检截段，再生成真实 cut 产物
     python3 "$FFMPEG_SKILL/scripts/cut.py" outputs/<task>/clips/<attempt-id>.mp4 \
       --start 1.2 --end 4.0 --accurate \
       -o outputs/<task>/clips/overrides/<attempt-id>-cut.mp4 --dry-run --json-brief
     python3 "$FFMPEG_SKILL/scripts/cut.py" outputs/<task>/clips/<attempt-id>.mp4 \
       --start 1.2 --end 4.0 --accurate \
       -o outputs/<task>/clips/overrides/<attempt-id>-cut.mp4 --json-brief
     # 2) 对真实 cut 产物预检变速，确认后执行
     python3 "$FFMPEG_SKILL/scripts/fit.py" outputs/<task>/clips/overrides/<attempt-id>-cut.mp4 \
       --duration 3.1 --method speed --fps 30 \
       -o outputs/<task>/clips/overrides/<attempt-id>-fix.mp4 --dry-run --json-brief
     python3 "$FFMPEG_SKILL/scripts/fit.py" outputs/<task>/clips/overrides/<attempt-id>-cut.mp4 \
       --duration 3.1 --method speed --fps 30 \
       -o outputs/<task>/clips/overrides/<attempt-id>-fix.mp4 --json-brief
     ```
     不能依赖默认输出路径：`cut.py` / `fit.py` 默认会在输入旁边写 `<name>_cut.mp4`、`<name>_fit.mp4`，在 `clips/` 上直接运行会把旁路文件混进原件目录。对原件不使用 `--overwrite`；第二次加工不得把输出写成与输入同名（工具会拒绝）。重跑到同一个 `clips/overrides/`（或 `inspections/` 中的检查图）路径时，工具默认会拒绝已存在的输出；派生输出可显式 `--overwrite`（见 §1 铁律 2），但覆盖 override 后必须重新计算并登记 `output_sha256`。
   - 按需使用 `cut.py`（精准截段 `--accurate`）、`fit.py`（时长微调 `--method speed` / `--method trim`，建议显式加 `--fps 30`）、`freeze.py` 或 `reverse.py`。注意：`fit.py --method speed` 会通过 `atempo` 对音轨同步变速（超过 `1.15x` 上游即告警且音频长度可能略微近似漂移），原生音效片段建议将变速幅度控制在 `0.85x–1.15x` 内并复听动作音同步；`reverse.py` 会连同音轨一起反转；`freeze.py`（`--mode insert` / `--mode extend`）在定格区间内填充的是**静音**，原生音效模式下须复核声音是否匹配或出现环境声断层。
   - 确保修正后片段画幅为 9:16，分辨率不低于原件（`make_assets()` 现在会强制校验这两项，不满足直接拒绝；`dove.py render` 仍会对非 9:16 中心裁切，故先用 `probe.py` 预检更稳妥）、帧率稳定（建议 `--fps 30`，最终由 `dove.py render` 统一到 1080×1920）、实测时长 **不低于 `make_assets()` 实际裁切的计划窗口时长/帧数**（原生音效模式下等于 `part["seconds"]`；纯旁白模式下等于 `part["end"] - part["start"]` 对应的采样量化帧数，允许短于向上取整的请求秒数 `part["seconds"]`，例如 4.2s 旁白对应 `seconds=5` 时截到 4.5s 仍可覆盖）。`fit.py` 建议目标时长相对实际计划窗口留少量正余量（如 `+0.1s`）并用 `probe.py` 复核：`make_assets()` 会按计划帧数用 `-frames:v` 精准裁切，长于计划会被干净裁掉，但短于计划窗口会直接报错。
   - 新任务默认使用原生音效模式（`dove.py` 会默认 `generate_audio=true`）：修正片段必须保留有效音轨（`make_assets()` 会检查该片段确有音频流，缺音轨会直接失败）；音轨连续、时长覆盖计划窗口是建议目标——`mix_native_audio()` 对较短音轨会用 `apad` 补静音、对较长音轨用 `atrim` 截断，代码并不强制校验连续性。只有显式 `generate_audio=false` 的纯旁白任务才允许丢弃音轨。
   - **用户确认门禁（必选）**：按 `SKILL.md` 与 `references/workflow.md` 规定，本地片段替换必须经用户明确同意。先用 `look.py` 生成修正前后的联系表或关键帧对比并向用户说明改动点，获得用户明确批准后再写入 `clip-overrides.json`。
   - 计算原件与修正件的 SHA-256：
     ```bash
     shasum -a 256 outputs/<task>/clips/<attempt-id>.mp4 outputs/<task>/clips/overrides/<attempt-id>-fix.mp4
     ```
     登记到 `outputs/<task>/clip-overrides.json`：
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
     `confirmed_revision` 与 `window` 用于跨版本沿用判定：`make_assets()` 现在强制要求 `confirmed_revision` 为整数；确认版本变化后，只有 `window` 与该 part 当前的 `[start, end]` 一致时才沿用旧修正片段，否则要求重新登记（这覆盖“仅重做其他镜头、未改动镜头沿用旧 `attempt-id`”的情况）。时间轴或对应镜头确认稿变化后，必须清空或重新登记 override，避免旧修正片段被静默沿用。重新生成并覆盖同一个 override 文件时，也必须同步更新 `output_sha256`（覆盖前确认 `--overwrite` 只作用于派生输出）。
   - 重新运行以下闭环（`minimax.py` 会强制校验路径位于 `clips/overrides/`、双端 SHA-256、9:16 画幅、分辨率不低于原件与计划窗口时长；若总时长超出 30–60 秒且已获用户继续决定，执行 `dove.py prepare` 时需附带 `--accept-duration`）：
     ```bash
     python3 skills/dove-short-video/scripts/minimax.py assets <task>
     python3 skills/dove-short-video/scripts/dove.py prepare <task> --assets outputs/<task>/assets.json
     python3 skills/dove-short-video/scripts/dove.py render <task> --font <字体>
     ```
   - 注意：现有 `make_assets()` 会按 30 fps 将片段重编码为 H.264，`dove.py render` 也会进行画幅统一与字幕烧录重编码，修正片段并非无损进入母版，因此本地修片应尽量避免额外低码率压缩并按裁切、变速、原生音轨三类场景分别核验画质与时长。

### 3.3 场景 C：母版后置包装与多平台交付（`audio.py` / `overlay.py` / `graphics.py` / `export.py`）

以 `dove.py render` 产出的 `versions/<v>/final.mp4` 作为标准只读母版，补齐后置包装需求。当同一交付件需要**叠加多项包装**时，按以下推荐顺序串联，既减少视频重编码代数，又避免响度被后续混音破坏：

> **推荐串联顺序**：画面叠层（`overlay.py` / `graphics.py`）→ 音频混音（`audio.py`，视频轨无损拷贝）→ 响度校验/归一化（`loudness.py`，视频轨无损拷贝）→ 合规验收（`check.py`）→ **仅在 `check.py` 仅响度/真峰值 `FAIL` 时走 `loudness.py`，仅视频/封装/体积规格 `FAIL` 时**再跑 `export.py`。
>
> **输入约定**：每一步都必须以上一步的**输出**为输入，`versions/<v>/final.mp4` 只是链条起点；示例中的 `<上一步输出>` 按实际链条替换，只做某一项时直接用母版作为输入。`overlay.py` 与 `graphics.py` 每次都会重编码视频，串联两项就会多一代画质损失；仅需一项时不要为了“统一流程”空跑另一项。
>
> 下文按功能分节，实际执行顺序以上面的推荐顺序为准：先做画面叠层，再做音频混音。

1. **轻量背景音乐与独立音效叠轨（`audio.py`）**：
   - **与「剧情片分轨混音」的边界**：本节仅适用于**单旁白片的轻量后置配乐**。涉及多角色对白、旁白、现场声与配乐精细平衡的剧情片，仍须遵循 `references/workflow.md#剧情片分轨混音`，从独立人声轨驱动配乐闪避，不直接对已混入现场声的母版做二次闪避。
   - 在获得用户明确确认及合法音乐/音效素材后，执行 BGM 叠轨与自动闪避（BGM 短于视频时须加 `--music-loop`，否则音乐会中途结束且 `--music-fade-out` 发生在 BGM 末尾而非视频末尾；默认 `--music-volume -14`，可按素材响度微调）：
     ```bash
     mkdir -p outputs/<task>/deliverables/v<v>
     # 无前序叠层时，输入改为 outputs/<task>/versions/<v>/final.mp4，并把 -o 的 final-logo-hook-bgm.mp4 改为 final-bgm.mp4；后续 loudness/check/export 的输入同步改为 final-bgm.mp4
     python3 "$FFMPEG_SKILL/scripts/audio.py" outputs/<task>/deliverables/v<v>/<上一步输出>.mp4 \
       --music <工作区内bgm路径> --music-loop --music-volume -18 \
       --duck --music-fade-out 3 \
       -o outputs/<task>/deliverables/v<v>/final-logo-hook-bgm.mp4 --json
     ```
   - 注意：在含原生音效的母版上使用 `--duck` 时，侧链检测源是整条混合音轨（旁白 + 现场声），较大的环境声/动作音也可能触发 BGM 压低；试听若出现明显“抽吸感”，应改用独立旁白干声控制闪避或下调 `--duck-amount`。
   - `--music-fade-out 3` 只淡出 BGM，保留旁白；`--fade-out 3` 会渐变整条最终混音（包括旁白），只有确实要整片淡出时才使用。
   - 如有底噪清理需求，优先在独立人声/旁白素材上使用 `audio.py --denoise`；不要在含原生音效的母版混音上默认降噪，以免损伤动作音。注意：当前 `minimax.py` 的 `plan` / `assets` 只从账本登记的 `audio/<attempt-id>.mp3` 读取配音，没有“降噪后音频回灌”的入口；降噪后的文件**不得覆盖 `audio/` 原件**，目前也不能直接进入母版或后置交付件的默认链路。若要把降噪人声用于母版，需先扩展 `minimax.py` 支持音频覆盖并重新确认版本，这不属于本方案的四节点范围；如需对交付件降噪，须由用户明确接受动作音可能受损。
   - **响度复核门禁**：叠入 BGM 或独立音效后，须用 `loudness.py` 校验或二次归一化，确保综合响度仍落在 `-16` 至 `-14 LUFS`、真峰值 `≤ -1 dBTP`，且旁白清晰不被遮盖。仅测量时用 `--measure-only`；需要归一化时**务必显式指定 `-I -15 --tp -2`**（与 `dove.py` 一致）并显式 `-o` 到新的 deliverable，不得覆盖母版——上游 `loudness.py` 默认值是 `-I -14.0 --tp -1.0`，直接去掉 `--measure-only` 跑默认参数会紧贴上限，经 AAC 重编码后容易超出 `-14 LUFS` 或 `-1 dBTP`。`loudness.py` 默认无损拷贝视频轨（`-c:v copy`）并写 `+faststart`，不会增加视频重编码代数；`-I -15 --tp -2` 同时也落在 TikTok/Reels/Shorts 的 `-14 ± 2 LUFS`、`≤ -1 dBTP` 范围内：
     ```bash
     # 1) 仅测量；输入用上一步 audio.py 的输出（若只做 BGM，改为 final-bgm.mp4）
     python3 "$FFMPEG_SKILL/scripts/loudness.py" outputs/<task>/deliverables/v<v>/final-logo-hook-bgm.mp4 \
       --measure-only --json

     # 2) 若超出 -16 ~ -14 LUFS 或 > -1 dBTP，按 -15 LUFS / -2 dBTP 归一化（视频轨无损拷贝）
     python3 "$FFMPEG_SKILL/scripts/loudness.py" outputs/<task>/deliverables/v<v>/final-logo-hook-bgm.mp4 \
       -I -15 --tp -2 \
       -o outputs/<task>/deliverables/v<v>/final-logo-hook-bgm-norm.mp4 --json
     ```
2. **角标水印与片头卡片（`overlay.py` / `graphics.py`）**：
   - 按用户要求叠加品牌 Logo 水印或片头卡片，注意避开底部字幕实际占用区（`dove.py` 设定 `MarginV=240` 为下沿起算，两行 56px 字幕约占距底 `240–370px`）及平台右侧互动区：
     ```bash
     mkdir -p outputs/<task>/deliverables/v<v> outputs/<task>/inspections
     # 海外渠道角标可加 --platform tiktok；国内交付省略 --platform，按需传 --margin <px>
     python3 "$FFMPEG_SKILL/scripts/overlay.py" outputs/<task>/versions/<v>/final.mp4 \
       --image <logo.png> --position top-right --platform tiktok \
       -o outputs/<task>/deliverables/v<v>/final-logo.mp4 --json
     # 若已生成 final-logo.mp4，graphics 的输入必须是它，而不是母版；否则 logo 会被覆盖丢失
     python3 "$FFMPEG_SKILL/scripts/graphics.py" outputs/<task>/deliverables/v<v>/final-logo.mp4 \
       --template hook --title "<Hook 文案>" \
       --font-file <授权中文字体路径> --lang zh \
       --write-ass outputs/<task>/inspections/v<v>-hook_gfx.ass \
       -o outputs/<task>/deliverables/v<v>/final-logo-hook.mp4 --json
     ```
   - **安全区与边距行为边界**：`overlay.py` 以及 `graphics.py` 的角落/边缘模板（如 `lower-third`、`chapter`、`bug`、`sticker`、`meme`）传入 `--platform tiktok/reels/shorts` 时会按该平台安全区逐边留边（例如 `--platform tiktok` 顶部留 `12.5%` 约 `240px`、底部留 `22%` 约 `422px`、右侧留 `17%` 约 `184px`），但仍须人工复核底部字幕区。注意两点：① **`graphics.py --template hook` 不受 `--platform` 边距影响**，其主卡片固定垂直居中（`y=H/2`）、倒计时进度条画在顶部 `y=0`，海外分发时须人工核查顶栏是否遮挡进度条；② **`--platform custom` 在 `overlay.py` / `graphics.py` 中没有 `frame` 边距定义（实际为空操作）**，且任何显式 `--margin <px>` 都会覆盖 `--platform` 并统一作用于四边（单整数，非分边边距）——因此国内交付直接省略 `--platform`，按需用 `--margin <px>`（或 `--brand`）控制边距即可。卡片或水印含中文时，务必传 `--font-file`（及 `graphics.py` 的 `--lang zh`），避免回退到 `DejaVu Sans` 出现中文方块。
   - `graphics.py` 走 libass 渲染路径时会默认在 `-o` 同目录生成 `<output stem>_gfx.ass` 旁路文件，须显式传 `--write-ass outputs/<task>/inspections/...` 作为防污染护栏，避免把中间 `.ass` 混入 `deliverables/v<v>/`（同样不得省略 `-o`，以免写入 `versions/<v>/`）。注意在默认 `--text-render auto` 与 FFmpeg 7.x 下，不含 emoji 的纯中文实际走 `drawtext` 路径，不会写出 `.ass` 文件（仅含 emoji、复杂排版脚本、FFmpeg 8.0–8.1.0 多行换行 bug 或显式 `--text-render ass` 时才会写出）；验收时以“`deliverables/v<v>/` 下无散落 `_gfx.ass`”为准，不把 `inspections/` 中存在 `.ass` 作为必选条件（除非显式 `--text-render ass`）。
3. **多平台规格复核与按需导出（`check.py` / `export.py`）**：
   - 需要分发至 TikTok / Reels / Shorts 等渠道时，先用 `check.py --platform` 检查时长、画幅、分辨率、帧率、编码、像素格式、文件大小、响度与真峰值：
     ```bash
     mkdir -p outputs/<task>/inspections
     # 输入用链条上一步的输出（如做了归一化则用 final-logo-hook-bgm-norm.mp4；若只做 BGM，改为 final-bgm.mp4）
     python3 "$FFMPEG_SKILL/scripts/check.py" outputs/<task>/deliverables/v<v>/final-logo-hook-bgm.mp4 \
       --platform tiktok --content --json \
       > outputs/<task>/inspections/v<v>-delivery-tiktok.json || true
     ```
   - **避免多余视频重编码**：`dove.py render` 产物本身已符合 TikTok / Reels / Shorts 的 `1080×1920`、`30 fps`、H.264 `yuv420p`、AAC 48 kHz 立体声、`+faststart` 规格；`audio.py` 与 `loudness.py` 默认无损拷贝视频轨。按 `check.py` 失败项分类处理：
     - **仅响度或真峰值 `FAIL`**（视频规格均 `PASS`）：回走 `loudness.py -I -15 --tp -2`（视频轨无损拷贝），**不要**跑 `export.py` 白白重编码视频（更不要对响度 `FAIL` 跑 `export.py --no-normalize`）。
     - **仅当画幅、分辨率、帧率、编码、像素格式或显式 `--max-mb` 后的体积等视频/封装规格 `FAIL` 时**，才执行 `export.py`；平台表自带的时长/体积上限默认只是 `WARN`，不会触发 `FAIL`，需要结合 `warnings` 行单独判断。`export.py` 4.0+ 平台预设默认开启 `--normalize`，若此前已用 `loudness.py` 验收过响度，可加 `--no-normalize` 避免二次改动音频：
     ```bash
     # 仅在 check.py 发现视频/封装/体积规格不符时按需执行；输入用链条上一步的输出
     python3 "$FFMPEG_SKILL/scripts/export.py" outputs/<task>/deliverables/v<v>/final-logo-hook-bgm.mp4 \
       --preset reels --no-normalize \
       -o outputs/<task>/deliverables/v<v>/final-reels.mp4 --json
     ```
   - `check.py` **不检查码率、封装格式或安全区**；它返回的是编码/像素格式/画幅/帧率/时长/文件大小/响度/真峰值行。安全区用 `look.py --safe <platform>` 或 `overlay.py`/`graphics.py --platform` 辅助检查；码率用 `probe.py` 读取，并由 `dove.py render` 的 12 Mbps 上限保证。另外，`--content` 的黑帧/冻结/静音/闪帧行需按阈值判断：黑帧与静音约达到全片 95% 时长、或整片冻结时才 `FAIL`；普通淡入淡出、黑场转场通常只触发 `WARN`（闪帧、丢帧、首帧也仅为 `WARN`）。因此 `WARN` 可作为人工复核信号，而 `FAIL` 是交付拦截项，不能以“有意转场/留白”为由跳过。
   - “视频号”不在 `ffmpeg-skill` 的平台表内，不能直接写 `--platform 视频号`。需要按该渠道验收时，用 `--platform custom --max-duration 60 --aspect 9:16 --lufs -14 --tp -1`，并人工复核该渠道当前的上传规范；注意上游 `custom` 预设固定采用 `±2.0 LU` 与 `+0.1 dB` 真峰值容差（会放行 `-16 ~ -12 LUFS`），比 `dove` 自身的 `-16 ~ -14 LUFS / ≤ -1 dBTP` 宽松，最终仍须核对 JSON 中实测的 `lufs`/`tp` 数值。仅在需要改规格时选择可用的 `export.py --preset` 或单独编码。

## 4. 明确禁止整合与替换的红线

| 禁止事项 | 原因 |
| --- | --- |
| 用 `ffmpeg-skill` 的 `render.py` / `join.py` / `caption.py` 替代 `dove.py prepare/render` | `dove.py` 强制保证任务独占锁、资产 SHA-256 一致、48 kHz 解码采样数一致的音频拼接、30 fps 累计帧量化及确认稿原文一字不差，替换会破坏核心不变量与版本回滚机制 |
| 用 `caption.py --transcribe`（本地 ASR，Whisper/Parakeet 等）重写字幕 | `dove-short-video` 原文模式要求 100% 保留确认稿文本，已有 MiniMax/火山词级时间戳，二次 ASR 转写易引入错别字导致原稿校验失败 |
| 用 `ffmpeg-skill` 直接覆盖 `clips/<attempt-id>.mp4`、`audio/` 或 `versions/<v>/final.mp4` | 会破坏 `prepared.json` 与 `clip-overrides.json` 的 SHA-256 指纹校验，破坏失败回退到最近成功版本的安全保障 |
| 依赖默认输出路径，或在 `clips/` 根目录、`versions/<v>/` 内生成 `_cut` / `_fit` / `_audio` / `_sheet` 等旁路文件 | 会污染原件目录，破坏“原片与母版只读”的目录约定，并使后续资产扫描和 SHA-256 校验产生歧义 |
| 将 `ffmpeg-skill` 代码并入 `skills/dove-short-video/` 仓库 | `ffmpeg-skill` 包含 40+ 独立工具与发版周期，硬合并会造成维护负担和职责混乱 |

## 5. 回哺 `dove.py` 的原生改进（独立受益）

即使在未安装 `ffmpeg-skill` 的环境中，也建议吸收其经过验证的 FFmpeg 工程实践并评估以下原生增强，直接改进 `dove.py`：

1. **评估并按基线引入 2-pass `loudnorm`**：
   - 现状与边界：`dove.py` 的 `create_narration()` 当前使用单遍动态 `loudnorm=I=-15:TP=-2:LRA=11`。根据 [FFmpeg `loudnorm` 文档](https://ffmpeg.org/ffmpeg-filters.html#loudnorm)，即使启用 2-pass 与 `linear=true`，当实测 `LRA` 超出目标 `LRA` 或线性增益会导致真峰值超过目标 `TP` 时，滤镜仍会自动回退为 `dynamic` 模式；此外全静音或极短素材（短于 EBU R128 积分窗）的第一遍测量值可能返回 `-inf` 等异常结果，不能把两遍处理当作必然满足验收的保证。
   - 改进路径：先建立覆盖常规时长、短音频（含现有单测 `tests/test_audio_timeline.py` 中 0.97 秒 / 46735 采样且强制零采样误差的必过用例）、长静音留白及原生音效混音的可复现样本集与单遍基线数据；两遍实现须显式把第一遍 JSON 的 `measured_I`、`measured_TP`、`measured_LRA`、`measured_thresh`、`offset` 传回第二遍并设 `linear=true`，对 `-inf`、`0`、极短或全静音素材单独分支，并记录第二遍实际 `normalization_type`（`linear` 或 `dynamic`）。第二遍仍须保持输入/输出采样数一致，沿用现有 `aresample` / `asetpts` 与采样数断言。
   - 最终仍以成片 `ebur128` 综合响度（`-16 ~ -14 LUFS`）、真峰值（`≤ -1 dBTP`；脚本读取 ebur128 的 dBFS 真峰值并按同一阈值校验）与精确采样数验证为准。
2. **原生可选联系表输出**：
   - `dove.py render` 成功写出 `final.mp4` 并更新 `manifest.json` 之后，再以 best-effort 方式输出一张低成本的 `versions/<v>/preview-grid.png`（基于 FFmpeg `fps` + `scale=360:640` + `tile=3x2` 并显式加 `-frames:v 1`，先缩放再拼图生成 `1080×1280` 轻量预览，同时处理极短视频不足 6 帧的边界，避免直接拼接 1080×1920 原帧产出十几 MB 的 `3240×3840` 大图），使无 `ffmpeg-skill` 的环境也具备基础的视觉抽检能力。预览生成失败只记录警告，不得回滚已成功的渲染或影响 `latest_success`。
3. **（按需评估）字幕安全区边距可配置化**：
   - 当前 `dove.py` 固定使用 `MarginV=240, MarginR=96`（适配 MVP 规格）。若后续高频面向 TikTok / Reels / Shorts 分发，可在草稿 `settings` 中评估引入可选的字幕安全区预设，避免与 `look.py --safe <platform>` 的视觉验收口径长期分裂。上游安全区中底部遮挡三者均为 `22%`（`422px`）；右侧 TikTok / Reels 为 `17%`（`184px`），Shorts 为 `15%`（`162px`）。

## 6. 环境配置、降级策略与目录约定

### 6.1 安装与环境探测

- **运行门槛**：上游 `ffmpeg-skill` 3.0+ 要求 **FFmpeg ≥ 6.1** 与 **Python ≥ 3.10**（低于门槛会被拒绝）；4.38+ 起 Python 3.10 会额外给出弃用警告，建议使用 3.11+。在 macOS 上若使用 Homebrew 的 `ffmpeg-full`（keg-only），需确认 `PATH` 指向包含 `drawtext` / `ass` / `subtitles` 滤镜的 `ffmpeg` 二进制。缺少 `drawtext` 时 `look.py` 的时间码戳不可用（可加 `--no-timecode` 继续生成联系表）；`graphics.py` 则需按 `--text-render` 所选路径及 `_contract.py doctor` 返回的 `tools.graphics.usable` 判断是否可用。
- **验证基线**：本方案中的工具名、参数与行为按 **`ffmpeg-skill 4.40.5`**（npm 当前最新版）核对。建议用 `npx ffmpeg-skill@4.40.5`（或等价固定版本）安装，并在首次启用/升级后运行 `_contract.py doctor --json`；若升级到更高版本，先复核本文引用的参数（尤其是 `check.py --expect-audio-changed`、`--json-brief`、`export.py --no-normalize`、`graphics.py --write-ass`）。
- **安装与路径发现**：
  - 安装到当前项目的 `.agents/`（推荐随工作区隔离）：`npx ffmpeg-skill --dir .agents/skills`（安装至 `./.agents/skills/ffmpeg-skill`）；
  - 安装到当前项目的 `.claude/`：`npx ffmpeg-skill --project`（安装至 `./.claude/skills/ffmpeg-skill`）；
  - 仅安装给 Claude Code（全局）：`npx ffmpeg-skill`（默认安装至 `~/.claude/skills/ffmpeg-skill`）；
  - 安装给 Codex / Antigravity（全局）：`npx ffmpeg-skill --codex`（安装至 `~/.agents/skills/ffmpeg-skill`）；
  - 安装给 Cursor（全局）：`npx ffmpeg-skill --cursor`（安装至 `~/.cursor/skills/ffmpeg-skill`）；
  - 全部安装用 `npx ffmpeg-skill --all`，一键安装并自检用 `npx ffmpeg-skill setup`。
  - 上述安装命令实施时均应固定版本（例如 `npx ffmpeg-skill@4.40.5 --dir .agents/skills`）。从仓库根目录可执行 `export FFMPEG_SKILL="$PWD/.agents/skills/ffmpeg-skill"`，再用 `test -f "$FFMPEG_SKILL/scripts/look.py"` 确认；其他环境按实际安装位置设置。升级后重新验收示例命令。
- 若不想让安装器调用 brew/apt，使用 `npx ffmpeg-skill setup --no-ffmpeg`，自行安装 FFmpeg 后重跑自检。
- **本地副本自检**：仅在首次启用、升级后或工具报错时运行 `python3 "$FFMPEG_SKILL/scripts/_contract.py" doctor --json` 核查**当前已安装副本**的依赖（注意：`npx ffmpeg-skill doctor --json` 检查的是 npm 拉取的包，未必与本地固定版本一致）。按返回 JSON 中的 `tools.<name>.usable == "yes"` 判断单个工具是否可用（该值为 `yes` / `no` / `unknown` 字符串），而非仅看全局 `ok`；例如缺少 `libvidstab` 不影响 `look.py`、`cut.py`、`audio.py`、`check.py`。

### 6.2 缺失降级策略

- **未安装 `ffmpeg-skill`**：跳过场景 A/C 的自动调用；场景 B 如确需本地修片则提示用户确认或由原生 `ffmpeg` 处理；主链路 `dove.py` + `minimax.py` 不受任何影响。即使改用原生 `ffmpeg`，仍须遵守 §3.2 的显式 `-o`、目录与双 SHA-256 约定。
- **当前 Agent 无视觉能力**：即使生成了 `look.py` 联系表 PNG，也须明确告知用户“未进行像素级视觉检查”，把联系表路径与 MP4 路径一并交由人工审看；可同时用 `check.py --content` 的黑帧/冻结/静音/闪帧数值行作为替代信号，但不能把数值通过等同于视觉验收。

### 6.3 任务目录产物增量约定

在现有 `outputs/<task-id>/` 结构下，新增以下非破坏性目录。所有新增目录均须先 `mkdir -p`；`clips/` 的只读对象是 `<attempt-id>.mp4` 原件，除 `minimax.py` 自身写出的 `*-trim.mp4`、`<attempt-id>.json` 与 `clips/overrides/` 外，不得在 `clips/` 内新增文件；`versions/<N>/` 内只允许 `dove.py` 自身写出的产物（`final.mp4`、字幕/音频/分片拼接中间文件，以及阶段 4 落地后的可选 `preview-grid.png`）。

| 路径 | 职责 | 是否影响 `manifest.json` |
| --- | --- | --- |
| `outputs/<task-id>/inspections/` | 存放 `look.py` 联系表 PNG、`check.py` JSON 报告（`--json > 文件` 重定向写入）、`prepare` 前备份的旧 `prepared.json` 快照及 `graphics.py --write-ass` 归档的中间 `.ass` 文件（目录需先创建） | 否（不参与账本与母版；重跑时可对派生文件使用 `--overwrite`） |
| `outputs/<task-id>/clips/overrides/` | 存放 `cut.py`/`fit.py` 产出的本地修正片段（`clips/` 内唯一允许的 ffmpeg-skill 写入位置） | 仅在人工/确认后写入 `clip-overrides.json` 时经 `minimax.py assets` 纳入；覆盖同一输出后必须重新登记 SHA-256 |
| `outputs/<task-id>/deliverables/v<N>/` | 基于只读母版 `versions/<N>/final.mp4` 或链条上一步交付件衍生的 BGM/水印/平台分发版本 | 否（`latest_success` 仍指向 `versions/<N>/final.mp4` 母版） |

## 7. 实施步骤与验收标准

| 阶段 | 工作内容 | 完成标准 |
| --- | --- | --- |
| 1. 协作约定入文档 | 建议新增 `references/ffmpeg-skill.md` 作为执行期 runbook（本文档保留设计依据、决策记录与验收口径；可执行命令集中在一处维护，避免双份漂移），并在 `skills/dove-short-video/SKILL.md` 与 `references/workflow.md` 放置链接；写清四个节点（三个场景）、显式 `-o` / `mkdir -p` / `--write-ass` 约定、目录约束、用户确认门禁、与“剧情片分轨混音”的边界、降级规则与红线 | 文档清晰列出四个节点与降级规则，且未安装 `ffmpeg-skill` 时测试与原有流程 100% 通过 |
| 2. 视觉验收与本地修片闭环 | 安装 `ffmpeg-skill` 并通过 `_contract.py doctor --json` 核验本地副本；用样片分别验证 `look.py` 联系表生成、裁切/变速（含 `--fps 30`、原生音效 `0.85x–1.15x` 变速复听与实际窗口时长余量）/原生音轨三类 `cut.py`/`fit.py` 修片（显式 `-o`，先 `--dry-run`），经用户明确同意后写入 `clip-overrides.json` 并走完 `minimax.py assets` → `dove.py prepare --assets` → `dove.py render` 成片 | 联系表可定位画面与字幕问题（明确区分海外安全区参考与国内 `MarginV=240` 规格）；修正片段经用户确认并通过 SHA-256 校验被正确选用、原件未被篡改、画幅为 9:16、时长不低于实际计划窗口/帧数且画质与声画同步符合约定；单镜重做回归在 `dove.py prepare` 前记录 `PREV` 并快照旧 `prepared.json`，完成画面差异（含 `--change-floor` 整数容差）、按声音模式区分的音频校验（纯旁白 `--expect-audio-changed none`；原生音效以快照前后的 `prepared.json` 指纹与 `probe.py` 轨长核对） |
| 3. 母版后置包装验收 | 从 `versions/<v>/final.mp4` 开始，按推荐串联顺序试跑 `overlay.py` / `graphics.py`（带 `--font-file` / `--lang zh` / `--write-ass`；国内交付省略 `--platform` 按需传 `--margin`）、`audio.py --music --music-loop --duck --music-fade-out` 生成 `deliverables/v<v>/` 产物（每一步以上一步的输出为输入，只做单项时直接以母版为输入），`loudness.py` 复测并在超标时以 `-I -15 --tp -2` 归一化（无损拷贝视频轨），`check.py` 验收并确认视频规格合规时跳过多余 `export.py` 重编码 | 交付件实测响度符合 `-16 ~ -14 LUFS`、真峰值 `≤ -1 dBTP`、旁白清晰；含原生音效样片经听验确认闪避效果（主音轨电平可由音效触发，并非旁白识别）；`deliverables/v<v>/` 无散落 `_gfx.ass` 中间文件（`drawtext` 路径下不强求 `inspections/` 必存 `.ass`）；串联叠层未丢失前序图层；仅响度超标时未触发多余视频重编码；`versions/<v>/final.mp4` 哈希保持不变 |
| 4. `dove.py` 原生回哺 | 建立短音频（含现有 `test_audio_timeline.py` 的 0.97s 零采样误差用例）、含静音与原生混音可复现样本及单遍基线，评估带边界处理的 2-pass `loudnorm`，仅在基线对照证明收益且不破坏时间轴后实施（显式传回第一遍测量值、保留采样数，附单元测试），可选附带先缩放再拼图的 `preview-grid.png`（带 `-frames:v 1` 与短片边界处理）与字幕安全区可配置评估；同时在 `minimax.py::make_assets()` 中评估加固 `clip-overrides.json`：把 override 路径限制到 `clips/overrides/`、补齐 9:16 画幅校验，并明确 `confirmed_revision` 校验与“仅重做其他镜头时沿用旧 `attempt-id`”的策略（显式重签或按镜头窗口/配置失效） | 产出基线与两遍实测对照（含测量值、实际 `linear`/`dynamic` 模式及静音/极短素材边界处理）；现有及新增单元测试全绿，最终成片实测响度、真峰值与采样数，异常素材不达标时明确报告而非保证全部通过；override 路径、9:16 画幅与跨版本失效策略按既定口径通过单测验证 |
