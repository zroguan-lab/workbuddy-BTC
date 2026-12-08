"""版本化配置。所有规则参数集中在 config/config.json，缺失时回退到模板。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "config.json"
EXAMPLE_PATH = ROOT / "config" / "config.example.json"
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "workbench.sqlite3"


def load_config() -> dict:
    path = CONFIG_PATH if CONFIG_PATH.exists() else EXAMPLE_PATH
    with open(path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    return cfg


def config_hash(cfg: dict) -> str:
    canonical = json.dumps(cfg, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def public_config(cfg: dict) -> dict:
    """返回可展示给前端的配置摘要（无密钥）。"""
    out = copy.deepcopy(cfg)
    out["_config_hash"] = config_hash(cfg)
    out["_config_file"] = str(CONFIG_PATH) if CONFIG_PATH.exists() else str(EXAMPLE_PATH)
    return out


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text(
            json.dumps(load_config(), ensure_ascii=False, indent=2), encoding="utf-8"
        )


def env(key: str, default: str) -> str:
    return os.environ.get(key, default)
