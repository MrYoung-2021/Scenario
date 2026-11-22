"""只读图谱 HTTP 适配，可独立挂载和注入服务。"""
import json
import logging
import time
from typing import Literal
import uuid

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from rag.knowledge_graph_provider import GraphError
from schemas.knowledge_graph import GraphResponse, SearchResponse
from schemas.knowledge_import import Category
from services.knowledge_graph_service import KnowledgeGraphService
from utils.logger import bind_log_context, get_logger, log_event


logger = get_logger(__name__)


class GraphRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def wrapped(request: Request):
            started = time.monotonic()
            request_id = getattr(request.state, "request_id", None) or uuid.uuid4().hex
            code = 'ok'
            sid = request.query_params.get('source_id', '')
            initial_service = getattr(request.app.state, 'knowledge_graph_service', None)
            graph_only = request.url.path != '/api/knowledge-graph/stats'
            cache_hit = bool(initial_service and request.query_params.get('refresh', 'false').lower() not in ('true', '1')
                             and initial_service.cache_hit(sid, graph_only))
            with bind_log_context(request_id=request_id):
                try:
                    response = await handler(request)
                except GraphError as exc:
                    code = exc.code
                    response = JSONResponse(status_code=exc.status, content={'error': dict(code=exc.code, message=exc.message, request_id=request_id)})
                if hasattr(response, "headers"):
                    response.headers['X-Request-ID'] = request_id
                service = getattr(request.app.state, 'knowledge_graph_service', None)
                try:
                    payload = json.loads(response.body)
                except Exception:
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                # 仅记录已注册 ID，避免任意查询内容进入日志。
                log_event(
                    logger,
                    logging.INFO,
                    "knowledge_graph_read",
                    request_id=request_id,
                    source_id=sid if service and sid in service.sources else '-',
                    duration_ms=round((time.monotonic() - started) * 1000, 1),
                    code=code,
                    cache_hit=cache_hit,
                    nodes=payload.get('displayed_nodes', len(payload.get('items', []))),
                    edges=payload.get('displayed_edges', 0),
                )
            return response
        return wrapped


router = APIRouter(prefix='/api/knowledge-graph', route_class=GraphRoute)


def get_service(request: Request) -> KnowledgeGraphService:
    if not hasattr(request.app.state, 'knowledge_graph_service'):
        request.app.state.knowledge_graph_service = KnowledgeGraphService()
    return request.app.state.knowledge_graph_service


@router.get('/sources')
async def sources(service=Depends(get_service)):
    return service.describe()


@router.get('/stats')
async def stats(source_id: str = Query(max_length=64), scope: list[str] | None = Query(None), refresh: bool = False, category: Category | None = None, side: Literal['red','blue','shared','unknown','all'] | None = None, service=Depends(get_service)):
    return await service.stats(source_id, scope, refresh, category, side)


@router.get('/nodes', response_model=SearchResponse)
async def nodes(source_id: str = Query(max_length=64), q: str = Query(min_length=1, max_length=100), limit: int = Query(20, ge=1, le=100), cursor: str | None = Query(None, max_length=2048), service=Depends(get_service)):
    return await service.search(source_id, q, limit, cursor)


@router.get('/graph', response_model=GraphResponse)
async def graph(source_id: str = Query(max_length=64), center_id: str | None = Query(None, max_length=100), depth: int = Query(1, ge=1, le=2), max_nodes: int | None = Query(None, ge=1, le=500), max_edges: int | None = Query(None, ge=1, le=1000), refresh: bool = False, service=Depends(get_service)):
    return await service.subgraph(source_id, center_id, depth, max_nodes, max_edges, refresh)


@router.get('/nodes/{node_id}')
async def node(node_id: str, source_id: str = Query(max_length=64), service=Depends(get_service)):
    return await service.detail(source_id, node_id)


@router.get('/edges/{edge_id}')
async def edge(edge_id: str, source_id: str = Query(max_length=64), service=Depends(get_service)):
    return await service.detail(source_id, edge_id, True)
