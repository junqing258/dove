# MiniMax API 接入约定

## 站点与配置

| 账号站点 | `MINIMAX_API_BASE` | 按量计价 |
| --- | --- | --- |
| 国内开放平台（默认） | `https://api.minimax.cn` | 人民币 |
| 国际开放平台 | `https://api.minimax.io` | 美元 |

国内新版 H3 V2 和同步 TTS 都使用 `api.minimax.cn`。旧版国内语音资料仍可见 `api.minimaxi.com`，按所选新版接口文档配置。凭据与站点由用户明确配对，运行时只允许上表两个 HTTPS 地址。模型公开列出后，仍需在实际账号验证权限、配额和费率。 [国内 H3 V2](https://platform.minimax.cn/docs/api-reference/video-generation-v2-create) · [国内同步 TTS](https://platform.minimax.cn/docs/api-reference/speech-t2a-http) · [国际 H3 V2](https://platform.minimax.io/docs/api-reference/video-generation-v2-create) · [国际同步 TTS](https://platform.minimax.io/docs/api-reference/speech-t2a-http)

- **Shell**：从密钥管理器将 `MINIMAX_API_KEY` 注入启动 Agent 的进程环境，同时设置 `MINIMAX_API_BASE`。
- **Agent 运行配置**：宿主支持注入环境变量时，在该环境配置同名变量。
- **本机 dotenv**：运行脚本优先读取进程环境，缺项时解析项目根目录本机 `.env`。环境变量与 dotenv 的同名变量冲突时以环境为准。用 python-dotenv 按 dotenv 数据解析（不做变量插值），避免在 Shell 中执行文件。未设置 API base 时默认国内站；国际账号需显式设置国际站。现有密钥变量名为 `MINIMAX_API_KEY`。

凭据仅通过已配置的环境或本机 dotenv 载入。请求使用 HTTPS 的授权头。新增产物、日志、对话、错误输出和命令行参数均只使用非密钥信息，授权头和整份环境配置不得输出。

## 预检

本地先检查变量存在、域名受支持，以及已获得该站点的按量费率。首次真实样片中，将一个短 TTS 请求和一个 4 秒、9:16、768P 的 H3 Lite 请求作为最小权限验证。模型、音色、时间戳和视频下载随样片一起验证，使用已经确认的内容，按实际任务预算记费。计划对照标准 H3 时，将最小对照片段计入同一预算。模型不可用时记录站点、模型、错误码和可用请求标识，保留草稿，等待用户决定。

角色参考采用 V2 的 `content` 图片项及 `role=reference_image`，本地图片经 Base64 data URI 传输。首尾帧模式使用 `first_frame`、`last_frame` 或两者，按输入图画幅生成；与参考图模式互斥。当前每次最多传两张图片，按国内公开价格该模型每次任务前五张输入图免费；输出仍按既有 H3 Lite 768P 秒数费率预留。费率以实际平台账单为准。[创建视频任务](https://platform.minimax.cn/docs/api-reference/video-generation-v2-create) · [价格](https://platform.minimax.cn/docs/pricing/overview)
