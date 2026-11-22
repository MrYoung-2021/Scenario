"""合成统一库验收/浏览器隔离服务；仅向新建临时目录写入。"""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from schemas.knowledge_graph import GraphConfig, Source, Limits
from services.knowledge_graph_service import KnowledgeGraphService


def synthetic(directory: Path, nodes: int, edges: int, vectors: int):
    graph = ['<graphml xmlns="http://graphml.graphdrawing.org/xmlns"><key id="type" for="node" attr.name="entity_type" attr.type="string"/><graph edgedefault="directed">']
    graph.extend(f'<node id="测试节点 {i}"><data key="type">类型{i % 4}</data></node>' for i in range(nodes))
    dense = min(nodes, 500)
    for i in range(edges):
        span = dense if i < edges // 2 else nodes
        graph.append(f'<edge id="edge{i}" source="测试节点 {i % span}" target="测试节点 {(i * 17 + 1) % span}"/>')
    graph.append('</graph></graphml>')
    (directory / 'graph_chunk_entity_relation.graphml').write_text(''.join(graph), encoding='utf-8')
    for namespace in ('chunks', 'entities', 'relationships'):
        data = [dict(__id__=f'{namespace}-{i}', metadata_version=1, scopes=['red_task', 'blue_task'] if i % 2 else ['red_task']) if i % 7 else dict(__id__=f'{namespace}-{i}') for i in range(vectors)]
        (directory / f'vdb_{namespace}.json').write_text(json.dumps(dict(embedding_dim=2, data=data, matrix=''), ensure_ascii=False), encoding='utf-8')


async def benchmark(service):
    import tracemalloc
    tracemalloc.start()
    start = time.perf_counter()
    await service.stats('unified')
    cold = time.perf_counter() - start
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    measurements = {}
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from api.knowledge_graph_routes import router
    app = FastAPI()
    app.state.knowledge_graph_service = service
    app.include_router(router)
    for endpoint in ('stats', 'graph'):
        samples = []
        for _ in range(40):
            start = time.perf_counter()
            if endpoint == 'stats':
                await service.stats('unified')
            else:
                await service.subgraph('unified')
            samples.append(time.perf_counter() - start)
        measurements[endpoint] = dict(samples=len(samples), p95_seconds=sorted(samples)[37], median_seconds=statistics.median(samples))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        for endpoint in ('stats', 'graph'):
            samples = []
            for _ in range(40):
                start = time.perf_counter()
                response = await client.get('/api/knowledge-graph/' + endpoint, params={'source_id': 'unified'})
                response.raise_for_status()
                samples.append(time.perf_counter() - start)
            measurements['asgi_' + endpoint] = dict(samples=40, p95_seconds=sorted(samples)[37], median_seconds=statistics.median(samples))
    print(json.dumps(dict(machine=platform.platform(), processor=platform.processor(), python=platform.python_version(), cold_seconds_with_tracemalloc=cold, python_current_bytes=current, python_peak_bytes=peak, hot=measurements), indent=2))
    await service.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--serve', action='store_true')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--legacy', action='store_true', help='七个独立的合成目录，用于切源检查')
    args = parser.parse_args()
    directory = Path(tempfile.mkdtemp(prefix='scenario-graph-synthetic-'))
    synthetic(directory, 10000, 30000, 100000)
    config = GraphConfig(mode='unified', unified_source=Source(source_id='unified', label='合成统一库 · 验证用', working_dir=str(directory)), limits=Limits(default_nodes=500 if args.serve else 200, default_edges=1000 if args.serve else 400))
    if args.legacy:
        from schemas.knowledge_graph import SCOPES
        sources = []
        for index, scope in enumerate(SCOPES):
            target = directory / scope
            target.mkdir()
            synthetic(target, 500, 1000 + index, 20 + index)
            sources.append(Source(source_id=scope, label='合成 ' + scope, scope=scope, working_dir=str(target)))
        config = GraphConfig(mode='legacy', default_source_id='environment', legacy_sources=sources, limits=config.limits)
    (directory / 'knowledge_graph.yml').write_text(__import__('yaml').safe_dump(config.model_dump(), allow_unicode=True), encoding='utf-8')
    service = KnowledgeGraphService(config)
    if not args.serve:
        asyncio.run(benchmark(service))
        return
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    from api.knowledge_graph_routes import router
    import uvicorn

    @asynccontextmanager
    async def lifespan(app):
        yield
        await service.close()

    app = FastAPI(lifespan=lifespan)
    app.state.knowledge_graph_service = service
    app.include_router(router)
    app.mount('/static', StaticFiles(directory=Path(__file__).resolve().parents[1] / 'src' / 'static'))
    # 仅供原页面初始化的无数据测试替身，不导入主应用或普通 RAG。
    @app.get('/api/scenarios')
    async def scenarios():
        return []
    @app.get('/api/knowledge_deduplication')
    async def dedup():
        return {'enabled': True}
    @app.get('/api/get_knowledge_bases')
    async def bases():
        return []
    @app.get('/api/health')
    async def health():
        return {'status': 'ok'}
    print(f'Synthetic data only: {directory}')
    uvicorn.run(app, host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
