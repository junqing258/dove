"""读取 MiniMax 配置：不执行 dotenv，也不泄露凭据。"""

import os
from pathlib import Path

ALLOWED_BASES = {"https://api.minimax.cn", "https://api.minimax.io"}
DEFAULT_BASE = "https://api.minimax.cn"
ALLOWED_BAILIAN_BASES = {
    "https://dashscope.aliyuncs.com",
    "https://dashscope-intl.aliyuncs.com",
}
DEFAULT_BAILIAN_BASE = "https://dashscope.aliyuncs.com"


def _load_dotenv(root=None):
    path = (Path.cwd() if root is None else Path(root)) / ".env"
    if not path.exists():
        return {}
    try:
        from dotenv import dotenv_values
    except ImportError as exc:
        raise RuntimeError("python-dotenv is required to read .env") from exc
    return dotenv_values(path, interpolate=False)


def load_minimax_base(root=None, environment=None):
    env = os.environ if environment is None else environment
    values = _load_dotenv(root)
    base = (
        env["MINIMAX_API_BASE"]
        if "MINIMAX_API_BASE" in env
        else values.get("MINIMAX_API_BASE") or DEFAULT_BASE
    )
    if base not in ALLOWED_BASES:
        raise ValueError("MINIMAX_API_BASE must be an official supported HTTPS base")
    return base


def load_config(root=None, environment=None):
    env = os.environ if environment is None else environment
    values = _load_dotenv(root)

    def get(key, default=None):
        return env[key] if key in env else values.get(key) or default

    key = get("MINIMAX_API_KEY")
    base = get("MINIMAX_API_BASE", DEFAULT_BASE)
    if not key:
        raise ValueError("MINIMAX_API_KEY is missing")
    if base not in ALLOWED_BASES:
        raise ValueError("MINIMAX_API_BASE must be an official supported HTTPS base")
    return {"key": key, "base": base}


def load_volcengine_config(root=None, environment=None):
    """Agent Plan 密钥来自进程环境变量或工作区 .env 文件。"""
    env = os.environ if environment is None else environment
    values = _load_dotenv(root)
    key = (
        env.get("VOLCENGINE_API_KEY")
        if "VOLCENGINE_API_KEY" in env
        else values.get("VOLCENGINE_API_KEY")
    )
    if not key:
        raise ValueError("VOLCENGINE_API_KEY is missing")
    return {"key": key}


def load_bailian_config(root=None, environment=None):
    """阿里云百炼密钥与站点来自进程环境变量或工作区 .env 文件。"""
    env = os.environ if environment is None else environment
    values = _load_dotenv(root)

    def get(key, default=None):
        return env[key] if key in env else values.get(key) or default

    key = get("DASHSCOPE_API_KEY")
    base = get("DASHSCOPE_API_BASE", DEFAULT_BAILIAN_BASE)
    if not key:
        raise ValueError("DASHSCOPE_API_KEY is missing")
    if base not in ALLOWED_BAILIAN_BASES:
        raise ValueError("DASHSCOPE_API_BASE must be an official supported HTTPS base")
    return {"key": key, "base": base}
