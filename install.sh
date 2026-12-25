#!/usr/bin/env bash
# 一键准备 dove-short-video 运行环境：挂载 skill 软链接、检查依赖、生成 .env 模板。
# 在仓库（或任意工作区）根目录运行一次即可；可重复执行。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL="$ROOT/skills/dove-short-video"

if [ ! -f "$SKILL/SKILL.md" ]; then
  echo "错误：未找到 $SKILL/SKILL.md，请在 dove 仓库根目录运行本脚本。" >&2
  exit 1
fi

# 让 Claude Code、Codex 等支持 .claude/skills 或 .agents/skills 的 Agent 自动发现 skill。
for dir in "$ROOT/.claude/skills" "$ROOT/.agents/skills"; do
  mkdir -p "$dir"
  link="$dir/dove-short-video"
  rel="../../skills/dove-short-video"
  if [ -L "$link" ]; then
    if [ "$(readlink "$link")" = "$rel" ]; then
      echo "软链接已存在: $link"
    else
      echo "跳过 $link（已指向 $(readlink "$link")）"
    fi
  elif [ -e "$link" ]; then
    echo "跳过 $link（已存在同名目录或文件）"
  else
    ln -s "$rel" "$link"
    echo "已创建软链接: $link -> $rel"
  fi
done

# Python 依赖：除标准库外只需要 python-dotenv。
if ! command -v python3 >/dev/null 2>&1; then
  echo "错误：未找到 python3，请先安装 Python 3." >&2
  exit 1
fi
if ! python3 -c "import dotenv" >/dev/null 2>&1; then
  echo "缺少 python-dotenv，正在安装..."
  if ! { python3 -m pip install --user python-dotenv >/dev/null 2>&1 \
      || python3 -m pip install --break-system-packages --user python-dotenv >/dev/null 2>&1; }; then
    python3 -m venv "$ROOT/.venv"
    "$ROOT/.venv/bin/python" -m pip install python-dotenv >/dev/null
    echo "已安装到 .venv；请用 .venv/bin/python3 代替 python3 运行脚本。"
  fi
else
  echo "python-dotenv 已可用"
fi

# FFmpeg 是合成、抽帧、字幕烧录的必需工具。
missing_ffmpeg=0
for cmd in ffmpeg ffprobe; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "警告：未找到 $cmd，请安装 FFmpeg（macOS: brew install ffmpeg；Ubuntu: sudo apt install ffmpeg）" >&2
    missing_ffmpeg=1
  fi
done
if [ "$missing_ffmpeg" -eq 0 ]; then
  echo "ffmpeg/ffprobe 已可用"
fi

# 生成 .env 模板，密钥由使用者自己填写。
if [ ! -f "$ROOT/.env" ]; then
  cp "$ROOT/.env.example" "$ROOT/.env"
  echo "已从 .env.example 生成 .env，请填写需要使用的 API 密钥。"
else
  echo ".env 已存在，未改动"
fi

echo
echo "安装完成。在支持 Skills 的 Agent 中调用 \$dove-short-video 即可。"
