# Dove

中文动态画面解说短视频的本地制作工作区，以 `dove-short-video` Skill 为核心：根据主题或原文生成分镜草稿，用户确认后用 MiniMax TTS、火山引擎 Agent Plan 或阿里云百炼 CosyVoice 生成配音、用 MiniMax 或阿里云百炼万相视频模型逐镜生成动态画面，最后由本地 FFmpeg 合成 9:16 竖屏 MP4 并烧录中文字幕。

## 目录结构

```
docs/                            方案与调研文档
  AI短视频生成平台-MVP方案.md      MVP 规格与工作流
  视频画面生成方案调研.md          画面模型选型、API 规格与成本
skills/dove-short-video/          Skill 源码
  SKILL.md                        Skill 声明与使用说明
  references/                     工作流、MiniMax API 约定
  scripts/                        草稿、账本、配置等脚本
  tests/                          单元测试
.agents/skills/dove-short-video   Skill 的符号链接（指向 skills/）
outputs/<task-id>/                本地任务产物（不入库）
```

## 使用方式

1. 在支持 Skills 的工作区（如 Codex）中显式调用 `$dove-short-video`。
2. 提供主题或已有文案，审阅并确认分镜草稿。
3. 确认后按工作流生成配音、画面与成片；中断后可凭任务 ID 续做。
4. 未得到明确确认前不会生成付费素材。

## 配置

在项目根目录创建 `.env`（已被 `.gitignore` 忽略）：

```bash
MINIMAX_API_KEY=你的密钥
MINIMAX_API_BASE=https://api.minimax.cn
VOLCENGINE_API_KEY=你的AgentPlan专属密钥  # 使用火山配音时配置
DASHSCOPE_API_KEY=你的百炼密钥  # 使用阿里云百炼配音或视频时配置
```

## 测试

```bash
python -m pytest skills/dove-short-video/tests
```

## 当前状态

已实现 MiniMax 首次生成、有限的单镜重做、可选的火山 Agent Plan 配音，以及阿里云百炼 CosyVoice 配音与万相 2.7 视频生成。字幕和画面仍需人工检查；恢复与计费限制详见 [`skills/dove-short-video/SKILL.md`](skills/dove-short-video/SKILL.md)。
