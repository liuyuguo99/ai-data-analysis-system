"""全局配置：路径、端口、默认设置（与 docs/CONTRACT.md 保持一致）。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

APP_NAME = "AI 数据分析系统"
APP_VERSION = "0.1.1"
API_PREFIX = "/api"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8790

# 项目根目录：backend/app/config.py -> backend/app -> backend -> 项目根
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else PROJECT_ROOT / p
    return default


DATA_DIR = _env_path("AI_DATA_DIR", PROJECT_ROOT / "data")
DEMO_DB_PATH = _env_path("AI_DEMO_DB", DATA_DIR / "demo.duckdb")
META_DB_PATH = _env_path("AI_META_DB", DATA_DIR / "app.db")
UPLOAD_DIR = DATA_DIR / "uploads"
REPORT_DIR = DATA_DIR / "reports"
CSV_EXPORT_DIR = DATA_DIR / "csv"
EVAL_SET_PATH = DATA_DIR / "eval_set.json"
SEED_METRICS_PATH = DATA_DIR / "seed_metrics.json"
SEED_HEALTH_RULES_PATH = DATA_DIR / "seed_health_rules.json"
DEMO_FAULTS_PATH = DATA_DIR / "demo_faults.json"
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"

HOST = os.environ.get("AI_HOST", DEFAULT_HOST)
PORT = int(os.environ.get("AI_PORT", str(DEFAULT_PORT)))

# 演示库 6 张业务表（demo_meta 为元数据表，不对外暴露）
DEMO_TABLES = [
    "dim_region",
    "dim_department",
    "dim_item",
    "cases",
    "case_steps",
    "case_evals",
]

# 默认设置（LLM 第一步默认不接模型：provider=none）
DEFAULT_LLM_SETTINGS: dict[str, Any] = {
    "provider": "none",          # none | openai_compatible | ollama
    "base_url": "",
    "api_key": "",
    "model": "",
    "timeout_s": 30,
}

DEFAULT_GUARDRAIL_SETTINGS: dict[str, Any] = {
    "query_timeout_s": 15,
    "max_rows": 1000,
}

LLM_PROVIDERS = ["none", "openai_compatible", "ollama"]


def rel_path(p: Path) -> str:
    """尽量返回相对项目根的 POSIX 风格路径，便于跨机器展示与入库。"""
    try:
        return p.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
    except Exception:
        return str(p)
