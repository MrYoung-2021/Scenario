from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from api.knowledge_graph_routes import router
from schemas.knowledge_graph import GraphConfig, Source
from services.knowledge_graph_service import KnowledgeGraphService


def test_graph_budget_accepts_larger_indexes_and_still_rejects_overflow(tmp_path):
    from pydantic import ValidationError
    from rag.knowledge_graph_file_provider import FileGraphProvider
    from rag.knowledge_graph_provider import GraphError
    from services.knowledge_import_service import load_config
    from utils.config_handler import ConfigHandler

    config = GraphConfig.model_validate(ConfigHandler.load_knowledge_graph_config())
    assert config.limits.max_file_bytes == load_config()['index_file_bytes'] == 1024 * 1024**2
    with pytest.raises(ValidationError):
        GraphConfig(limits={'max_file_bytes': 1024 * 1024**2 + 1})
    path = tmp_path / 'vdb_relationships.json'
    path.write_bytes(b'{"data": [{"__id__": "relation"}]}')
    before = path.read_bytes()
    source = Source(source_id='unified', label='test', working_dir=str(tmp_path))
    provider = FileGraphProvider(source, tmp_path, len(before), unified=True)
    assert provider.read('relationships')['value']['count'] == 1
    provider.budget -= 1
    with pytest.raises(GraphError) as error:
        provider.read('relationships')
    assert error.value.code == 'GRAPH_RESOURCE_LIMIT'
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_graph_api_errors_without_keys(tmp_path):
    service = KnowledgeGraphService(GraphConfig(mode='unified'))
    app = FastAPI()
    app.state.knowledge_graph_service = service
    app.include_router(router)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            sources = (await client.get('/api/knowledge-graph/sources')).json()
            assert sources['sources'][0]['availability'] == 'unconfigured'
            for url, status, code in [
                ('stats?source_id=unified', 503, 'GRAPH_SOURCE_UNCONFIGURED'),
                ('graph?source_id=unknown', 404, 'GRAPH_SOURCE_NOT_FOUND'),
            ]:
                response = await client.get('/api/knowledge-graph/' + url)
                assert response.status_code == status
                assert response.json()['error']['code'] == code
                assert response.json()['error']['request_id']
            for query in ['graph?source_id=unified&max_nodes=501', 'nodes?source_id=unified&q=a&limit=101', 'graph?source_id=unified&depth=3']:
                assert (await client.get('/api/knowledge-graph/' + query)).status_code == 422
            assert (await client.post('/api/knowledge-graph/stats?source_id=unified')).status_code == 405
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_all_read_endpoints_preserve_files(tmp_path):
    import hashlib
    import json
    graph_path = tmp_path / 'graph_chunk_entity_relation.graphml'
    graph_path.write_text(
        '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">'
        '<key id="keywords" for="edge" attr.name="keywords" attr.type="string"/>'
        '<key id="description" for="edge" attr.name="description" attr.type="string"/>'
        '<graph edgedefault="undirected"><node id="a &amp; /?"/><node id="b"/>'
        '<edge source="a &amp; /?" target="b"><data key="keywords">隶属, 编成</data>'
        '<data key="description">a 隶属于 b</data></edge></graph></graphml>', encoding='utf-8')
    for namespace in ('chunks', 'entities', 'relationships'):
        (tmp_path / f'vdb_{namespace}.json').write_text(json.dumps({'data': [{'__id__': namespace, 'metadata_version': 1, 'scopes': ['red_task']}]}))
    def manifest():
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}
    before = manifest()
    service = KnowledgeGraphService(GraphConfig(mode='unified', unified_source=Source(source_id='unified', label='test', working_dir=str(tmp_path))))
    app = FastAPI()
    app.state.knowledge_graph_service = service
    app.include_router(router)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            base = '/api/knowledge-graph'
            assert (await client.get(base + '/sources')).status_code == 200
            stats = await client.get(base + '/stats', params={'source_id': 'unified', 'scope': 'red_task'})
            assert stats.json()['filtered_vectors']['total'] == 3
            graph = (await client.get(base + '/graph', params={'source_id': 'unified', 'refresh': 'true'})).json()
            assert graph['edges'][0]['label'] == '隶属, 编成'
            search = (await client.get(base + '/nodes', params={'source_id': 'unified', 'q': '& /?'})).json()
            assert len(search['items']) == 1
            for kind in ('nodes', 'edges'):
                for item in graph[kind]:
                    response = await client.get(base + '/' + kind + '/' + item['id'], params={'source_id': 'unified'})
                    assert response.status_code == 200
                    if kind == 'edges':
                        detail = response.json()
                        assert detail['label'] == item['label']
                        assert detail['keywords'] == '隶属, 编成'
                        assert detail['description'] == 'a 隶属于 b'
            assert (await client.get(base + '/nodes/missing?source_id=unified')).status_code == 404
            assert (await client.get(base + '/nodes?source_id=unified&q=a&cursor=bad')).status_code == 422
            assert (await client.get(base + '/stats?source_id=../../environment')).status_code == 404
            assert before == manifest()
    finally:
        await service.close()
