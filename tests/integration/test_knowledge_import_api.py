import asyncio
import json
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import numpy as np
import pytest
from lightrag.utils import EmbeddingFunc
from api.knowledge_import_routes import router
from services.document_parse_service import parse_document
from services.knowledge_import_service import KnowledgeImportService


async def llm(prompt, **kwargs):
    if kwargs.get('response_format', {}).get('type') in ('json_schema', 'json_object'):
        return json.dumps(dict(entities=[
            dict(name='Common', type='concept', description='Common concept.'),
            dict(name='Other', type='concept', description='Other.')],
            relationships=[dict(source='Common', target='Other', keywords='reference', description='Reference.')]))
    return 'entity<|#|>Common<|#|>concept<|#|>Common concept.\nentity<|#|>Other<|#|>concept<|#|>Other.\nrelation<|#|>Common<|#|>Other<|#|>reference<|#|>Reference.\n<|COMPLETE|>'


async def embed(texts, **kwargs):
    return np.array([[1., 0.5, 0.25, 0.1] for _ in texts])


def models():
    return llm, EmbeddingFunc(embedding_dim=4, max_token_size=2048, func=embed)


async def parser(path, ext, config):
    return parse_document(path, ext, config)


async def wait_batch(client, iid, statuses):
    for _ in range(200):
        data = (await client.get('/api/knowledge-imports/' + iid)).json()
        if data['status'] in statuses:
            return data
        await asyncio.sleep(0.05)
    raise AssertionError(data)


@pytest.mark.asyncio
async def test_final_body_vector_is_reused_after_review_restart_and_native_build(tmp_path):
    from services.knowledge_import_service import load_config
    config = load_config()
    config['index_model_settings']['dimensions'] = 8
    config['chunk_packing']['enabled'] = True  # Retired switch cannot mutate final-profile bodies.
    labels = list(config['classification_semantic']['prototypes'])
    vectors = {text: np.eye(8)[labels.index(label)]
        for label, texts in config['classification_semantic']['prototypes'].items() for text in texts}
    calls = []
    async def tracked(texts, **kwargs):
        calls.extend(texts)
        return np.array([vectors.get(text, np.eye(8)[0]) for text in texts])
    def provider():
        return llm, EmbeddingFunc(embedding_dim=8, max_token_size=2048, func=tracked)
    service = KnowledgeImportService(tmp_path, config=config, parser=parser, model_provider=provider)
    await service.open(start_worker=False)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    from lightrag.utils import TiktokenTokenizer
    tokenizer = TiktokenTokenizer()
    repeats = 1
    while len(tokenizer.encode('\n\n'.join(f'中国军队的导弹射程为{100 + i}千米。' * (repeats + 1) for i in range(4)))) <= 1150:
        repeats += 1
    text = '# 总章\n\n' + '\n\n'.join(f'## 小节{i}\n\n' + f'中国军队的导弹射程为{100 + i}千米。' * repeats for i in range(4))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            uploaded = (await client.post('/api/knowledge-imports', files={'files': ('semantic.md', text.encode())},
                headers={'Idempotency-Key': 'semantic-cache'})).json()
            iid = uploaded['import_id']
            cfg = dict(document_id=uploaded['documents'][0]['document_id'], classification_mode='auto',
                category='task', side='blue')
            assert (await client.post(f'/api/knowledge-imports/{iid}/start', json=dict(
                expected_version=uploaded['version'], preview_before_build=True, documents=[cfg]))).status_code == 202
            await service._execute(iid)
            saved = await service.repo.get(iid)
            assert saved['status'] == 'needs_review', saved.get('error')
            doc = saved['documents'][0]
            assert len(doc['chunks']) == 1 and 'chunk_packing' not in doc
            chunk = doc['chunks'][0]
            assert 1000 < len(tokenizer.encode(chunk['content'])) <= 1200
            original = {key: chunk[key] for key in ('content', 'content_hash', 'location', 'chunk_id')}
            assert (chunk['category'], chunk['side']) == ('environment', 'red')
            assert chunk['classification_evidence']['category']['overrode_rule']
            assert len(chunk['location']['segments']) == 4
            assert calls.count(chunk['content']) == 1
            await service.close()
            await service.open(start_worker=False)
            edited = await client.patch(f'/api/knowledge-imports/{iid}/chunks', json=dict(expected_version=saved['version'],
                edits=[dict(chunk_id=chunk['chunk_id'], category='weapon', side='blue')]))
            assert edited.status_code == 200
            saved = await service.repo.get(iid)
            manual = saved['documents'][0]['chunks'][0]
            assert manual['classification_evidence'] == {'mode': 'manual'}
            assert 'category_score' not in manual and 'side_score' not in manual
            assert {key: manual[key] for key in original} == original
            assert (await client.post(f'/api/knowledge-imports/{iid}/continue', json=dict(
                expected_version=saved['version']))).status_code == 202
            await service._execute(iid)
            done = await service.repo.get(iid)
            assert done['status'] == 'succeeded', done.get('error')
            assert calls.count(chunk['content']) == 1  # Includes classification and all native flushes.
            assert done['build_metrics']['embedding_cache_hits'] >= 1
            path = tmp_path / 'versions' / done['revision']
            row = json.loads((path / 'vdb_chunks.json').read_text())['data'][0]
            assert (row['__id__'], row['content'], row['category'], row['side']) == (
                chunk['chunk_id'], chunk['content'], 'weapon', 'blue')
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_packing_commit_failure_rolls_back_and_retry_keeps_review_edits(tmp_path, monkeypatch):
    from services.knowledge_import_service import load_config
    config = load_config()
    config['chunker_version'] = 'paragraph-sentence-v2'
    config['chunk_packing']['enabled'] = True
    config['classification_semantic']['enabled'] = False
    service = KnowledgeImportService(tmp_path, config=config, parser=parser, model_provider=models)
    await service.open(start_worker=False)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    text = '# 总章\n\n' + '\n\n'.join(f'## 小节{i}\n\n地形影响部队行动，能见度影响观察。' for i in range(4))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            batch = (await client.post('/api/knowledge-imports', files={'files': ('packing.md', text.encode())},
                headers={'Idempotency-Key': 'packing'})).json()
            iid = batch['import_id']
            cfg = dict(document_id=batch['documents'][0]['document_id'], classification_mode='auto', category='environment', side='shared')
            assert (await client.post(f'/api/knowledge-imports/{iid}/start', json=dict(
                expected_version=batch['version'], preview_before_build=True, documents=[cfg]))).status_code == 202
            execute = service.repo.conn.execute
            failed = False
            async def fail_packed_insert(sql, parameters=()):
                nonlocal failed
                if not failed and sql.startswith('INSERT INTO import_chunks') and '-p' in parameters[0]:
                    failed = True
                    raise OSError('synthetic commit failure after old chunks deleted')
                return await execute(sql, parameters)
            monkeypatch.setattr(service.repo.conn, 'execute', fail_packed_insert)
            await service._execute(iid)
            saved = await service.repo.get(iid)
            assert failed and saved['status'] == 'failed'
            doc = saved['documents'][0]
            assert len(doc['chunks']) == 4 and 'chunk_packing' not in doc
            assert all(c['classified'] and c['reviewed'] for c in doc['chunks'])
            count = await (await execute('SELECT COUNT(*) FROM import_chunks')).fetchone()
            assert count[0] == 4
            assert (await client.post(f'/api/knowledge-imports/{iid}/retry', json=dict(expected_version=saved['version']))).status_code == 202
            await service._execute(iid)
            saved = await service.repo.get(iid)
            assert saved['status'] == 'needs_review'
            doc = saved['documents'][0]
            assert len(doc['chunks']) == 1
            assert doc['chunk_packing']['before_chunks'] == 4 and doc['chunk_packing']['after_chunks'] == 1
            count = await (await execute('SELECT COUNT(*) FROM import_chunks')).fetchone()
            assert count[0] == 1  # No superseded source rows remain in the ledger.
            cid = doc['chunks'][0]['chunk_id']
            original_stats = doc['chunk_packing']
            await service.close()
            await service.open(start_worker=False)
            assert (await client.patch(f'/api/knowledge-imports/{iid}/chunks', json=dict(expected_version=saved['version'],
                edits=[dict(chunk_id=cid, category='weapon', side='blue')]))).status_code == 200
            saved = await service.repo.get(iid)
            assert (await client.post(f'/api/knowledge-imports/{iid}/cancel', json=dict(expected_version=saved['version']))).status_code in (200, 202)
            saved = await service.repo.get(iid)
            assert (await client.post(f'/api/knowledge-imports/{iid}/retry', json=dict(expected_version=saved['version']))).status_code == 202
            await service._execute(iid)
            saved = await service.repo.get(iid)
            doc = saved['documents'][0]
            assert doc['chunk_packing'] == original_stats
            assert [(c['chunk_id'], c['category'], c['side']) for c in doc['chunks']] == [(cid, 'weapon', 'blue')]
            assert (await client.post(f'/api/knowledge-imports/{iid}/continue', json=dict(expected_version=saved['version']))).status_code == 202
            await service._execute(iid)
            saved = await service.repo.get(iid)
            assert saved['status'] == 'succeeded', saved.get('error')
            assert saved['build_metrics']['llm_callback_calls'] == 2
            assert saved['build_metrics']['llm_token_usage'] is None
            hit = await service.store.search('地形', category='weapon', side='blue')
            assert hit['items'][0]['chunk_id'] == cid
            assert len(hit['items'][0]['source']['location']['segments']) == 4
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_old_batch_without_packing_snapshot_keeps_original_chunks(tmp_path):
    from services.knowledge_import_service import load_config
    config = load_config()
    config['chunker_version'] = 'paragraph-sentence-v2'
    packing = config.pop('chunk_packing')
    service = KnowledgeImportService(tmp_path, config=config, parser=parser, model_provider=models)
    await service.open(start_worker=False)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            batch = (await client.post('/api/knowledge-imports', files={'files': ('old.md',
                '# 总章\n\n## 一\n\n地形影响行动。\n\n## 二\n\n气象影响观察。'.encode())},
                headers={'Idempotency-Key': 'old'})).json()
            iid = batch['import_id']
            assert (await client.post(f'/api/knowledge-imports/{iid}/start', json=dict(expected_version=batch['version'],
                preview_before_build=True, documents=[dict(document_id=batch['documents'][0]['document_id'],
                    classification_mode='manual', category='environment', side='shared')]))).status_code == 202
            service.config['chunk_packing'] = packing
            assert service.processing_compatible(await service.repo.get(iid))
            await service._execute(iid)
            saved = await service.repo.get(iid)
            assert saved['status'] == 'needs_review'
            assert len(saved['documents'][0]['chunks']) == 2
            assert 'chunk_packing' not in saved['documents'][0]
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('content,category,side,defaulted', [
    ('无明确类别和阵营的内容。', 'task', 'blue', ['category', 'side']),
    ('导弹射程为 100 千米。', 'weapon', 'blue', ['side']),
    ('中国军队的导弹射程为 100 千米。', 'weapon', 'red', []),
    ('Chinese missiles carry conventional warheads.', 'weapon', 'red', []),
    ('Sea state affects movement.', 'environment', 'blue', ['side']),
    ('France lists battalions, brigades and personnel.', 'formation', 'blue', []),
    ('Side-independent air defense principles apply to both sides.', 'task', 'shared', []),
])
async def test_rules_use_document_defaults_per_field_without_models(tmp_path, content, category, side, defaulted):
    def forbidden():
        raise AssertionError('preview classification must not access an index model')
    service = KnowledgeImportService(tmp_path, parser=parser, model_provider=forbidden)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        try:
            batch = (await client.post('/api/knowledge-imports', files={'files': ('rules.md', content.encode())},
                headers={'Idempotency-Key': 'rules'})).json()
            iid = batch['import_id']
            cfg = dict(document_id=batch['documents'][0]['document_id'], classification_mode='auto', category='task', side='blue')
            response = await client.post(f'/api/knowledge-imports/{iid}/start', json=dict(expected_version=1,
                preview_before_build=True, documents=[cfg]))
            assert response.status_code == 202, response.text
            done = await wait_batch(client, iid, {'needs_review', 'failed'})
            assert done['status'] == 'needs_review' and done['review_summary']['needs_review'] == 0
            rows = (await client.get(f'/api/knowledge-imports/{iid}/chunks?include_content=true')).json()['items']
            assert len(rows) == 1
            row = rows[0]
            assert (row['category'], row['side'], row['defaulted_fields']) == (category, side, defaulted)
            assert row['content'] == content and row['reviewed'] and row['classified']
            if defaulted:
                assert '使用文件缺省值' in row['reason']
            assert (await service.repo.get(iid))['documents'][0]['configuration'] == cfg
            assert service.store.current() is None
        finally:
            await service.close()


@pytest.mark.asyncio
async def test_start_rejects_missing_null_and_multiple_defaults(tmp_path):
    service = KnowledgeImportService(tmp_path, parser=parser, model_provider=models)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        try:
            batch = (await client.post('/api/knowledge-imports', files={'files': ('rules.md', b'Common references Other.')},
                headers={'Idempotency-Key': 'defaults'})).json()
            iid = batch['import_id']
            for mode in ('auto', 'manual'):
                for field in ('category', 'side'):
                    for value in ('missing', None, [], ['task', 'weapon'], 'all'):
                        cfg = dict(document_id=batch['documents'][0]['document_id'], classification_mode=mode, category='task', side='blue')
                        if value == 'missing':
                            cfg.pop(field)
                        else:
                            cfg[field] = value
                        response = await client.post(f'/api/knowledge-imports/{iid}/start',
                            json=dict(expected_version=1, documents=[cfg]))
                        assert response.status_code == 422, response.text
            saved = await service.repo.get(iid)
            assert saved['version'] == 1 and saved['status'] == 'awaiting_configuration'
        finally:
            await service.close()


@pytest.mark.asyncio
async def test_upload_review_publish_probe_resume(tmp_path):
    calls = []
    async def classifier(*args):
        calls.append(1)
        raise AssertionError('manual must not classify')
    service = KnowledgeImportService(tmp_path, parser=parser, classifier=classifier, model_provider=models)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        try:
            response = await client.post('/api/knowledge-imports', files=[('files', ('red.md', b'# Test\nCommon references Other.')), ('files', ('blue.md', b'# Test\nCommon references Other.'))], headers={'Idempotency-Key': 'a'})
            assert response.status_code == 201, response.text
            batch = response.json()
            iid = batch['import_id']
            assert batch['status'] == 'awaiting_configuration' and not calls
            data = dict(expected_version=batch['version'], preview_before_build=True, documents=[dict(document_id=d['document_id'], classification_mode='manual', category=c, side=s) for d, s, c in zip(batch['documents'], ['red', 'blue'], ['environment','task'])])
            response = await client.post(f'/api/knowledge-imports/{iid}/start', json=data)
            assert response.status_code == 202, response.text
            batch = await wait_batch(client, iid, {'needs_review', 'failed'})
            assert batch['status'] == 'needs_review', batch
            assert batch['documents'][1]['content_matches'][0]['name'] == 'red.md'
            chunks = (await client.get(f'/api/knowledge-imports/{iid}/chunks')).json()
            assert {r['side'] for r in chunks['items']} == {'red', 'blue'}
            response = await client.post(f'/api/knowledge-imports/{iid}/continue', json={'expected_version': batch['version']})
            assert response.status_code == 202, response.text
            batch = await wait_batch(client, iid, {'succeeded', 'failed'})
            assert batch['status'] == 'succeeded', batch
            assert not calls
            before = {str(p): p.read_bytes() for p in (tmp_path / 'versions').rglob('*') if p.is_file()}
            response = await client.post('/api/knowledge-imports/probe', json={'query': 'Common', 'side': 'red'})
            assert response.status_code == 200, response.text
            assert len(response.json()['items']) == 1
            assert response.json()['items'][0]['side'] == 'red'
            from schemas.retrieval import RetrievalQuery
            from services.unified_retrieval_service import UnifiedKnowledgeBackend
            agent_backend = UnifiedKnowledgeBackend(tmp_path, model_provider=models, config=service.config)
            agent_items = await agent_backend.retrieve(
                RetrievalQuery(query='Common', category='task', side='blue'), top_k=5)
            assert len(agent_items) == 1
            assert agent_items[0].metadata['side'] == 'blue'
            assert agent_items[0].metadata['name'] == 'blue.md'
            assert agent_items[0].metadata['revision'] == batch['revision']
            assert not agent_items[0].verified
            from schemas.knowledge_graph import GraphConfig
            from services.knowledge_graph_service import KnowledgeGraphService
            graph = KnowledgeGraphService(GraphConfig(mode='unified'))
            graph.publication_root = str(tmp_path)
            try:
                stats = await graph.stats('unified',category='task',side='blue')
                assert stats['filtered_vectors']['chunks'] == 1
                assert stats['filtered_vectors']['entities'] == stats['vectors']['entities']
                assert (await graph.stats('unified',side='shared'))['filtered_vectors']['chunks'] == 0
                assert (await graph.stats('unified',['environment','blue_task']))['filtered_vectors']['chunks'] == 2
            finally:
                await graph.close()
            response = await client.post(f'/api/knowledge-imports/{iid}/retry', json={'expected_version': 1})
            assert response.status_code == 202
            assert before == {str(p): p.read_bytes() for p in (tmp_path / 'versions').rglob('*') if p.is_file()}
        finally:
            await service.close()


@pytest.mark.asyncio
async def test_disabled_and_validation(tmp_path, scenario_caplog):
    service = KnowledgeImportService(tmp_path, parser=parser, model_provider=models)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        try:
            r = await client.post('/api/knowledge-imports', files={'files': ('x.txt', b'x')}, headers={'Idempotency-Key': 'x'})
            assert r.status_code == 415
            r = await client.post('/api/knowledge-imports', files={'files': ('x.pdf', b'fake')}, headers={'Idempotency-Key': 'x'})
            assert r.status_code == 422
            r = await client.post('/api/knowledge-imports', files={'files': ('x.md', b'text')}, headers={'Idempotency-Key': 'x', 'Origin': 'http://other'})
            assert r.status_code == 403
            error = r.json()['error']
            record = next(r for r in reversed(scenario_caplog.records) if 'event=knowledge_import_request_failed' in r.getMessage())
            assert f"request_id={error['request_id']}" in record.getMessage()
            assert 'error_code=ORIGIN_REJECTED' in record.getMessage()
            assert 'status_code=403' in record.getMessage()
        finally:
            await service.close()


async def upload_start(client, key, side='shared'):
    response = await client.post('/api/knowledge-imports', files={'files': (key+'.md', ('# '+key+'\nCommon references Other.').encode())}, headers={'Idempotency-Key': key})
    assert response.status_code == 201, response.text
    batch = response.json()
    response = await client.post('/api/knowledge-imports/'+batch['import_id']+'/start', json=dict(expected_version=1,
        documents=[dict(document_id=batch['documents'][0]['document_id'], classification_mode='manual', category='environment', side=side)]))
    assert response.status_code == 202, response.text
    return batch['import_id']


@pytest.mark.asyncio
async def test_index_budget_failure_keeps_publication_and_resumes_without_model_calls(tmp_path, monkeypatch):
    from rag.unified_lightrag_adapter import UnifiedLightRAGAdapter

    service = KnowledgeImportService(tmp_path, parser=parser, model_provider=models)
    service.config['index_model_settings']['dimensions'] = 4
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        try:
            first = await upload_start(client, 'budget-base')
            assert (await wait_batch(client, first, {'succeeded', 'failed'}))['status'] == 'succeeded'
            pointer = service.store.current()
            old_path = service.store.revision_path()
            old_files = {p.name: p.read_bytes() for p in old_path.iterdir() if p.is_file()}
            validations = []
            validate = UnifiedLightRAGAdapter.validate
            def tracked_validate(path, manifest):
                validations.append(path)
                return validate(path, manifest)
            monkeypatch.setattr(UnifiedLightRAGAdapter, 'validate', staticmethod(tracked_validate))
            def exceed_budget(stage):
                if stage == 'after_index':
                    work = next((tmp_path / 'staging').iterdir())
                    names = ('graph_chunk_entity_relation.graphml', 'vdb_chunks.json',
                        'vdb_entities.json', 'vdb_relationships.json')
                    budget = max((work / name).stat().st_size for name in names) + 128
                    path = work / 'vdb_relationships.json'
                    with path.open('ab') as stream:
                        stream.write(b' ' * (budget + 1 - path.stat().st_size))
                    service.config['index_file_bytes'] = budget
            service.store.fault = exceed_budget
            iid = await upload_start(client, 'budget-limited', 'red')
            failed = await wait_batch(client, iid, {'failed', 'succeeded'})
            assert failed['status'] == 'failed', failed
            assert failed['error']['code'] == 'GRAPH_RESOURCE_LIMIT'
            assert 'vdb_relationships.json' in failed['error']['message']
            assert str(service.config['index_file_bytes'] + 1) in failed['error']['message']
            assert str(service.config['index_file_bytes']) in failed['error']['message']
            assert not validations  # Reject before the full index is loaded into memory.
            assert service.store.current() == pointer
            assert old_files == {p.name: p.read_bytes() for p in old_path.iterdir() if p.is_file()}
            checkpoint = await service.repo.get(iid)
            frozen = checkpoint['documents'][0]['chunks']
            original_hash = checkpoint['config_hash']
            await service.close()
            service.config['index_file_bytes'] += 1
            service.store.fault = lambda _: None
            async def forbidden(*args, **kwargs):
                raise AssertionError('validation retry must reuse all completed model work')
            service.parser = forbidden
            service.store.model_provider = lambda: (forbidden,
                EmbeddingFunc(embedding_dim=4, max_token_size=2048, func=forbidden))
            failed = (await client.get(f'/api/knowledge-imports/{iid}')).json()
            assert failed['can_resume'], failed
            response = await client.post(f'/api/knowledge-imports/{iid}/retry',
                json={'expected_version': failed['version']})
            assert response.status_code == 202, response.text
            done = await wait_batch(client, iid, {'succeeded', 'failed'})
            assert done['status'] == 'succeeded', done
            checkpoint = await service.repo.get(iid)
            assert checkpoint['revision'] == failed['revision']
            assert checkpoint['config_hash'] == original_hash
            assert checkpoint['documents'][0]['chunks'] == frozen
            assert done['build_metrics']['llm_callback_calls'] == 0
            assert done['build_metrics']['embedding_texts_submitted'] == 0
            assert validations
            assert old_files == {p.name: p.read_bytes() for p in old_path.iterdir() if p.is_file()}
        finally:
            await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('point', ['before_pointer', 'before_pointer_embedding_change', 'before_pointer_address_change', 'before_pointer_token_change', 'after_pointer'])
async def test_faults_keep_old_revision_and_retry_once(tmp_path, point):
    service = KnowledgeImportService(tmp_path, parser=parser, model_provider=models)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        try:
            first = await upload_start(client, 'first')
            before = await wait_batch(client, first, {'succeeded','failed'})
            assert before['status'] == 'succeeded', before
            old = service.store.current()['revision']
            old_files = {str(p): p.read_bytes() for p in service.store.revision_path().iterdir() if p.is_file()}
            def fault(stage):
                if stage == ('after_pointer' if point == 'after_pointer' else 'before_pointer'):
                    raise OSError('injected fault')
            service.store.fault = fault
            second = await upload_start(client, 'second','red')
            batch = await wait_batch(client, second, {'succeeded','failed'})
            assert old_files == {name: Path(name).read_bytes() for name in old_files}
            if point == 'after_pointer':
                assert batch['status'] == 'succeeded'
            else:
                assert batch['status'] == 'failed'
                assert service.store.current()['revision'] == old
                service.store.fault = lambda _: None
                candidate = tmp_path / 'versions' / batch['revision']
                candidate_files = {str(p): p.read_bytes() for p in candidate.rglob('*') if p.is_file()}
                if point in ('before_pointer_embedding_change', 'before_pointer_address_change', 'before_pointer_token_change'):
                    from rag.unified_lightrag_adapter import digest
                    if point == 'before_pointer_embedding_change':
                        service.config['index_model_settings']['dimensions'] = 6
                    elif point == 'before_pointer_address_change':
                        service.config['index_model_settings']['base_url'] = 'https://embedding.example/v1'
                    else:
                        service.config['index_model_settings']['max_token_size'] = 1024
                    service.config['model_signature'] = digest({**service.config['index_model_settings'],
                        'chat_model_name': service.config['chat_model_name']})
                if point == 'before_pointer_embedding_change':
                    async def replacement_embed(texts, **kwargs):
                        return np.ones((len(texts), 6))
                    service.store.model_provider = lambda: (llm, EmbeddingFunc(embedding_dim=6,
                        max_token_size=2048, func=replacement_embed))
                response = await client.post(f'/api/knowledge-imports/{second}/retry', json={'expected_version':batch['version']})
                assert response.status_code == 202, response.text
                batch = await wait_batch(client, second, {'succeeded','failed'})
                assert batch['status'] == 'succeeded', batch
                if point == 'before_pointer_embedding_change':
                    assert batch['revision'] != candidate.name
                else:
                    assert batch['revision'] == candidate.name
                assert candidate_files == {str(p): p.read_bytes() for p in candidate.rglob('*') if p.is_file()}
            assert len(service.store.manifest()['documents']) == 2
            probe = await client.post('/api/knowledge-imports/probe',json={'query':'Common','side':'red','include_shared':True})
            assert {r['side'] for r in probe.json()['items']} == {'red','shared'}
        finally:
            await service.close()


@pytest.mark.asyncio
async def test_changed_base_refuses_stale_recovery(tmp_path):
    service = KnowledgeImportService(tmp_path, parser=parser, model_provider=models)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        try:
            def fail(stage):
                if stage == 'after_index':
                    raise OSError('interrupted')
            service.store.fault = fail
            stale = await upload_start(client, 'stale')
            assert (await wait_batch(client, stale, {'failed'}))['status'] == 'failed'
            service.store.fault = lambda _: None
            fresh = await upload_start(client, 'fresh')
            assert (await wait_batch(client, fresh, {'succeeded','failed'}))['status'] == 'succeeded'
            old = (await client.get('/api/knowledge-imports/'+stale)).json()
            assert old['requires_rebuild'] and not old['can_resume']
            r = await client.post(f'/api/knowledge-imports/{stale}/retry',json={'expected_version':old['version']})
            assert r.status_code == 409
            assert service.store.current()['import_id'] == fresh
            r = await client.post(f'/api/knowledge-imports/{stale}/rebuild',json={'expected_version':old['version']})
            assert r.status_code == 202, r.text
            rebuilt = await wait_batch(client,stale,{'succeeded','failed'})
            assert rebuilt['status'] == 'succeeded', rebuilt
            assert len(service.store.manifest()['documents']) == 2
        finally:
            await service.close()


@pytest.mark.asyncio
async def test_cancel_interrupts_parse_and_retry_preserves_task(tmp_path):
    waiting = asyncio.Event()
    async def slow_parser(*args):
        waiting.set()
        await asyncio.Event().wait()
    service = KnowledgeImportService(tmp_path, parser=slow_parser, model_provider=models)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
        try:
            iid = await upload_start(client,'cancelled')
            await asyncio.wait_for(waiting.wait(),3)
            batch = (await client.get('/api/knowledge-imports/'+iid)).json()
            r = await client.post(f'/api/knowledge-imports/{iid}/cancel',json={'expected_version':batch['version']})
            assert r.status_code == 200
            batch = await wait_batch(client,iid,{'cancelled'})
            assert service.store.current() is None
            service.parser = parser
            r = await client.post(f'/api/knowledge-imports/{iid}/retry',json={'expected_version':batch['version']})
            assert r.status_code == 202
            batch = await wait_batch(client,iid,{'succeeded','failed'})
            assert batch['status'] == 'succeeded', batch
        finally:
            await service.close()


@pytest.mark.asyncio
async def test_restart_reuses_parse_and_manual_checkpoints(tmp_path):
    from rag.unified_lightrag_adapter import ImportFailure
    parses = []
    async def counted_parser(*args):
        parses.append(1)
        return await parser(*args)
    def unavailable():
        raise ImportFailure('MODEL_UNAVAILABLE','test model unavailable',503)
    service = KnowledgeImportService(tmp_path,parser=counted_parser,model_provider=unavailable)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
        iid = await upload_start(client,'restart','unknown')
        failed = await wait_batch(client,iid,{'failed'})
        frozen = (await service.repo.get(iid))['documents'][0]['chunks']
        await service.close()
        service = KnowledgeImportService(tmp_path,parser=counted_parser,model_provider=models)
        app.state.knowledge_import_service = service
        try:
            response = await client.post(f'/api/knowledge-imports/{iid}/retry',json={'expected_version':failed['version']})
            assert response.status_code == 202, response.text
            result = await wait_batch(client,iid,{'succeeded','failed'})
            assert result['status'] == 'succeeded', result
            assert len(parses) == 1
            assert (await service.repo.get(iid))['documents'][0]['chunks'] == frozen
            assert next(iter(service.store.manifest()['documents'].values()))['chunks'][0]['side'] == 'unknown'
        finally:
            await service.close()


@pytest.mark.asyncio
async def test_queue_upload_limits_cas_and_expired_cleanup(tmp_path):
    from datetime import datetime, timedelta, timezone
    from services.knowledge_import_service import load_config
    config = load_config()
    config['file_bytes']['.md'] = 5
    config['queue_depth'] = 0
    service = KnowledgeImportService(tmp_path,config=config,parser=parser,model_provider=models)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
        try:
            r = await client.post('/api/knowledge-imports',files={'files':('../safe.md',b'12345')},headers={'Idempotency-Key':'limit'})
            assert r.status_code == 201
            batch = r.json()
            assert batch['documents'][0]['name'] == 'safe.md'
            iid = batch['import_id']
            body = dict(expected_version=1,documents=[dict(document_id=batch['documents'][0]['document_id'],classification_mode='manual',category='task',side='unknown')])
            r = await client.post(f'/api/knowledge-imports/{iid}/start',json=body)
            assert r.status_code == 429 and r.json()['error']['code'] == 'IMPORT_QUEUE_FULL'
            assert (await service.repo.get(iid))['status'] == 'awaiting_configuration'
            body['expected_version'] = 2
            assert (await client.post(f'/api/knowledge-imports/{iid}/start',json=body)).status_code == 409
            r = await client.post('/api/knowledge-imports',files={'files':('large.md',b'123456')},headers={'Idempotency-Key':'large'})
            assert r.status_code == 413
            batch = await service.repo.get(iid)
            batch['updated_at'] = (datetime.now(timezone.utc)-timedelta(days=40)).isoformat()
            import json
            await service.repo.conn.execute('UPDATE knowledge_imports SET payload=? WHERE id=?',(json.dumps(batch),iid))
            await service.repo.conn.commit()
            sentinel = tmp_path/'unrelated.txt'
            sentinel.write_text('preserve')
            assert await service.cleanup_expired() == [iid]
            assert sentinel.read_text() == 'preserve'
            assert not (tmp_path/'uploads'/iid).exists()
            assert (await service.detail(iid))['resume_reason'] == '检查点已清理'
        finally:
            await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy_snapshot,embedding_change', [(False, 'model'), (False, 'address'), (False, 'dimensions'), (False, 'token_limit'), (True, 'all')])
async def test_native_model_failure_keeps_existing_publication_and_allows_resume(tmp_path, legacy_snapshot, embedding_change):
    service = KnowledgeImportService(tmp_path, parser=parser, model_provider=models)
    from rag.unified_lightrag_adapter import digest
    service.config['index_model_settings']['dimensions'] = 4
    service.config['model_signature'] = digest({**service.config['index_model_settings'],
        'chat_model_name': service.config['chat_model_name']})
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        try:
            async def start(name, content):
                created = (await client.post('/api/knowledge-imports', files={'files': (name, content)},
                    headers={'Idempotency-Key': name})).json()
                iid = created['import_id']
                response = await client.post(f'/api/knowledge-imports/{iid}/start', json=dict(expected_version=1,
                    documents=[dict(document_id=created['documents'][0]['document_id'], classification_mode='manual', category='task', side='red')]))
                assert response.status_code == 202, response.text
                return await wait_batch(client, iid, {'succeeded', 'failed'})
            original = await start('valid.md', b'Common references Other.')
            assert original['status'] == 'succeeded'
            pointer = service.store.current()
            old_path = service.store.revision_path()
            old_files = {p.name: p.read_bytes() for p in old_path.iterdir() if p.is_file()}
            calls = []
            async def unavailable_provider(prompt, **kwargs):
                calls.append(prompt)
                raise OSError('synthetic model transport failure')
            service.store.model_provider = lambda: (unavailable_provider, models()[1])
            failed = await start('invalid.md', b'Other has another direct reference to Common.')
            assert failed['status'] == 'failed' and failed['error']['code'] == 'BUILD_FAILED'
            assert calls
            assert service.store.current() == pointer
            assert {p.name: p.read_bytes() for p in old_path.iterdir() if p.is_file()} == old_files
            assert len(list((tmp_path / 'versions').iterdir())) == 1
            frozen = (await service.repo.get(failed['import_id']))['documents'][0]['chunks']
            revision = failed['revision']
            checkpoint = await service.repo.get(failed['import_id'])
            if legacy_snapshot:
                checkpoint['processing_config'].pop('index_model_settings')
            checkpoint['config_hash'] = digest(checkpoint['processing_config'])
            await service.repo.save(checkpoint, checkpoint['version'])
            original_config = checkpoint['processing_config'].copy()
            original_hash = checkpoint['config_hash']
            await service.close()
            async def forbidden_parser(*args):
                raise AssertionError('resume must keep parsed and frozen checkpoints')
            service.parser = forbidden_parser
            service.config['chat_model_name'] = 'replacement-model'
            service.config['chat_model_settings']['base_url'] = 'https://replacement.example/v1'
            settings = service.config['index_model_settings']
            if embedding_change in ('model', 'all'):
                settings['embedding_model_name'] = 'replacement-embedding'
            if embedding_change in ('address', 'all'):
                settings['base_url'] = 'https://embedding.example/v1'
            if embedding_change in ('dimensions', 'all'):
                settings['dimensions'] = 6
            if embedding_change in ('token_limit', 'all'):
                settings['max_token_size'] = 1024
            dimension = settings['dimensions']
            reembed = embedding_change in ('model', 'dimensions', 'all')
            embedded = []
            async def replacement_embed(texts, **kwargs):
                embedded.extend(texts)
                if not reembed:
                    return await embed(texts, **kwargs)
                return np.array([list(range(1, dimension + 1)) for _ in texts], dtype=np.float32)
            service.store.model_provider = lambda: (llm, EmbeddingFunc(embedding_dim=dimension,
                max_token_size=settings['max_token_size'], func=replacement_embed))
            service.config['model_signature'] = digest({**service.config['index_model_settings'],
                'chat_model_name': service.config['chat_model_name']})
            mismatch = await client.post('/api/knowledge-imports/probe', json={'query': 'Common', 'side': 'red'})
            assert mismatch.status_code == (409 if reembed else 200)
            failed = (await client.get(f"/api/knowledge-imports/{failed['import_id']}")).json()
            assert failed['can_resume'], failed
            response = await client.post(f"/api/knowledge-imports/{failed['import_id']}/retry", json={'expected_version': failed['version']})
            assert response.status_code == 202, response.text
            recovered = await wait_batch(client, failed['import_id'], {'succeeded', 'failed'})
            assert recovered['status'] == 'succeeded', recovered
            checkpoint = await service.repo.get(failed['import_id'])
            assert checkpoint['documents'][0]['chunks'] == frozen
            assert checkpoint['revision'] == revision
            assert checkpoint['processing_config'] == original_config
            assert checkpoint['config_hash'] == original_hash
            assert {p.name: p.read_bytes() for p in old_path.iterdir() if p.is_file()} == old_files
            assert service.store.manifest()['index_model_settings'] == (settings if reembed else
                json.loads(old_files['manifest.json'])['index_model_settings'])
            original_chunk_vectors = json.loads(old_files['vdb_chunks.json'])['data']
            for row in original_chunk_vectors:
                assert (row['content'] in embedded) is reembed
            import base64
            import zlib
            for kind in ('chunks', 'entities', 'relationships'):
                data = json.loads((service.store.revision_path() / f'vdb_{kind}.json').read_text())
                assert data['embedding_dim'] == dimension
                for row in data['data']:
                    vector = np.frombuffer(zlib.decompress(base64.b64decode(row['vector'])), dtype=np.float16)
                    assert np.allclose(vector, np.arange(1, dimension + 1) if reembed else [1., 0.5, 0.25, 0.1], atol=0.001)
                if kind == 'chunks' and not reembed:
                    by_id = {row['__id__']: row for row in data['data']}
                    assert all(by_id[row['__id__']] == row for row in original_chunk_vectors)
            metrics = json.loads((service.store.revision_path() / 'scenario_attempt_metrics.json').read_text())
            assert metrics[-1]['native_failed_retry']
        finally:
            await service.close()
