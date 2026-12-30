"""对拍领域模块（B4）：引擎 + 服务层。"""
from __future__ import annotations

from . import engine, service
from .engine import run_diff

__all__ = ["engine", "service", "run_diff"]
