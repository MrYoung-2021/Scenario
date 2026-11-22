import copy
import asyncio
import json

import numpy as np
import pytest
from lightrag.utils import EmbeddingFunc
from lightrag.utils import logger as native_logger
from rag.unified_lightrag_adapter import CONTRACT, ImportFailure, UnifiedLightRAGAdapter, digest


async def fake_llm(prompt, **kwargs):
    if kwargs.get('response_format', {}).get('type') in ('json_schema', 'json_object'):
        return json.dumps(dict(entities=[
            dict(name='Sample A', type='concept', description='Sample A.'),
            dict(name='Sample B', type='concept', description='Sample B.')],
            relationships=[dict(source='Sample A', target='Sample B', keywords='reference', description='A references B.')]))
    return ('entity<|#|>Sample A<|#|>concept<|#|>Sample A.\n'
            'entity<|#|>Sample B<|#|>concept<|#|>Sample B.\n'
            'relation<|#|>Sample A<|#|>Sample B<|#|>reference<|#|>A references B.\n<|COMPLETE|>')


async def fake_embed(texts, **kwargs):
    return np.array([[1.0, 0.5, 0.25, 0.1] for _ in texts])


def embedding():
    return EmbeddingFunc(embedding_dim=4, max_token_size=2048, func=fake_embed)


def frozen_manifest():
    docs = {}
    for did, side in [('doc-a', 'red'), ('doc-b', 'blue')]:
        content = 'Sample A references Sample B. 相同正文重复段落。'
        docs[did] = dict(content=content, track_id='test', chunks=[
            dict(chunk_id=f'{did}-c{i}', content=content, content_hash=digest(content),
                 category='environment', side=side, location={'paragraph': i + 1}) for i in range(2)])
    return dict(contract=CONTRACT, documents=docs, fingerprint=digest(docs))


@pytest.fixture
def native_caplog(caplog):
    native_logger.addHandler(caplog.handler)
    try:
        yield caplog
    finally:
        native_logger.removeHandler(caplog.handler)


@pytest.mark.asyncio
async def test_real_storage_roundtrip_and_resume(tmp_path):
    manifest = frozen_manifest()
    adapter = UnifiedLightRAGAdapter(tmp_path, manifest, llm=fake_llm, embedding=embedding())
    await adapter.build()
    counts = adapter.validate(tmp_path, manifest)
    assert counts['vectors']['chunks'] == 4
    assert counts['nodes'] == 2 and counts['edges'] == 1
    reopened = UnifiedLightRAGAdapter(tmp_path, manifest, llm=fake_llm, embedding=embedding())
    await reopened.build()
    assert reopened.validate(tmp_path, manifest) == counts
    records = json.loads((tmp_path / 'vdb_chunks.json').read_text())['data']
    assert {r['side'] for r in records} == {'red', 'blue'}
    broken = copy.deepcopy(manifest)
    broken['documents']['doc-a']['chunks'][0]['side'] = 'shared'
    with pytest.raises(ImportFailure, match='不一致'):
        adapter.validate(tmp_path, broken)
    # Corruption must fail the frozen-set gate, never publish partial records.
    for field, value in [('content','truncated'),('category',None),('full_doc_id','wrong-source'),('location',{'page':999})]:
        path = tmp_path/'kv_store_text_chunks.json'
        original = path.read_bytes()
        data = json.loads(original)
        data['doc-a-c0'][field] = value
        path.write_text(json.dumps(data),encoding='utf-8')
        try:
            with pytest.raises(ImportFailure) as failure:
                adapter.validate(tmp_path,manifest)
            assert failure.value.code == 'CHUNK_SET_MISMATCH'
        finally:
            path.write_bytes(original)


@pytest.mark.asyncio
async def test_default_chinese_language_reaches_native_extraction_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv('SUMMARY_LANGUAGE', 'English')
    calls = []
    async def provider(prompt, **kwargs):
        calls.append((prompt, kwargs))
        response = await fake_llm(prompt, **kwargs)
        return response.replace('Sample A', '甲计划').replace('Sample B', '乙流程').replace('concept', '方法')
    adapter = UnifiedLightRAGAdapter(tmp_path, single_chunk_manifest(), llm=provider, embedding=embedding())
    adapter.rag.entity_extraction_use_json = False
    adapter.rag.entity_extract_max_gleaning = 1
    await adapter.build()
    assert adapter.rag.addon_params['language'] == 'Chinese'
    assert len(calls) == 2 and any(k.get('history_messages') for _, k in calls)
    for _, kwargs in calls:
        system = kwargs['system_prompt']
        assert 'must be written in `Chinese`' in system
        for field in ('entity_name', 'entity_type', 'entity_description', 'source_entity',
                'target_entity', 'relationship_keywords', 'relationship_description'):
            assert field in system
        assert '- 方法（method）' in system and '- 未知（unknown）' in system
        assert '而不是括号中的英文代号' in system
    import networkx as nx
    graph = nx.read_graphml(tmp_path / 'graph_chunk_entity_relation.graphml')
    assert set(graph.nodes) == {'甲计划', '乙流程'}
    assert all(a['entity_type'] == '方法' for _, a in graph.nodes(data=True))
    assert set(map(frozenset, graph.edges)) == {frozenset(('甲计划', '乙流程'))}


def test_callback_removal_fails_closed(tmp_path):
    adapter = UnifiedLightRAGAdapter(tmp_path, frozen_manifest(), llm=fake_llm, embedding=embedding())
    adapter.rag.chunking_func = lambda *args: []
    with pytest.raises(ImportFailure) as error:
        adapter.check_contract()
    assert error.value.code == 'CHUNKING_CONFIGURATION_MISMATCH'


@pytest.mark.parametrize('budget,accepted', [(2048, True), (1200, True), (1199, False)])
def test_frozen_callback_accepts_1200_tokens_within_model_budget(tmp_path, budget, accepted):
    from lightrag.utils import TiktokenTokenizer
    manifest = frozen_manifest()
    content = 'word' + ' word' * 1199
    doc = manifest['documents']['doc-a']
    doc['content'] = content
    doc['chunks'] = [{**doc['chunks'][0], 'content': content, 'content_hash': digest(content)}]
    manifest['fingerprint'] = digest(manifest['documents'])
    adapter = UnifiedLightRAGAdapter(tmp_path, manifest, llm=fake_llm,
        embedding=EmbeddingFunc(embedding_dim=4, max_token_size=budget, func=fake_embed))
    token = adapter.context.set('doc-a')
    try:
        if accepted:
            rows = adapter.consume_frozen(TiktokenTokenizer(), content, None, False, 0, 1200)
            assert len(rows) == 1 and rows[0]['tokens'] == 1200 and rows[0]['content'] == content
        else:
            with pytest.raises(ImportFailure) as failure:
                adapter.consume_frozen(TiktokenTokenizer(), content, None, False, 0, 1200)
            assert failure.value.code == 'CHUNK_SET_MISMATCH'
    finally:
        adapter.context.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['vectors','graph'])
async def test_native_failed_vector_write_resumes_same_frozen_chunks(tmp_path, phase):
    manifest = frozen_manifest()
    adapter = UnifiedLightRAGAdapter(tmp_path,manifest,llm=fake_llm,embedding=embedding())
    storage = adapter.rag.chunks_vdb if phase == 'vectors' else adapter.rag.chunk_entity_relation_graph
    method = 'upsert' if phase == 'vectors' else 'upsert_edge'
    original = getattr(storage,method)
    calls = []
    async def fail_once(*args,**kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError('injected chunk vector write failure')
        return await original(*args,**kwargs)
    setattr(storage,method,fail_once)
    with pytest.raises(ImportFailure):
        await adapter.build()
    reopened = UnifiedLightRAGAdapter(tmp_path,manifest,llm=fake_llm,embedding=embedding())
    await reopened.build()
    assert reopened.validate(tmp_path,manifest)['vectors']['chunks'] == 4


def single_chunk_manifest():
    manifest = frozen_manifest()
    manifest['documents'] = {'doc-a': manifest['documents']['doc-a']}
    manifest['documents']['doc-a']['chunks'] = manifest['documents']['doc-a']['chunks'][:1]
    manifest['fingerprint'] = digest(manifest['documents'])
    return manifest


@pytest.mark.asyncio
@pytest.mark.parametrize('embedding_changed', [False, True])
async def test_partial_extraction_failure_reuses_completed_chunks_on_retry(tmp_path, native_caplog, embedding_changed):
    manifest = single_chunk_manifest()
    doc = manifest['documents']['doc-a']
    completed = doc['chunks'][0]
    failed_text = 'RETRY_FAILURE has a reference to Sample A.'
    doc['chunks'].append({**completed, 'chunk_id': 'doc-a-c1', 'content': failed_text,
        'content_hash': digest(failed_text), 'location': {'paragraph': 2}})
    doc['content'] = '\n\n'.join(c['content'] for c in doc['chunks'])
    manifest['fingerprint'] = digest(manifest['documents'])
    completed_checkpoint = asyncio.Event()
    async def fail_partially(prompt, **kwargs):
        if 'RETRY_FAILURE' in prompt or 'RETRY_FAILURE' in json.dumps(kwargs.get('history_messages', [])):
            await asyncio.wait_for(completed_checkpoint.wait(), 5)
            raise OSError('synthetic exhausted model quota')
        return await fake_llm(prompt, **kwargs)
    adapter = UnifiedLightRAGAdapter(tmp_path, manifest, llm=fail_partially, embedding=embedding(),
        extraction_config={'chat_model_name': 'original-model'})
    original_write = adapter.progress.write
    def record_completion(cid, chunk, result):
        original_write(cid, chunk, result)
        if cid == completed['chunk_id']:
            completed_checkpoint.set()
    adapter.progress.write = record_completion
    with pytest.raises(ImportFailure):
        await adapter.build()
    cache = json.loads((tmp_path / 'kv_store_llm_response_cache.json').read_text())
    assert any(row.get('cache_type') == 'extract' for row in cache.values())
    assert adapter.metrics['chunk_extractions_completed'] == 1
    saved = adapter.progress.path(completed['chunk_id']).read_bytes()
    vector_path = tmp_path / 'vdb_chunks.json'
    old_vectors = {r['__id__']: r for r in json.loads(vector_path.read_text())['data']}
    assert len(old_vectors) == 2
    calls = []
    async def recovered_provider(prompt, **kwargs):
        calls.append(prompt)
        return await fake_llm(prompt, **kwargs)
    embedded = []
    dimension = 6 if embedding_changed else 4
    async def tracked_embedding(texts, **kwargs):
        embedded.extend(texts)
        if embedding_changed:
            return np.ones((len(texts), dimension))
        return await fake_embed(texts, **kwargs)
    replacement = EmbeddingFunc(embedding_dim=dimension, max_token_size=2048, func=tracked_embedding)
    if embedding_changed:
        from services.unified_knowledge_store import UnifiedKnowledgeStore
        manifest['index_model_settings'] = dict(embedding_model_name='old', dimensions=4)
        store = UnifiedKnowledgeStore(tmp_path, dict(index_model_settings=dict(embedding_model_name='new', dimensions=dimension)), None)
        await store.migrate_vectors(tmp_path, manifest, replacement)
    reopened = UnifiedLightRAGAdapter(tmp_path, manifest, llm=recovered_provider,
        embedding=replacement,
        extraction_config={'chat_model_name': 'replacement-model'})
    native_caplog.clear()
    await reopened.build()
    messages = [r.getMessage() for r in native_caplog.records if r.getMessage().startswith('Chunk ')]
    assert [m.split()[:4] for m in messages] == [['Chunk', '1', 'of', '2'], ['Chunk', '2', 'of', '2']]
    assert 'resumed 1 completed' in messages[0]
    assert 'doc-a-c1' in messages[1]
    assert reopened.metrics['native_failed_retry']
    assert calls
    assert all(completed['content'] not in prompt for prompt in calls)
    for chunk in doc['chunks']:
        assert embedded.count(chunk['content']) == int(embedding_changed)
    assert reopened.metrics['chunk_vectors_submitted'] == 0
    assert reopened.metrics['chunk_vectors_reused'] == 2
    assert reopened.metrics['chunk_extractions_reused'] == 1
    assert reopened.metrics['chunk_extractions_completed'] == 1
    assert reopened.progress.path(completed['chunk_id']).read_bytes() == saved
    assert json.loads(reopened.progress.path('doc-a-c1').read_text())['model'] == 'replacement-model'
    new_vectors = {r['__id__']: r for r in json.loads(vector_path.read_text())['data']}
    if embedding_changed:
        assert {cid: {k: v for k, v in row.items() if k != 'vector'} for cid, row in new_vectors.items()} == {
            cid: {k: v for k, v in row.items() if k != 'vector'} for cid, row in old_vectors.items()}
    else:
        assert new_vectors == old_vectors
    assert reopened.validate(tmp_path, manifest)['vectors']['chunks'] == 2


@pytest.mark.asyncio
async def test_cancelled_extraction_keeps_completed_chunk_and_drains_pending_tasks(tmp_path):
    manifest = single_chunk_manifest()
    doc = manifest['documents']['doc-a']
    template = doc['chunks'][0]
    doc['chunks'].append({**template, 'chunk_id': 'doc-a-c1', 'content': 'CANCEL_PENDING references Sample A.',
        'content_hash': digest('CANCEL_PENDING references Sample A.'), 'location': {'paragraph': 2}})
    doc['content'] = '\n\n'.join(c['content'] for c in doc['chunks'])
    manifest['fingerprint'] = digest(manifest['documents'])
    completed = asyncio.Event()
    provider_release = asyncio.Event()
    provider_finished = asyncio.Event()
    async def provider(prompt, **kwargs):
        if 'CANCEL_PENDING' in prompt:
            try:
                await asyncio.wait_for(provider_release.wait(), 5)
            finally:
                provider_finished.set()
        return await fake_llm(prompt, **kwargs)
    adapter = UnifiedLightRAGAdapter(tmp_path, manifest, llm=provider, embedding=embedding())
    original_write = adapter.progress.write
    def write(cid, chunk, result, **kwargs):
        original_write(cid, chunk, result, **kwargs)
        completed.set()
    adapter.progress.write = write
    task = asyncio.create_task(adapter.build())
    await asyncio.wait_for(completed.wait(), 5)
    task.cancel()
    provider_release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    await asyncio.wait_for(provider_finished.wait(), 5)
    assert len(list(adapter.progress.directory.glob('*.json'))) == 1
    calls = []
    async def recovered_provider(prompt, **kwargs):
        calls.append(prompt)
        return await fake_llm(prompt, **kwargs)
    reopened = UnifiedLightRAGAdapter(tmp_path, manifest, llm=recovered_provider, embedding=embedding())
    await reopened.build()
    # A native provider response already in flight may complete while the
    # caller cancels; complete linked caches are also valid recovery progress.
    assert reopened.metrics['chunk_extractions_reused'] >= 1
    assert reopened.metrics['chunk_extractions_completed'] + reopened.metrics['chunk_extractions_reused'] == 2
    assert all(template['content'] not in prompt for prompt in calls)
    assert reopened.metrics['chunk_vectors_submitted'] == 0
    assert reopened.validate(tmp_path, manifest)['vectors']['chunks'] == 2
