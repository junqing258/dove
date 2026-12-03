# 本地工作流

从工作区根目录运行 `python3 skills/dove-short-video/scripts/dove.py --help`。所有路径均相对于当前工作区；任务 ID 仅允许字母、数字、下划线和连字符。

1. 为每镜按下方“运镜设计与验收”设计画面与运动，并写入 `prompt`。`init TASK --draft FILE` 从 JSON 保存草稿。草稿字段为 `revision`（正整数）、`input_mode`（`topic` 或 `original`）、`original_input`、`title`、`visual_style` 和 `shots`。每镜为 `{ "id": "s01", "narration": "...", "prompt": "..." }`。原文模式下所有镜的 narration 按顺序拼接必须与 original_input 完全一致。更新草稿再次使用 init，revision 必须增加。
2. 展示草稿并取得明确确认后，`confirm TASK` 固定快照。配置、声音和渲染参数应写在草稿的 `settings` 内；同版本快照不可变。此命令不会产生素材或请求网络。
3. 按下方“静态分镜图”准备并确认每镜图片，保存含图片路径和摘要的新版本草稿并确认。然后为每镜准备本地音频和至少一个视频片段，并建立素材描述 JSON：`{"shots":[{"id":"s01","audio":"path.wav","clips":["path.mp4"],"cues":[{"text":"原文短句","start":0,"end":2.1}]}]}`。路径相对于工作区。cues 是人工核对过的镜内秒数，文本按顺序拼接必须完全等于确认解说词；每句最多两行；字幕显示时省去每条字幕末尾的标点，句内标点和原始 cues 保留。脚本不会猜测词级时间戳。
4. `prepare TASK --assets FILE` 以 ffprobe 测音频，并按累计时间量化帧，生成时间轴；超出 30–60 秒会暂停，明确确认后用 `--accept-duration` 继续。该决定只绑定当前确认版本和音频指纹。素材描述必须包含已确认的全部分镜且顺序相同。每段画面需覆盖对应区间；多个片段按顺序使用。
5. `render TASK --font FONT` 生成新产出版本的字幕和 MP4，检查轨道、编码、尺寸、帧率、时长并全片解码，成功才更新最近成功路径。指定已安装且可合法使用的中文字体名，人工检查字幕安全区及画面质量。渲染失败不会覆盖旧成片。

MiniMax 首次生成（国内站按量试跑）：使用 `python3 skills/dove-short-video/scripts/minimax.py`：逐镜 `tts TASK SHOT`；执行 `plan TASK` 检查字幕映射和片段计划；按计划逐片段执行 `video TASK SHOT --part N --seconds N`，记录返回的尝试 ID；用 `poll TASK ATTEMPT` 查询并下载；完成后 `assets TASK` 创建素材描述，然后使用上述 prepare 和 render。超出目标时长须明确得到用户继续决定，才可用 `accept-duration TASK` 保存决定。请求失败时不要重发：已知视频 ID 用 poll 恢复；`recover-tts TASK SHOT` 可恢复已有音频和字幕下载；`reconcile TASK` 保守核对两份账本。无法确认的结果保留预留并暂停，单片段提示词重做时，先保存并确认新版本，执行 `plan TASK`，再使用 `video TASK SHOT --part N --seconds N --redo`；每任务最多两次重做，禁止自动重试。仅支持国内站及样片预算，其他站点须另行实现和验证。

固定素材、iOS/Android 播放、画面质量、响度、精确字幕外接框以及真实账号试跑均需另行验证。

## 运镜设计与验收

1. 编写文字分镜时，为每镜确定景别与起始构图、主体及其可见动作、镜头运动的类型与方向、相对速度、结束构图，以及与相邻镜头的衔接。静止镜头明确写“固定机位”；根据叙事选择推、拉、跟、摇等方式，避免无目的的镜头运动。动作和运镜须能在预估旁白时长内完成；实际时长以配音计划为准。
2. 将以上信息写入该镜已有的 `prompt`，与解说和镜头 ID 一同展示并确认；这是视频脚本实际发送的字段，不新增只供展示的运镜字段。示例：`中景，悟空抡棒冲向天兵；镜头从侧面平稳跟拍，结尾缓慢拉远露出天兵阵列。` 静态分镜图体现计划中的代表构图，图像本身不能证明运动效果。
3. 下载动态片段后，逐段播放并检查主体动作是否与旁白对应、实际镜头运动的方向和速度是否符合设计、有无突兀抖动或主体出框；连看相邻镜头，检查切换是否连贯。记录有偏差的镜头 ID 和具体问题。静帧、文件可解码和编码参数检查不等同运动验收。
4. 运镜不合格时，先检查是否可以通过本地裁切或已有片段修正；需要重新生成时，按已确认的重做流程及预算约束处理。无法修正的偏差在交付时明确说明。局部运镜修改写入相应镜头 `prompt` 并保存新版；改变全片节奏或统一风格时展示整版并确认。

## 静态分镜图

1. 文字分镜获确认后，当前 Codex 使用可用的图像生成工具，为每个 `shot.id` 生成一张对应场景、主体与构图的独立竖屏图片；图片不包含字幕或可读文字。保持角色设定与视觉风格一致，角色参考图可作为生成图片的参考。也可接收用户或其他会话 Agent 生成的图片；交接至少包含任务 ID、已确认草稿版本、镜头 ID、文件路径和生成时使用的角色造型及画面描述。使用其他 Agent 时，遵守当前环境的会话与委派规则，不假设其他会话能访问此会话。
2. 将每张图片保存到 `outputs/TASK/storyboards/`，按镜头 ID 命名；核对完整性、图片内容、角色、画幅和画质，检查错误文字或变形。外部会话交付的图片也须由当前会话逐张查看，不接受只有路径而未核验内容的交接。若图片工具不可用或图片无法取得，报告缺失镜头并暂停该流程，不以文字冒充分镜图。
3. 为每镜生成本地 SHA-256，将 `{"path":"outputs/TASK/storyboards/s01.png","sha256":"64位摘要"}` 写入该镜的 `storyboard`；在 `settings` 加入 `"storyboard_required":true`。创建递增版本，向用户逐镜展示图片与镜头 ID，说明人物造型和画面；明确确认后用 `confirm TASK` 固定该版本。修改图片或分镜后重新保存和确认对应版本。旧任务未指定 `storyboard_required` 时按旧流程续做。
4. 视频请求同时传入该镜分镜图与可选角色图，均为 MiniMax `reference_image`；提示词区分角色身份参考与场景构图参考。它们是视觉参考，不是视频首帧，不能保证构图或角色完全一致。当前每镜最多两张输入图，遵守既有预算、时间轴和重做限制；生成后逐镜复查并报告偏差。

## 角色一致性

适用于同一角色出现在两个或以上镜头的任务：

1. 在草稿的 `visual_style` 中为每位主要角色写一份固定造型描述，明确面部与毛发、体型、头饰、服装配色和轮廓、显著道具；仅在剧情要求变化时说明变化发生在哪些镜头。随分镜一起展示并确认。`visual_style` 会由现有脚本加到每次视频请求中；镜头 `prompt` 写清出现的角色、动作和构图，不能使用与固定造型冲突的描述。保存草稿前逐镜检查。
2. 优先准备一张清晰的本地角色参考图，并与分镜一同展示确认。在草稿 `settings.character_reference` 中写入 `{"path":"outputs/TASK/reference.png","sha256":"图片的 SHA-256","shot_ids":["s01","s02"]}`，分镜列表只包含该角色出现的镜头。图片保存于工作区，支持 PNG、JPEG、WebP，宽高均为 256–5760 像素，宽高比为 0.4–2.5，文件不超过 30 MB。用 `shasum -a 256 图片路径` 获取摘要。生成时脚本验证摘要与尺寸，并将图片作为 MiniMax `reference_image` 随每个指定镜头提交；未指定参考图的旧稿仍走文生视频。更换图片必须创建并确认新版草稿。
   当前支持每个任务一张角色参考图；多个主要角色可先使用包含他们的单张合照，但不可承诺每个角色身份完全一致。参考图可改善一致性，不能保证角色不变形或跨镜完全一致。对包含参考图的新版先做小规模实测；如需重新生成已有成片，遵守单片段重做与预算限制。
3. 配音和时间轴准备好后，先生成并下载一个能清楚看到角色正面、造型和服装的代表镜头；检查它是否符合已确认造型。可用时将该镜头作为人工比较基准，后续逐镜生成并比较面部、体型、头饰、服装和道具，记录差异。代表镜头不可用时暂停扩大生成，报告问题并与用户讨论按预算重做或调整方案。遵守已有重做次数与账本约束。
4. 合成前复查所有含角色的片段及相邻切换。如果存在明显人物漂移、面部变形或服装变化，报告具体镜头；在可用重做额度内按确认流程修正，无法修正则交付时明确说明。自动编码验证不能代替视觉检查。

## 火山引擎 Agent Plan 配音

在草稿的 `settings` 中设置 `{"tts_provider":"volcengine","voice_gender":"female"}` 或 `voice_gender: "male"`，展示并确认后按已有 `minimax.py tts TASK SHOT` 流程生成。女声默认 `zh_male_sophie_uranus_bigtts`，男声默认 `zh_male_shaonianzixin_uranus_bigtts`；显式设置 `voice` 时以该音色 ID 为准。省略设置时使用 MiniMax；每个确认版本固定其服务商和音色。设置根目录 `.env` 中的 `VOLCENGINE_API_KEY`，或通过同名环境变量注入专属 Key。Agent Plan TTS 使用专属接口 `https://openspeech.bytedance.com/api/v3/plan/tts/unidirectional`、资源 ID `seed-tts-2.0`，不得切换到普通按量接口。

火山配音成功后保留账单待核状态，记录 AFP 用量估计、响应使用量与日志 ID；人民币按公开超额后付费上界预留并计入同一批次预算，最终费用以平台账单为准。超时、错误或响应不完整保留预留并阻止重复提交。结果有音频但缺少时间戳时保留素材并暂停以人工核对字幕。现有任务更换全局音色须确认新版，现阶段配音重做尚未支持，不能绕过账本。

接口、计费和音色支持见 [Agent Plan 语音模型](https://console.volcengine.com/ark/region:cn-beijing/docs/agent-plan-personal-voice-model)、[HTTP 接口](https://docs.volcengine.com/docs/doubao-voice/http-chunked-sse-unidirectional-streaming-v3?lang=zh)、[AFP 抵扣](https://docs.volcengine.com/docs/ark/agent-plan-personal-afp-credits-billing-rules?lang=zh)、[超额后付费](https://docs.volcengine.com/docs/ark/agent-plan-personal-over-quota-postpaid-rules?lang=zh)。
