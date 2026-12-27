"""配置读写：data/config.json + 环境变量覆盖。只有个股分析部分需要 token。"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

ROOT = Path(os.environ.get("ZT_ROOT") or Path(__file__).resolve().parent.parent)
DATA_DIR = Path(os.environ.get("ZT_DATA_DIR") or (ROOT / "data"))
WEB_DIR = Path(os.environ.get("ZT_WEB_DIR") or (ROOT / "web"))
CONFIG_PATH = DATA_DIR / "config.json"

DEFAULTS = {
    "ths_key": "",                     # 同花顺金融数据 API 密钥（fuyao.aicubes.cn，投资日历窗口填）
    "token": "",                       # LLM token，仅"个股分析/复盘点评"需要
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-chat",
    "auto_llm": True,                  # 有 token 时自动用 LLM 增强
    "schedule": "15:05",               # 每天收盘后自动同步
    "timeout": 60,
    # 自备代理（持久可用）：一行一个 host:port，支持带账号密码的写法 user:pass@host:port
    # Webshare 免费 10 个、或自建 VPS 的代理填这里，优先级高于所有免费公开列表
    "proxies": "",
    # 资讯数据源禁用清单：逗号分隔的 provider name（见 providers.py），空 = 全部启用
    "disabled_sources": "",
    # 设置页「获取模型」拉到的模型清单（持久保存，下次启动还在）
    "models": [],
    # 上一次「获取模型」拉到的完整模型名清单（只作列表预览，全部显示）
    "model_options": [],
}

_lock = threading.Lock()


def _ensure_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def load() -> dict:
    cfg = dict(DEFAULTS)
    try:
        if CONFIG_PATH.exists():
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update({k: v for k, v in raw.items() if k in DEFAULTS})
    except Exception:
        pass
    env_map = {
        "token": ("DSH_LLM_TOKEN", "OPENAI_API_KEY"),
        "base_url": ("DSH_LLM_BASE_URL", "OPENAI_BASE_URL"),
        "model": ("DSH_LLM_MODEL", "OPENAI_MODEL"),
    }
    for key, envs in env_map.items():
        for env in envs:
            val = os.environ.get(env)
            if val:
                cfg[key] = val.strip()
                break
    if os.environ.get("DSH_AUTO_LLM", "").lower() in ("0", "false", "no"):
        cfg["auto_llm"] = False
    return cfg


def save(patch: dict) -> dict:
    """合并保存；token 传空字符串表示不改。"""
    with _lock:
        _ensure_dir()
        cur = {}
        try:
            if CONFIG_PATH.exists():
                cur = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            cur = {}
        if not isinstance(cur, dict):
            cur = {}
        for key in DEFAULTS:
            if key not in patch:
                continue
            val = patch[key]
            if key == "token" and (val is None or val == "" or val == "******"):
                continue
            cur[key] = val
        CONFIG_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return load()


def mask_token(token: str) -> str:
    if not token:
        return ""
    if len(token) <= 8:
        return "******"
    return token[:4] + "******" + token[-4:]
