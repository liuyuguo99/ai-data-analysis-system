"""统一错误响应：所有非 2xx 响应体固定为 {"code": "...", "message": "中文说明"}。"""
from __future__ import annotations


class ApiError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def not_implemented(module: str) -> ApiError:
    return ApiError(
        "NOT_IMPLEMENTED",
        f"接口骨架占位，尚未实现（由 {module} 批次实现，契约见 docs/CONTRACT.md）",
        501,
    )
