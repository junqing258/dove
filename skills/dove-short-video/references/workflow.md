# 本地工作流

从工作区根目录运行 `python3 skills/dove-short-video/scripts/dove.py --help`。所有路径均相对于当前工作区；任务 ID 仅允许字母、数字、下划线和连字符。

1. `init TASK --draft FILE` 从 JSON 保存草稿。草稿字段为 `revision`（正整数）、`input_mode`（`topic` 或 `original`）、`original_input`、`title`、`visual_style` 和 `shots`。每镜为 `{ "id": "s01", "narration": "...", "prompt": "..." }`。原文模式下所有镜的 narration 按顺序拼接必须与 original_input 完全一致。更新草稿再次使用 init，revision 必须增加。
2. 展示草稿并取得明确确认后，`confirm TASK` 固定快照。配置、声音和渲染参数应写在草稿的 `settings` 内；同版本快照不可变。此命令不会产生素材或请求网络。
3. 为每镜准备本地音频和至少一个视频片段，并建立素材描述 JSON：`{"shots":[{"id":"s01","audio":"path.wav","clips":["path.mp4"],"cues":[{"text":"原文短句","start":0,"end":2.1}]}]}`。路径相对于工作区。cues 是人工核对过的镜内秒数，文本按顺序拼接必须完全等于确认解说词；每句最多两行。脚本不会猜测词级时间戳。
4. `prepare TASK --assets FILE` 以 ffprobe 测音频，并按累计时间量化帧，生成时间轴；超出 30–60 秒会暂停，明确确认后用 `--accept-duration` 继续。该决定只绑定当前确认版本和音频指纹。素材描述必须包含已确认的全部分镜且顺序相同。每段画面需覆盖对应区间；多个片段按顺序使用。
5. `render TASK --font FONT` 生成新产出版本的字幕和 MP4，检查轨道、编码、尺寸、帧率、时长并全片解码，成功才更新最近成功路径。指定已安装且可合法使用的中文字体名，人工检查字幕安全区及画面质量。渲染失败不会覆盖旧成片。

当前版本不包含自动配音、视频生成、账本和远端任务恢复；不要把本地素材流程当成真实工具链验收。固定素材、iOS/Android 播放、质量、响度、精确字幕外接框以及真实账号试跑均需另行验证。
