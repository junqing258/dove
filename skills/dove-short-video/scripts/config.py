"""Read MiniMax settings without executing dotenv or exposing credentials."""
import os
from pathlib import Path

ALLOWED_BASES = {'https://api.minimax.cn', 'https://api.minimax.io'}
DEFAULT_BASE = 'https://api.minimax.cn'


def load_config(root=Path.cwd(), environment=None):
    env = os.environ if environment is None else environment
    path = Path(root) / '.env'
    if path.exists():
        try:
            from dotenv import dotenv_values
        except ImportError as exc:
            raise RuntimeError('python-dotenv is required to read .env') from exc
        values = dotenv_values(path, interpolate=False)
    else:
        values = {}
    def get(key, default=None):
        return env[key] if key in env else values.get(key) or default
    key = get('MINIMAX_API_KEY')
    base = get('MINIMAX_API_BASE', DEFAULT_BASE)
    if not key:
        raise ValueError('MINIMAX_API_KEY is missing')
    if base not in ALLOWED_BASES:
        raise ValueError('MINIMAX_API_BASE must be an official supported HTTPS base')
    return {'key': key, 'base': base}


def load_volcengine_config(root=Path.cwd(), environment=None):
    """Agent Plan key comes from process environment or workspace .env."""
    env = os.environ if environment is None else environment
    path = Path(root) / '.env'
    if path.exists():
        try:
            from dotenv import dotenv_values
        except ImportError as exc:
            raise RuntimeError('python-dotenv is required to read .env') from exc
        values = dotenv_values(path, interpolate=False)
    else:
        values = {}
    key = env.get('VOLCENGINE_AGENT_PLAN_API_KEY') if 'VOLCENGINE_AGENT_PLAN_API_KEY' in env else values.get('VOLCENGINE_AGENT_PLAN_API_KEY')
    if not key:
        raise ValueError('VOLCENGINE_AGENT_PLAN_API_KEY is missing')
    return {'key': key}
