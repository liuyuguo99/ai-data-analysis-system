"""FastAPI 应用入口。

启动：
    .venv\\Scripts\\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8790 --app-dir backend
（或直接运行项目根目录的 start.bat；端口 8790 为硬约定）

生产形态下若 frontend/dist 存在，由本进程在 `/` 托管前端构建产物（hash 路由）。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from . import config, storage
from .api import api_router
from .api.errors import ApiError

logger = logging.getLogger("ai_data_analysis")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    storage.init_meta_db()
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title=config.APP_NAME,
        version=config.APP_VERSION,
        description="会体检、问数带口径凭据、说错能改的 AI 数据分析系统。演示数据全部为政务合成数据，不含真实单位与个人信息。",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            f"http://127.0.0.1:{config.PORT}",
            f"http://localhost:{config.PORT}",
        ],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ---------------- 统一错误处理 ----------------
    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.message})

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in first.get("loc", []) if x not in ("body", "query", "path"))
        msg = first.get("msg", "参数不合法")
        detail = f"{loc}: {msg}" if loc else msg
        return JSONResponse(
            status_code=422,
            content={"code": "VALIDATION_ERROR", "message": f"请求参数校验失败（{detail}）"},
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            code, message = "NOT_FOUND", "接口不存在"
        elif exc.status_code == 405:
            code, message = "METHOD_NOT_ALLOWED", "请求方法不被允许"
        else:
            code, message = "HTTP_ERROR", str(exc.detail) if exc.detail else "请求失败"
        return JSONResponse(status_code=exc.status_code, content={"code": code, "message": message})

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("未处理异常: %s", exc)
        return JSONResponse(status_code=500, content={"code": "INTERNAL_ERROR", "message": "服务器内部错误"})

    app.include_router(api_router, prefix=config.API_PREFIX)

    # 生产形态：单进程托管前端构建产物（frontend/dist 存在时生效）
    if config.FRONTEND_DIST_DIR.exists():
        app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIST_DIR), html=True), name="frontend")

    return app


app = create_app()
