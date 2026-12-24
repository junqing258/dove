# 阿里云百炼 API 接入约定

## 配置

- 在根目录 `.env` 或进程环境设置 `DASHSCOPE_API_KEY`。
- 站点默认 `https://dashscope.aliyuncs.com`（华北 2 北京旧域名，无需业务空间前缀）。可用 `DASHSCOPE_API_BASE` 切换为 `https://dashscope-intl.aliyuncs.com`；只允许这两个官方 HTTPS 地址。密钥、模型与站点必须属于同一地域。
- 凭据只通过环境或 dotenv 读取。请求头、错误文本和产物中不得出现密钥或接口响应正文。脚本只使用非密钥字段记录请求标识与用量。

## 配音：CosyVoice HTTP SSE

- 端点：`POST https://dashscope.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer`
- 请求头：`Authorization: Bearer $DASHSCOPE_API_KEY`、`Content-Type: application/json`、`X-DashScope-SSE: enable`
- 请求体：`model`（默认 `cosyvoice-v3-flash`），`input.text`、`input.voice`、`input.format=mp3`、`input.sample_rate=24000`、`input.word_timestamp_enabled=true`，可选 `input.instruction`。
- 响应为 `event:result` / `data:{JSON}` 流。逐块解码 `output.audio.data` 的 Base64 音频并依次拼接；从 `output.sentence.words[]` 读取 `text`、`begin_time`、`end_time`（毫秒），以 `sentence.index` 分组并保留每句最后一次非空值，转换成 `timeline.map_cues` 使用的 `timestamped_words` 行。收到 `output.finish_reason == "stop"` 且音频非空、`usage.characters` 为正整数才视为完成。
- 默认音色：女声 `longwan_v3`（龙婉），男声 `longanyang`（龙安洋），均支持时间戳。可用 `settings.voice` 覆盖；`cosyvoice-v3.5-*` 没有系统音色，需使用复刻/设计音色。
- 计费：按输入计费字符数（中文 1 字计 2，其他 1），`cosyvoice-v3-flash` 单价 1 元/万字符（1e-4 元/字符）。脚本按每个字符最多 2 个计费字符预留上限，结算采用响应返回的 `usage.characters`，实际超过预留即暂停。
- 结果未知或响应不完整时保留预留并阻止重复提交；仅用户明确接受重复计费风险后，才允许写入 `unknown-retry-authorization.json` 并使用 `tts ... --retry-unknown`。

### CosyVoice SSML、多音字与实测经验

- **已验证稳定解说组合**：中文科普/技术解说场景实测 `model="cosyvoice-v2"` + `voice="longxiaochun_v2"`（龙小春）清晰稳定，建议 `speech_rate=0.90`、`volume=55`、`AudioFormat.WAV_44100HZ_MONO_16BIT`。
- **SSML 多音字锁音**：通过 `dashscope` SDK（`dashscope.audio.tts_v2.SpeechSynthesizer`）调用时，将文本用 `<speak>...</speak>` 包裹即可自动启用 SSML，使用 `<phoneme alphabet="py" ph="..."></phoneme>`（声调数字 `1–5`、空格分隔）锁定中文多音字，例如：
  - `<phoneme alphabet="py" ph="qu4 chong2">去重</phoneme>`、`<phoneme alphabet="py" ph="diao4 yong4">调用</phoneme>`、`<phoneme alphabet="py" ph="diao4">调</phoneme>接口`
  - `<phoneme alphabet="py" ph="wei1 tiao2">微调</phoneme>`、`<phoneme alphabet="py" ph="tiao2 gao1">调高</phoneme>`、`<phoneme alphabet="py" ph="bing4 xing2">并行</phoneme>`、`<phoneme alphabet="py" ph="can2 cha1">残差</phoneme>`
- **中英混读与尾部保护**：长英文术语若读糊可试拆词空格（如 `Trans former`），并避免把英文词直接放在整句末尾收尾以防尾音杂音/幻觉；原始合成音频严禁做尾部 `silenceremove`，保留完整波形仅补 `apad=pad_dur=0.12`，最后统一做 `loudnorm=I=-16:TP=-1.5:LRA=9` 并逐句试听复核。

## 视频：万相 2.7

- 端点：`POST https://dashscope.aliyuncs.com/api/v1/services/aigc/video-generation/video-synthesis`，请求头增加 `X-DashScope-Async: enable`；查询：`GET https://dashscope.aliyuncs.com/api/v1/tasks/{task_id}`。
- 文生视频 `wan2.7-t2v`：`input.prompt`，`parameters` 包含 `resolution=720P`、`ratio=9:16`、`duration`（2–15 秒整数）、`prompt_extend=false`、`watermark=false`。
- 图生视频 `wan2.7-i2v-2026-04-25`：`input.media` 数组传 `first_frame` 与可选 `last_frame`，`url` 为 `data:image/{png|jpeg|webp};base64,...`；不传 `ratio`，画面比例跟随首帧。提供尾帧时必须同时提供首帧。当前脚本只支持单片段计划的端点图。
- 不支持分镜图 `storyboard` 和角色参考图 `character_reference`（万相 2.7 图生视频协议只接受首帧/尾帧/音频/首段视频）；遇到时在提交前暂停，不编造参考图字段。
- 万相 2.7 输出有声视频；无需传入 `driving_audio` 时模型自动生成背景音乐或音效。需要纯旁白时在草稿设置 `generate_audio=false`，由 `assets` 阶段丢弃原生音轨。
- 查询响应 `output.task_status` 为 `PENDING`/`RUNNING` 时继续轮询；`SUCCEEDED` 时下载 `output.video_url`（HTTPS，24 小时有效），用 `usage.output_video_duration`（或 `usage.duration`）结算；其他终态标记为 `unknown` 并保留预留。远端任务 ID 查询窗口为 24 小时。
- 费率快照：720P 有声视频 0.6 元/秒（600000 百万分之一元/秒），按请求秒数预留，按返回时长结算，实际超过预留即暂停。

## 预检与验证

首次真实使用先执行文本分镜确认，再对单个短镜分别调用一次配音与 4 秒视频，核对实际请求、时间戳、字幕映射、视频下载与账本结算。模型、站点和密钥需属于同一地域；若返回 401/403/模型不可用，保留草稿并报告错误码，不自动重试或切换接口。
