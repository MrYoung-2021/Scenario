"""应用装配与资源生命周期，不在导入时创建 Agent 或打开数据库。"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
import logging
from pathlib import Path
import re
from time import perf_counter
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Lifespan, Message, Receive, Scope, Send

from api.knowledge_graph_routes import router as knowledge_graph_router
from api.knowledge_import_routes import router as knowledge_import_router
from api.knowledge_routes import router as knowledge_router
from api.legacy_routes import router as legacy_router
from api.location_routes import router as location_router
from api.scenario_routes import options_router, router as scenario_router
from api.system_routes import router as system_router
from services.knowledge_import_service import KnowledgeImportService
from services.retrieval_registry import start_deposition_worker, stop_deposition_worker
from services.scenario_service import ScenarioServiceError
from utils.chat_history_handler import get_conv_store
from utils.logger import bind_log_context, configure_logging, flush_logging, get_logger, log_event


logger = get_logger(__name__)
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _extract_request_id(headers: list[tuple[bytes, bytes]]) -> str:
    for key, value in headers:
        if key.lower() == b"x-request-id":
            candidate = value.decode("latin-1", errors="ignore").strip()
            if _REQUEST_ID_PATTERN.fullmatch(candidate):
                return candidate
    return uuid.uuid4().hex


class RequestContextMiddleware:
    """纯 ASGI 请求上下文与访问日志中间件，避免影响流式响应与异步取消。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _extract_request_id(scope.get("headers", []))
        scope.setdefault("state", {})["request_id"] = request_id
        method = scope.get("method", "GET")
        path = scope.get("path", "")
        started_at = perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 500))
                raw_headers = list(message.get("headers", []))
                if not any(key.lower() == b"x-request-id" for key, _ in raw_headers):
                    raw_headers.append((b"x-request-id", request_id.encode("ascii")))
                    message = {**message, "headers": raw_headers}
            await send(message)

        with bind_log_context(request_id=request_id):
            try:
                await self.app(scope, receive, send_wrapper)
            except Exception as exc:
                log_event(
                    logger,
                    logging.ERROR,
                    "http_unhandled_exception",
                    exc_info=True,
                    method=method,
                    path=path,
                    status_code=500,
                    duration_ms=round((perf_counter() - started_at) * 1000, 1),
                    error_type=type(exc).__name__,
                )
                raise
            level = _request_log_level(path, status_code)
            log_event(
                logger,
                level,
                "http_request_completed",
                method=method,
                path=path,
                status_code=status_code,
                duration_ms=round((perf_counter() - started_at) * 1000, 1),
            )


def _request_log_level(path: str, status_code: int) -> int:
    if status_code >= 500:
        return logging.ERROR
    if status_code >= 400:
        return logging.WARNING
    if path == "/api/health" or path.startswith("/static/"):
        return logging.DEBUG
    return logging.INFO


async def _close_state_resource(app: FastAPI, name: str) -> None:
    resource = getattr(app.state, name, None)
    if resource is not None:
        try:
            await resource.close()
        finally:
            delattr(app.state, name)


def _clear_recommendation_service(app: FastAPI) -> None:
    # 推荐服务持有 SQLite 仓储，不能在下一次启动时复用已关闭的连接。
    if hasattr(app.state, "tactic_recommendation_service"):
        del app.state.tactic_recommendation_service


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """部分启动失败或某个 close 失败时，仍释放其余已获得的资源。"""
    configure_logging()
    log_event(logger, logging.INFO, "app_starting")
    try:
        async with AsyncExitStack() as resources:
            app.state.sqlite_conn = await get_conv_store()
            resources.push_async_callback(_close_state_resource, app, "sqlite_conn")
            resources.callback(_clear_recommendation_service, app)
            resources.push_async_callback(stop_deposition_worker)
            await start_deposition_worker()

            app.state.knowledge_import_service = KnowledgeImportService()
            resources.push_async_callback(_close_state_resource, app, "knowledge_import_service")
            if app.state.knowledge_import_service.root:
                await app.state.knowledge_import_service.open()

            # 这些资源由请求按需创建；关闭时再从 app.state 取出。
            resources.push_async_callback(_close_state_resource, app, "knowledge_graph_service")
            resources.push_async_callback(_close_state_resource, app, "location_service")
            log_event(
                logger,
                logging.INFO,
                "app_started",
                unified_import_enabled=bool(app.state.knowledge_import_service.root),
            )
            yield
            log_event(logger, logging.INFO, "app_stopping")
    except Exception:
        log_event(logger, logging.ERROR, "app_lifespan_failed", exc_info=True)
        raise
    finally:
        log_event(logger, logging.INFO, "app_stopped")
        flush_logging()


async def scenario_service_error_handler(
    request: Request, exc: ScenarioServiceError
) -> JSONResponse:
    level = logging.ERROR if exc.status_code >= 500 else logging.WARNING
    log_event(
        logger,
        level,
        "scenario_request_failed",
        exc_info=exc.status_code >= 500,
        method=request.method,
        path=request.url.path,
        status_code=exc.status_code,
        error_code=exc.code,
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None) or uuid.uuid4().hex
    return JSONResponse(
        status_code=500,
        headers={"X-Request-ID": request_id},
        content={
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": "服务内部错误，请稍后重试",
                "request_id": request_id,
            }
        },
    )


def create_app(*, lifespan: Lifespan[FastAPI] = lifespan) -> FastAPI:
    """创建完整应用；测试可注入仅使用临时存储及替身的 lifespan。"""
    app = FastAPI(lifespan=lifespan)
    app.add_middleware(RequestContextMiddleware)
    for router in (
        system_router, location_router, scenario_router, options_router,
        knowledge_router, knowledge_graph_router, knowledge_import_router, legacy_router,
    ):
        app.include_router(router)
    app.add_exception_handler(ScenarioServiceError, scenario_service_error_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static", html=True))
    return app
