"""API 路由汇总（统一前缀 /api 由 main.py 挂载）。"""
from __future__ import annotations

from fastapi import APIRouter

from . import datasource, diff, feedback, health, metrics, nlq, settings, system

api_router = APIRouter()
api_router.include_router(system.router)
api_router.include_router(datasource.router)
api_router.include_router(health.router)
api_router.include_router(metrics.router)
api_router.include_router(nlq.router)
api_router.include_router(diff.router)
api_router.include_router(feedback.feedback_router)
api_router.include_router(feedback.eval_router)
api_router.include_router(settings.router)

__all__ = ["api_router"]
