# `ffmpeg-skill` 整合验证记录

日期　2026-12-04  
对象　`docs/ffmpeg-skill整合方案.md` 的阶段 1–4  
结论　阶段 1、4 已完成；阶段 2、3 已在合成样片上完成端到端验证。主链路 `dove.py` / `minimax.py` 未新增硬依赖。

## 1. 环境与安装

| 项 | 实测 |
| --- | --- |
| 平台 | macOS（darwin 27.2.0），Apple Silicon |
| FFmpeg | 7.1.1（Homebrew） |
| Python | 3.12.4 |
| ffmpeg-skill | 4.40.5，项目内安装于 `.agents/skills/ffmpeg-skill` |
| 安装命令 | `npx --yes ffmpeg-skill@4.40.5 --dir .agents/skills` |
| 自检 | `_contract.py doctor --json`，`tools.*.usable` 全部为 `yes` |

说明：原先的全局副本 `~/.claude/skills/ffmpeg-skill` 与项目内 `.claude/skills/ffmpeg-skill` 已移除，工具仅保留在当前项目的 `.agents/skills/ffmpeg-skill`。原方案写作 `4.40.6`，npm 当前最新为 `4.40.5`；已同步修正方案 §6.1。若后续发布 4.40.6，安装后仍需重跑 doctor 并复核参数。

## 2. 阶段 1：协作约定入文档

- 新增 `skills/dove-short-video/references/ffmpeg-skill.md`：集中维护四个节点的可执行命令、初始化探测、目录红线、`clip-overrides.json` 字段、差异比对与降级策略；设计依据仍留在本文档。
- `SKILL.md` 与 `references/workflow.md` 已加入指向该 runbook 的链接。
- 未安装 `ffmpeg-skill` 时，`dove.py` / `minimax.py` 的测试与流程不依赖它。

## 3. 阶段 2：视觉验收与本地修片闭环

在 `/tmp/dove-ffmpeg-verify` 用合成样片走完整链路：两个 5 秒 1080×1920 / 30 fps 片段、两段 4 秒 48 kHz 立体声配音，经 `dove.py init/confirm/prepare/render` 产出 8 秒母版。

### 3.1 视觉抽检

| 命令 | 结果 |
| --- | --- |
| `look.py final --tiles 4x3 --safe tiktok -o inspections/v1-grid.png` | 生成 1290×1712 联系表，含时间码；可定位镜头切换与字幕位置 |
| `look.py clip --tiles 3x2 -o inspections/s01-clip.png` | 生成 6 帧联系表 |
| `check.py final --platform tiktok --content --json` | `ok=true`，`failed=0`；仅字幕轨缺失等 `WARN` |

人工查看联系表确认：`--safe tiktok` 会把 `MarginV=240` 的中文字幕标入底部 22%（422px）色块内。这与方案 §3.1 的说明一致，作为海外平台参考叠层，不作为国内规格失败项。

### 3.2 本地修片

用带原生音轨的 5 秒片段验证 `cut.py` / `fit.py`：

| 步骤 | 结果 |
| --- | --- |
| `cut.py --start 1.0 --end 4.0 --accurate`（先 `--dry-run`） | 输出 `clips/overrides/att-2-cut.mp4`，3.000s、1080×1920、30 fps、AAC 音轨保留 |
| `fit.py --duration 3.0 --method speed --fps 30`（先 `--dry-run`） | 输出 `clips/overrides/att-2-fix.mp4`，3.000s、1080×1920、30 fps、AAC 音轨保留 |
| `look.py fix --tiles 3x2` | 生成修正后联系表，可对照修正前后关键帧 |

`clip-overrides.json` 的选用与拒绝由自动化测试覆盖（见 §6）：

- 合法条目（`clips/overrides/` 内、9:16、分辨率不低于原件、覆盖计划窗口、双端 SHA-256 一致）被 `minimax.py::make_assets()` 选用，原件 SHA-256 不变。
- 指向 `clips/` 根目录或工作区外、非 9:16、分辨率更低、SHA-256 不符、缺少 `confirmed_revision`、确认版本变化但时间窗不符的条目均被拒绝。
- 确认版本变化但登记了与当前计划一致的 `window` 时允许沿用；否则要求重新登记。

- 闭环测试覆盖 `clip-overrides.json` → `minimax.py assets` → `dove.py prepare --assets --accept-duration` → `dove.py render`，最终 `manifest.json` 为“完成”且母版存在。
- 未执行真实付费重做；用户确认门禁与预算账本仍由 `minimax.py` 控制。

## 4. 阶段 3：单镜重做回归比对

在同一任务中替换第二镜画面并渲染 v2：

1. 新版 `prepare` 前记录 `PREV=outputs/demo/versions/1/final.mp4`，并把旧 `prepared.json` 备份为 `inspections/v1-prepared.json`。
2. 重新 `prepare --accept-duration` 与 `render` 生成 v2。
3. 纯旁白模式执行：

```bash
check.py outputs/demo/versions/2/final.mp4 --compare "$PREV" \
  --expect-changed 4-8 --change-floor 24 --expect-audio-changed none --json
```

结果 `ok=true`、`failed=0`：

- `change_scope` PASS：变化严格落在声明的 4.00–8.00 秒；区间外最大未变网格块为 21，低于 `--change-floor 24` 的重编码容差。
- `audio_change_scope` PASS：纯旁白模式音频 PCM 未变。
- `similarity` WARN（SSIM 0.8183）：因 4–8 秒被有意替换，属于预期信号。

原生音效模式按方案 §3.1 的“情况 2”执行：省略 `--expect-audio-changed`，以旧/新 `prepared.json` 的 `audio_sha256` 与 `probe.py` 轨长核对未改动镜头。该策略已写入 runbook。

## 5. 阶段 4：母版后置包装

以 v1 母版为起点，按推荐顺序串联（每步以上一步输出为输入）：

| 步骤 | 命令 | 结果 |
| --- | --- | --- |
| 角标 | `overlay.py --image logo.png --position top-right --platform tiktok` | `deliverables/v1/final-logo.mp4`，8.000s；logo 位于右上安全边距内 |
| 片头卡片 | `graphics.py --template hook --title "原来如此" --font-file PingFang.ttc --lang zh --write-ass inspections/v1-hook_gfx.ass` | `final-logo-hook.mp4`，8.000s；中文正常渲染，前序 logo 未丢失 |
| BGM | `audio.py --music bgm.wav --music-loop --music-volume -18 --duck --music-fade-out 3` | `final-logo-hook-bgm.mp4`，视频轨 stream-copy |
| 响度测量 | `loudness.py --measure-only --json` | `-15.0 LUFS`，真峰值 `-13.9 dBTP`，在 `-16 ~ -14 LUFS / ≤ -1 dBTP` 内 |
| 归一化（演练） | `loudness.py -I -15 --tp -2 -o ...-norm.mp4` | `-15.0 LUFS / -14.0 dBTP`；视频轨逐包 SHA-256 与输入完全一致（`-c:v copy`） |
| 交付复核 | `check.py ... --platform tiktok --content --json` | `ok=true`、`failed=0`；无视频/封装规格失败，故**未执行** `export.py` |

其他确认项：

- `deliverables/v1/` 内无散落 `_gfx.ass`；`graphics.py` 在 FFmpeg 7.1.1 + `--text-render auto` 下走 `drawtext`，未写 `.ass` 文件，符合方案预期。
- `versions/1/final.mp4` 全程未被修改，仍是 `manifest.json` 的 `latest_success`。
- 仅响度超标时才回走 `loudness.py`；本轮测量已达标，归一化仅为验证该命令。

## 6. `dove.py` 原生回哺与测试

### 6.1 2-pass `loudnorm`

`create_narration()` 先对拼接后的整条音轨做第一遍测量，再显式带回 `measured_I/TP/LRA/thresh/offset` 并设 `linear=true`；静音、短于 0.4 秒、测量值为 `-inf`/非有限或阈值异常时回退单遍。第二遍实际模式会记录到 stderr。

单遍与两遍实测对照（同一输入，`ebur128` 综合响度与真峰值）：

| 样本 | 测量值 | 单遍 | 两遍 | 第二遍模式 | 采样数保持 |
| --- | --- | --- | --- | --- | --- |
| 正弦 3s | I -15.45, TP -14.75, LRA 0.00 | -15.0 LUFS / -14.3 dBTP | -15.0 / -14.3 | dynamic（LRA=0） | 144000 → 144000 |
| 短音频 0.97s（46735 采样） | I -15.45, TP -14.75, LRA 0.00 | -15.0 / -14.3 | -15.0 / -14.3 | linear | 46735 → 46735 |
| 静音 2s | `-inf`，回退 | -70.0 / 无峰值 | -70.0 / 无峰值 | 回退单遍 | 96000 → 96000 |
| 轻音 2s | I -41.46, TP -40.77 | -15.0 / -14.3 | -15.0 / -14.3 | linear | 96000 → 96000 |
| 动态 10s（LRA 18.1） | I -9.53, TP -8.73, LRA 18.10 | -14.7 / **-6.9** | **-14.0** / **-13.0** | dynamic（LRA 超目标） | 480000 → 480000 |

结论：两遍处理在所有样本上保持采样数；LRA 超目标的动态素材上，两遍把响度拉回 -14.0 LUFS 并把真峰值从 -6.9 压到 -13.0 dBTP，单遍则明显偏离。线性不可行时滤镜自行回退 dynamic，脚本如实记录模式，不以“两遍”作为验收保证。最终成片仍通过 `ebur128` 响度/真峰值与采样数校验。

### 6.2 `preview-grid.png`

`render` 成功更新 `manifest.json` 后，以 best-effort 生成 `versions/<v>/preview-grid.png`：`fps=6/时长`（上限 30 fps）、`scale=360:640`、`tile=3x2:nb_frames=6`、`-frames:v 1`。0.1 秒（3 帧）短片仍能输出 1080×1280 联系表。预览失败只写 stderr 警告，不回滚渲染或 `latest_success`。

### 6.3 `clip-overrides.json` 加固

`minimax.py::make_assets()` 现在强制校验：

- 路径必须位于 `outputs/<task>/clips/overrides/`；
- `source_sha256` / `output_sha256` 为 64 位摘要且与文件一致；
- `confirmed_revision` 为整数；
- 修正片段为 9:16、分辨率不低于原件；
- 实测时长覆盖计划帧数；
- 确认版本变化时，只有 `window` 与当前计划 `[start, end]` 一致才沿用，否则要求重新登记。

### 6.4 测试

- 基线：46 项通过。
- 实施后：**57 项通过**（`python3 -m pytest skills/dove-short-video/tests -q`）。
- 新增覆盖：两遍参数与短/静音回退、采样数保持、短视频联系表、override 路径/画幅/分辨率/版本/时间窗/双端 SHA-256、合法 override 被选用且原件不变、render 生成 `preview-grid.png`，以及 `clip-overrides.json` → `minimax.py assets` → `dove.py prepare --assets` → `dove.py render` 的完整闭环。

## 7. 未纳入本轮验证与后续建议

- 本轮使用合成媒体，未跑真实 MiniMax / 火山付费任务；付费、账本与用户确认门禁仍由原有脚本约束。
- `export.py` 仅在视频/封装/体积规格 `FAIL` 时按需执行；本轮交付复核全部达标，因此未触发，也未验证真实平台上传规范。
- “视频号”平台需用 `--platform custom` 并人工复核上传规范，本轮未验证。
- 字幕安全区可配置化仍为评估项：当前 `MarginV=240` 与 `look.py --safe tiktok` 的 422px 口径差异已记录，未改动母版规格。
- 跨版本沿用 override 目前依赖手工登记 `window`；若后续高频使用，可在 runbook 中提供登记脚本或让 `make_assets` 自动写入签名。
