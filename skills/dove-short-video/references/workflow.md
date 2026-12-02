# 本地工作流

从工作区根目录运行 `python3 skills/dove-short-video/scripts/dove.py --help`。所有路径均相对于当前工作区；任务 ID 仅允许字母、数字、下划线和连字符。

1. `init TASK --draft FILE` 从 JSON 保存草稿。草稿字段为 `revision`（正整数）、`input_mode`（`topic` 或 `original`）、`original_input`、`title`、`visual_style` 和 `shots`。每镜为 `{ "id": "s01", "narration": "...", "prompt": "..." }`。原文模式下所有镜的 narration 按顺序拼接必须与 original_input 完全一致。更新草稿再次使用 init，revision 必须增加。
2. 展示草稿并取得明确确认后，`confirm TASK` 固定快照。配置、声音和渲染参数应写在草稿的 `settings` 内；同版本快照不可变。此命令不会产生素材或请求网络。
3. 为每镜准备本地音频和至少一个视频片段，并建立素材描述 JSON：`{"shots":[{"id":"s01","audio":"path.wav","clips":["path.mp4"],"cues":[{"text":"原文短句","start":0,"end":2.1}]}]}`。路径相对于工作区。cues 是人工核对过的镜内秒数，文本按顺序拼接必须完全等于确认解说词；每句最多两行；字幕显示时省去每条字幕末尾的标点，句内标点和原始 cues 保留。脚本不会猜测词级时间戳。
4. `prepare TASK --assets FILE` 以 ffprobe 测音频，并按累计时间量化帧，生成时间轴；超出 30–60 秒会暂停，明确确认后用 `--accept-duration` 继续。该决定只绑定当前确认版本和音频指纹。素材描述必须包含已确认的全部分镜且顺序相同。每段画面需覆盖对应区间；多个片段按顺序使用。
5. `render TASK --font FONT` 生成新产出版本的字幕和 MP4，检查轨道、编码、尺寸、帧率、时长并全片解码，成功才更新最近成功路径。指定已安装且可合法使用的中文字体名，人工检查字幕安全区及画面质量。渲染失败不会覆盖旧成片。

MiniMax 首次生成（国内站按量试跑）：使用 `python3 skills/dove-short-video/scripts/minimax.py`：逐镜 `tts TASK SHOT`；执行 `plan TASK` 检查字幕映射和片段计划；按计划逐片段执行 `video TASK SHOT --part N --seconds N`，记录返回的尝试 ID；用 `poll TASK ATTEMPT` 查询并下载；完成后 `assets TASK` 创建素材描述，然后使用上述 prepare 和 render。超出目标时长须明确得到用户继续决定，才可用 `accept-duration TASK` 保存决定。请求失败时不要重发：已知视频 ID 用 poll 恢复；`recover-tts TASK SHOT` 可恢复已有音频和字幕下载；`reconcile TASK` 保守核对两份账本。无法确认的结果保留预留并暂停，单片段提示词重做时，先保存并确认新版本，执行 `plan TASK`，再使用 `video TASK SHOT --part N --seconds N --redo`；每任务最多两次重做，禁止自动重试。仅支持国内站及样片预算，其他站点须另行实现和验证。

固定素材、iOS/Android 播放、画面质量、响度、精确字幕外接框以及真实账号试跑均需另行验证。

## 火山引擎 Agent Plan 配音

在草稿的 `settings` 中设置 `{"tts_provider":"volcengine","voice_gender":"female"}` 或 `voice_gender: "male"`，展示并确认后按已有 `minimax.py tts TASK SHOT` 流程生成。女声默认 `zh_male_sophie_uranus_bigtts`，男声默认 `zh_male_shaonianzixin_uranus_bigtts`；显式设置 `voice` 时以该音色 ID 为准。省略设置时使用 MiniMax；每个确认版本固定其服务商和音色。设置根目录 `.env` 中的 `VOLCENGINE_API_KEY`，或通过同名环境变量注入专属 Key。Agent Plan TTS 使用专属接口 `https://openspeech.bytedance.com/api/v3/plan/tts/unidirectional`、资源 ID `seed-tts-2.0`，不得切换到普通按量接口。

火山配音成功后保留账单待核状态，记录 AFP 用量估计、响应使用量与日志 ID；人民币按公开超额后付费上界预留并计入同一批次预算，最终费用以平台账单为准。超时、错误或响应不完整保留预留并阻止重复提交。结果有音频但缺少时间戳时保留素材并暂停以人工核对字幕。现有任务更换全局音色须确认新版，现阶段配音重做尚未支持，不能绕过账本。

接口、计费和音色支持见 [Agent Plan 语音模型](https://console.volcengine.com/ark/region:cn-beijing/docs/agent-plan-personal-voice-model)、[HTTP 接口](https://docs.volcengine.com/docs/doubao-voice/http-chunked-sse-unidirectional-streaming-v3?lang=zh)、[AFP 抵扣](https://docs.volcengine.com/docs/ark/agent-plan-personal-afp-credits-billing-rules?lang=zh)、[超额后付费](https://docs.volcengine.com/docs/ark/agent-plan-personal-over-quota-postpaid-rules?lang=zh)。
