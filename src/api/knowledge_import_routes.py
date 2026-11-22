"""HTTP boundary for versioned imports; probes precede dynamic routes."""
from uuid import uuid4
from urllib.parse import urlsplit
from typing import Literal
import logging
import time
from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
from rag.unified_lightrag_adapter import ImportFailure
from schemas.knowledge_import import Command, ContinueCommand, EditCommand, ProbeRequest, ReanalyzeCommand, StartCommand
from services.knowledge_import_service import KnowledgeImportService
from utils.logger import bind_log_context, get_logger, log_event


logger = get_logger(__name__)


class ImportRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handler(request):
            request_id = getattr(request.state, 'request_id', None) or uuid4().hex
            started = time.monotonic()
            with bind_log_context(request_id=request_id):
                try:
                    if request.method not in ('GET', 'HEAD'):
                        origin = request.headers.get('origin')
                        if request.headers.get('sec-fetch-site') == 'cross-site' or (origin and (urlsplit(origin).netloc != request.url.netloc or urlsplit(origin).scheme != request.url.scheme)):
                            raise ImportFailure('ORIGIN_REJECTED', '写接口仅接受同源请求', 403)
                    if request.method == 'POST' and request.url.path.rstrip('/') == '/api/knowledge-imports':
                        service = get_service(request)
                        maximum = service.config['max_batch_bytes'] + 32 * 1024**2
                        try:
                            length = int(request.headers.get('content-length', '0'))
                        except ValueError as exc:
                            raise ImportFailure('INVALID_REQUEST', '无效 Content-Length', 422) from exc
                        if length > maximum:
                            raise ImportFailure('FILE_TOO_LARGE', '上传请求超过批次及 multipart 开销预算', 413)
                        receive, consumed = request._receive, 0
                        async def bounded_receive():
                            nonlocal consumed
                            message = await receive()
                            consumed += len(message.get('body', b''))
                            if consumed > maximum:
                                # Starlette closes all spool files for this parser
                                # exception; do not leak temporary uploads on abort.
                                raise MultiPartException('IMPORT_BODY_LIMIT')
                            return message
                        request._receive = bounded_receive
                    try:
                        response = await original(request)
                    except HTTPException as exc:
                        if exc.detail == 'IMPORT_BODY_LIMIT':
                            raise ImportFailure('FILE_TOO_LARGE', '流式上传超过请求体预算', 413) from exc
                        raise
                    if hasattr(response, 'headers') and 'x-request-id' not in response.headers:
                        response.headers['X-Request-ID'] = request_id
                    return response
                except ImportFailure as exc:
                    log_event(logger, logging.ERROR if exc.status >= 500 else logging.WARNING,
                        'knowledge_import_request_failed', exc_info=exc.status >= 500,
                        request_id=request_id, import_id=request.path_params.get('iid'),
                        method=request.method, route=self.path, status_code=exc.status, error_code=exc.code,
                        duration_ms=round((time.monotonic() - started) * 1000))
                    return JSONResponse(status_code=exc.status, headers={'X-Request-ID': request_id}, content={'error': dict(code=exc.code, message=exc.message,
                        request_id=request_id, retryable=exc.status in (429, 503), requires_rebuild=exc.code.startswith('RESUME_'))})
        return handler


router = APIRouter(prefix='/api/knowledge-imports', route_class=ImportRoute)


def get_service(request: Request):
    if not hasattr(request.app.state, 'knowledge_import_service'):
        request.app.state.knowledge_import_service = KnowledgeImportService()
    return request.app.state.knowledge_import_service


@router.get('/capabilities')
async def capabilities(service=Depends(get_service)):
    return service.capabilities()


@router.post('/probe')
async def probe(body: ProbeRequest, service=Depends(get_service)):
    service.require_enabled()
    return await service.store.probe(body)


@router.post('', status_code=201)
async def upload(files: list[UploadFile] = File(...), description: str = Form('', max_length=2000),
                 idempotency_key: str = Header(...), service=Depends(get_service)):
    return await service.upload(files, idempotency_key, description)


@router.get('')
async def history(limit: int = Query(50, ge=1, le=200), cursor: str = '', status: str | None = None, service=Depends(get_service)):
    return await service.history(limit, cursor, status or None)


@router.get('/{iid}')
async def detail(iid: str, service=Depends(get_service)):
    return await service.detail(iid)


@router.get('/{iid}/chunks')
async def chunks(iid: str, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
                 problems: bool = False, chunk_id: str | None = None, document_id: str | None = None,
                 category: str | None = None, side: str | None = None, q: str = Query('',max_length=200),
                 include_content: bool = False,
                 review_state: Literal['accepted', 'needs_review', 'awaiting_classification', 'excluded'] | None = None,
                 service=Depends(get_service)):
    return await service.chunks(iid, offset, limit, problems, chunk_id, document_id, category, side, q, include_content, review_state)


@router.post('/{iid}/start', status_code=202)
async def start(iid: str, body: StartCommand, service=Depends(get_service)):
    return await service.command(iid, 'start', body)


@router.patch('/{iid}/chunks')
async def edit(iid: str, body: EditCommand, service=Depends(get_service)):
    return await service.command(iid, 'edit', body)


@router.post('/{iid}/continue', status_code=202)
async def continue_import(iid: str, body: ContinueCommand, service=Depends(get_service)):
    return await service.command(iid, 'continue', body)


@router.post('/{iid}/retry', status_code=202)
async def retry(iid: str, body: Command, service=Depends(get_service)):
    return await service.command(iid, 'retry', body)


@router.post('/{iid}/cancel')
async def cancel(iid: str, body: Command, service=Depends(get_service)):
    return await service.command(iid, 'cancel', body)


@router.post('/{iid}/rebuild', status_code=202)
async def rebuild(iid: str, body: Command, service=Depends(get_service)):
    return await service.command(iid, 'rebuild', body)


@router.post('/{iid}/reanalyze', status_code=201)
async def reanalyze(iid: str, body: ReanalyzeCommand, service=Depends(get_service)):
    return await service.reanalyze(iid, body)


@router.post('/{iid}/clear-cache')
async def clear_cache(iid: str, body: Command, service=Depends(get_service)):
    return await service.clear_cache(iid, body)
