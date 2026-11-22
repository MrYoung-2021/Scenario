import base64
import hashlib
import json
import zlib

import numpy as np
import pytest

from rag.unified_lightrag_adapter import CONTRACT, ImportFailure
from schemas.retrieval import RetrievedItem, RetrievalQuery
from services import retrieval_registry
from services.retrieval_service import TieredRetriever
from services.unified_retrieval_service import UnifiedKnowledgeBackend


class StandardBackend:
    def __init__(self, items=()):
        self.items = list(items)

    async def asearch(self, *args, **kwargs):
        return self.items


def publish(root, revision, rows):
    path = root / 'versions' / revision
    path.mkdir(parents=True)
    docs, vectors = {}, []
    for index, (category, side, content) in enumerate(rows):
        cid = f'chunk-{index}'
        chunk = dict(chunk_id=cid, category=category, side=side, content=content, location={'page': index + 1})
        docs[f'doc-{index}'] = dict(name=f'{side}.md', import_id='imp_test', chunks=[chunk])
        vector = np.array([1., 0.], dtype=np.float16)
        vectors.append({'__id__': cid, 'vector': base64.b64encode(zlib.compress(vector.tobytes())).decode()})
    manifest = dict(contract=CONTRACT, metadata_format='category_side_v2', revision=revision, documents=docs,
                    index_model_settings=dict(embedding_model_name='test', dimensions=2))
    (path / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    (path / 'vdb_chunks.json').write_text(json.dumps({'data': vectors}), encoding='utf-8')
    (root / 'current.json').write_text(json.dumps({'revision': revision}), encoding='utf-8')


def files(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


@pytest.fixture
def backend(tmp_path):
    publish(tmp_path, 'rev_' + 'a' * 32, [
        ('task', 'red', '红方任务'), ('task', 'blue', '蓝方任务'),
        ('task', 'shared', '通用任务'), ('task', 'unknown', '未定任务'),
        ('weapon', 'red', '红方装备'), ('environment', 'blue', '蓝方环境'),
    ])
    async def embed(texts):
        return [[1., 0.] for _ in texts]
    return UnifiedKnowledgeBackend(tmp_path, model_provider=lambda: (None, embed), config={})


@pytest.mark.asyncio
@pytest.mark.parametrize(('category', 'side', 'expected'), [
    ('task', 'red', {'红方任务', '通用任务'}),
    ('task', 'blue', {'蓝方任务', '通用任务'}),
    ('task', 'all', {'红方任务', '蓝方任务', '通用任务'}),
    ('tactics_campaign', 'red', {'红方任务', '通用任务'}),
    ('weapon', 'red', {'红方装备'}),
])
async def test_filters_and_provenance_are_read_only(backend, category, side, expected):
    before = files(backend.root)
    items = await backend.retrieve(RetrievalQuery(query='任务', category=category, side=side), top_k=5)
    assert {item.content for item in items} == expected
    for item in items:
        assert item.category == category and item.backend == 'lightrag' and not item.verified
        assert item.source == 'unified'
        assert item.source_id == f'{item.metadata["revision"]}:{item.metadata["chunk_id"]}'
        assert item.metadata['name'].endswith('.md')
        assert item.metadata['import_id'] == 'imp_test'
        assert item.metadata['location']['page'] >= 1
        assert item.metadata['content_hash']
    assert backend.store.writer is None
    assert files(backend.root) == before
    assert not (backend.root / 'imports.db').exists()


@pytest.mark.asyncio
async def test_latest_publication_and_rollback_are_used_without_restart(backend):
    request = RetrievalQuery(query='任务', category='task', side='red')
    old_revision = 'rev_' + 'a' * 32
    new_revision = 'rev_' + 'b' * 32
    publish(backend.root, new_revision, [('task', 'red', '新版任务')])
    assert [i.content for i in await backend.retrieve(request, top_k=5)] == ['新版任务']
    (backend.root / 'current.json').write_text(json.dumps({'revision': old_revision}), encoding='utf-8')
    assert {i.content for i in await backend.retrieve(request, top_k=5)} == {'红方任务', '通用任务'}


@pytest.mark.asyncio
async def test_query_pins_revision_during_concurrent_publication(backend):
    old_revision = 'rev_' + 'a' * 32
    async def embed(texts):
        publish(backend.root, 'rev_' + 'c' * 32, [('task', 'red', '并发发布')])
        return [[1., 0.]]
    backend.store.model_provider = lambda: (None, embed)
    items = await backend.retrieve(RetrievalQuery(query='任务', category='task', side='red'), top_k=5)
    assert {i.content for i in items} == {'红方任务', '通用任务'}
    assert {i.metadata['revision'] for i in items} == {old_revision}


@pytest.mark.asyncio
async def test_missing_library_and_embedding_mismatch_do_not_open_legacy(tmp_path, monkeypatch, backend):
    monkeypatch.delenv('SCENARIO_UNIFIED_RAG_ROOT', raising=False)
    query = RetrievalQuery(query='任务', category='task', side='red')
    for reader in (UnifiedKnowledgeBackend(), UnifiedKnowledgeBackend(tmp_path / 'missing')):
        with pytest.raises(ImportFailure) as error:
            await reader.retrieve(query, top_k=5)
        assert error.value.code == 'UNIFIED_STORE_UNCONFIGURED'
    assert not (tmp_path / 'missing').exists()
    backend.store.config['index_model_settings'] = dict(embedding_model_name='different', dimensions=2)
    def forbidden():
        raise AssertionError('must reject incompatible vectors before requesting a model')
    backend.store.model_provider = forbidden
    with pytest.raises(ImportFailure) as error:
        await backend.retrieve(query, top_k=5)
    assert error.value.code == 'EMBEDDING_CONFIGURATION_MISMATCH'


@pytest.mark.asyncio
async def test_registry_uses_only_unified_and_preserves_deposition_side(backend, monkeypatch):
    class Dispatcher:
        jobs = []
        def dispatch(self, job):
            self.jobs.append(job)
            return True
    dispatcher = Dispatcher()
    monkeypatch.setattr(retrieval_registry, 'UnifiedKnowledgeBackend', lambda: backend)
    monkeypatch.setattr(retrieval_registry, 'get_deposition_worker', lambda: dispatcher)
    retriever = retrieval_registry._build(StandardBackend())
    result = await retriever.retrieve(RetrievalQuery(query='任务', category='task', side='red'))
    assert result.fallback_scopes == ['unified'] and result.used_fallback
    assert {job.side for job in dispatcher.jobs} == {'red', 'all'}
    assert {job.source_id for job in dispatcher.jobs} == {item.source_id for item in result.items}
    assert all(job.source == job.scope == 'unified' for job in dispatcher.jobs)
    feedback = retrieval_registry._build(StandardBackend(), include_unified=False)
    assert feedback.unified_backend is None


@pytest.mark.asyncio
async def test_verified_chroma_suppresses_unified(backend):
    def forbidden():
        raise AssertionError('verified Chroma must avoid querying unified')
    backend.store.model_provider = forbidden
    item = RetrievedItem(content='已审核', backend='standard', category='task', score=1,
                         source='manual', source_id='verified', verified=True)
    retriever = TieredRetriever(StandardBackend([item]), score_threshold=.65,
        standard_top_k=5, lightrag_top_k=5, minimum_verified_hits=1, unified_backend=backend)
    result = await retriever.retrieve(RetrievalQuery(query='任务', category='task', side='red'))
    assert not result.used_fallback and result.items == [item]


def test_default_graph_registers_only_unified(monkeypatch):
    from schemas.knowledge_graph import GraphConfig
    from services.knowledge_graph_service import KnowledgeGraphService
    assert GraphConfig().mode == 'unified' and GraphConfig().default_source_id == 'unified'
    monkeypatch.delenv('SCENARIO_UNIFIED_RAG_ROOT', raising=False)
    monkeypatch.delenv('SCENARIO_KNOWLEDGE_GRAPH_CONFIG', raising=False)
    service = KnowledgeGraphService()
    try:
        description = service.describe()
        assert description['mode'] == 'unified'
        assert description['default_source_id'] == 'unified'
        assert [s['source_id'] for s in description['sources']] == ['unified']
    finally:
        service.pool.shutdown()
