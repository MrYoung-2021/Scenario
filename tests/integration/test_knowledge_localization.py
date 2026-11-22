import json
import uuid

import numpy as np
import pytest
import pytest_asyncio
from lightrag.utils import EmbeddingFunc

from rag.unified_lightrag_adapter import CONTRACT, ImportFailure, UnifiedLightRAGAdapter, digest
from services.knowledge_localization_service import KnowledgeLocalizationService, file_hashes, read_json, validate_vectors
from services.unified_knowledge_store import UnifiedKnowledgeStore, atomic_json


SETTINGS = dict(embedding_model_name='fake', base_url='http://test')


async def extract(prompt, **kwargs):
    return ('entity<|#|>Sample A<|#|>concept<|#|>Sample A has 12 units.\n'
            'entity<|#|>Sample B<|#|>concept<|#|>Sample B has 12 units.\n'
            'relation<|#|>Sample A<|#|>Sample B<|#|>reference<|#|>A references B.\n<|COMPLETE|>')


async def translate(prompt, **kwargs):
    return json.dumps({'items': [{'id': r['id'], 'text': '中文：' + r['text']} for r in json.loads(prompt)]})


async def embed(texts, **kwargs):
    return np.array([[1., 0.5, 0.25, 0.1] for _ in texts])


def embedding(func=embed):
    return EmbeddingFunc(embedding_dim=4, max_token_size=2048, func=func)


@pytest_asyncio.fixture
async def source(tmp_path):
    root = tmp_path / 'unified'
    store = UnifiedKnowledgeStore(root, {'chat_model_name': 'fake'}, None)
    store.acquire()
    revision = 'rev_' + uuid.uuid4().hex
    directory = root / 'versions' / revision
    directory.mkdir()
    content = 'Sample A references Sample B with 12 units.'
    docs = {'doc-a': dict(content=content, track_id='imp-a', import_id='imp-a', chunks=[
        dict(chunk_id='doc-a-c0', content=content, content_hash=digest(content),
            category='environment', side='red', location={'paragraph': 1})])}
    manifest = dict(contract=CONTRACT, revision=revision, base_revision=None,
        import_id='imp-a', documents=docs, fingerprint=digest(docs), embedding_dim=4,
        index_model_settings=SETTINGS)
    adapter = UnifiedLightRAGAdapter(directory, manifest, llm=extract, embedding=embedding())
    await adapter.build()
    manifest['counts'] = adapter.validate(directory, manifest)
    manifest['files'] = file_hashes(directory)
    atomic_json(directory / 'manifest.json', manifest)
    atomic_json(root / 'current.json', dict(revision=revision, import_id='imp-a'))
    try:
        yield store, manifest, tmp_path / 'backup'
    finally:
        store.close()


@pytest.mark.asyncio
async def test_localization_preserves_source_and_vectors_and_backup(source):
    store, original, backup = source
    localizer = KnowledgeLocalizationService(store, translate, embedding(), SETTINGS)
    work, state = localizer.prepare(backup)
    result = await localizer.run(work, state, publish=True)
    assert result['counts'] == original['counts']
    assert result['fingerprint'] == original['fingerprint']
    assert store.current()['revision'] == result['revision']
    assert read_json(backup / 'current.json')['revision'] == original['revision']
    assert (store.revision_path(original['revision']) / 'manifest.json').is_file()
    assert result['localization']['cache_policy'] == 'original-immutable-no-replay'
    assert result['files']['vdb_chunks.json'] == original['files']['vdb_chunks.json']
    assert result['files']['kv_store_llm_response_cache.json'] == original['files']['kv_store_llm_response_cache.json']
    calls = state['calls'].copy()
    recovered, recovered_state = localizer.prepare(backup, result['revision'])
    await localizer.run(recovered, recovered_state, publish=True)
    assert recovered_state['calls'] == calls


@pytest.mark.asyncio
async def test_display_localization_on_localized_base_preserves_all_native_data(source):
    import networkx as nx
    from rag.knowledge_graph_file_provider import FileGraphProvider, opaque
    from schemas.knowledge_graph import GraphConfig, Source
    from services.knowledge_graph_service import KnowledgeGraphService
    store, original, backup = source
    localizer = KnowledgeLocalizationService(store, translate, embedding(), SETTINGS)
    work, state = localizer.prepare(backup)
    localized = await localizer.run(work, state, publish=True)
    async def unused_embedding(*args, **kwargs):
        raise AssertionError('展示汉化不得重算向量')
    display = KnowledgeLocalizationService(store, translate, embedding(unused_embedding), SETTINGS, display_only=True)
    work, state = display.prepare(backup.with_name('display-backup'))
    result = await display.run(work, state, publish=True)
    assert result['localization'] == localized['localization']
    assert result['display_localization']['calls']['embedding'] == 0
    assert result['counts'] == original['counts']
    for name, value in localized['files'].items():
        if name != 'graph_chunk_entity_relation.graphml':
            assert result['files'][name] == value
    path = store.revision_path()
    graph = nx.read_graphml(path / 'graph_chunk_entity_relation.graphml')
    assert graph.nodes['Sample A']['display_label'] == '中文：Sample A'
    assert graph.nodes['Sample A']['entity_type'] == 'concept'
    assert graph.nodes['Sample A']['entity_type_label'] == '中文：concept'
    service = KnowledgeGraphService(GraphConfig(mode='unified', unified_source=Source(
        source_id='unified', label='test', working_dir=str(path))))
    try:
        english = await service.search('unified', 'Sample A')
        chinese = await service.search('unified', '中文：Sample A')
        assert english['items'] == chinese['items']
        node = english['items'][0]
        assert node['id'] == opaque('n_', 'unified', 'Sample A')
        assert node['label'] == '中文：Sample A'
        assert node['entity_type'] == '中文：concept'
        detail = await service.detail('unified', node['id'])
        assert detail['original_label'] == 'Sample A'
        edge = (await service.subgraph('unified'))['edges'][0]
        detail = await service.detail('unified', edge['id'], True)
        assert detail['source_label'].startswith('中文：')
        assert detail['target_label'].startswith('中文：')
    finally:
        await service.close()
    before_calls = state['calls'].copy()
    work, state = display.prepare(backup, result['revision'])
    await display.run(work, state, publish=True)
    assert state['calls'] == before_calls
    with pytest.raises(ValueError, match='已经完成'):
        display.prepare(backup.with_name('another-backup'))


@pytest.mark.asyncio
async def test_embedding_failure_resumes_translations(source):
    store, original, backup = source
    async def invalid(texts, **kwargs):
        return np.zeros((len(texts), 3))
    localizer = KnowledgeLocalizationService(store, translate, embedding(invalid), SETTINGS)
    work, state = localizer.prepare(backup)
    with pytest.raises(ValueError, match='(?i)embedding'):
        await localizer.run(work, state, publish=True)
    assert store.current()['revision'] == original['revision']
    async def no_translation(*args, **kwargs):
        raise AssertionError('已保存的字段不能再次请求模型')
    recovered = KnowledgeLocalizationService(store, no_translation, embedding(), SETTINGS)
    work, state = recovered.prepare(backup, state['revision'])
    result = await recovered.run(work, state, publish=True)
    assert result['counts'] == original['counts']


@pytest.mark.asyncio
async def test_pointer_failure_reconciles_validated_publication(source):
    store, original, backup = source
    localizer = KnowledgeLocalizationService(store, translate, embedding(), SETTINGS)
    work, state = localizer.prepare(backup)
    def fault(point):
        if point == 'localization_before_pointer':
            raise RuntimeError('pointer failure')
    store.fault = fault
    with pytest.raises(RuntimeError):
        await localizer.run(work, state, publish=True)
    assert store.current()['revision'] == original['revision']
    store.fault = lambda point: None
    work, state = localizer.prepare(backup, state['revision'])
    result = await localizer.run(work, state, publish=True)
    assert store.current()['revision'] == result['revision']


@pytest.mark.asyncio
async def test_localized_replay_fails_before_storage_mutation(source):
    store, original, backup = source
    localizer = KnowledgeLocalizationService(store, translate, embedding(), SETTINGS)
    work, state = localizer.prepare(backup)
    result = await localizer.run(work, state)
    snapshot = work / 'snapshot'
    adapter = UnifiedLightRAGAdapter(snapshot, result, llm=extract, embedding=embedding())
    # Processed inherited documents can be read without replay.
    await adapter.build()
    statuses = read_json(snapshot / 'kv_store_doc_status.json')
    statuses['doc-a']['status'] = 'failed'
    atomic_json(snapshot / 'kv_store_doc_status.json', statuses)
    with pytest.raises(ImportFailure) as exc:
        await adapter.build()
    assert exc.value.code == 'LOCALIZED_REPLAY_UNSUPPORTED'
    with pytest.raises(ImportFailure):
        await adapter.rag.process_single_document(doc_id='doc-a')


@pytest.mark.asyncio
async def test_vector_and_source_corruption_rejected(source):
    import networkx as nx
    store, original, backup = source
    localizer = KnowledgeLocalizationService(store, translate, embedding(), SETTINGS)
    work, state = localizer.prepare(backup)
    result = await localizer.run(work, state)
    path = work / 'snapshot' / 'vdb_entities.json'
    data = read_json(path)
    data['data'][0]['content'] = 'wrong'
    atomic_json(path, data)
    with pytest.raises(ValueError, match='内容'):
        validate_vectors(work / 'snapshot', nx.read_graphml(work / 'snapshot' / 'graph_chunk_entity_relation.graphml'), 4)
    with pytest.raises(ValueError, match='模型'):
        KnowledgeLocalizationService(store, translate, embedding(), dict(SETTINGS, embedding_model_name='different')).prepare(backup)
