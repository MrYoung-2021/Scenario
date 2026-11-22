"""Fresh-rule analysis and cache deletion use only isolated upload fixtures."""
from contextlib import asynccontextmanager
import json

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from api.knowledge_import_routes import router
from services.document_parse_service import parse_document
from services.knowledge_chunk_service import prepare_chunks
from services.knowledge_import_service import KnowledgeImportService


@asynccontextmanager
async def isolated_client(root):
    service = KnowledgeImportService(root)
    await service.open(start_worker=False)
    app = FastAPI()
    app.state.knowledge_import_service = service
    app.include_router(router)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            yield service, client
    finally:
        await service.close()


async def prepared_batch(service, client, *, key='source'):
    text = '完整段落包含连续的完整句子。' * 42 + '\n\n结尾完整。'
    response = await client.post('/api/knowledge-imports', files={'files':('sample.md', text.encode())}, headers={'Idempotency-Key':key})
    assert response.status_code == 201
    batch = await service.repo.get(response.json()['import_id'])
    doc = batch['documents'][0]
    doc['configuration'] = dict(document_id=doc['document_id'], classification_mode='auto', category=None, side=None)
    doc['parsed'] = parse_document(service.root/'uploads'/batch['import_id']/doc['document_id'], '.md', service.config)
    doc['chunks'] = prepare_chunks(doc['parsed'], doc['document_id'], service.config)
    doc.update(status='failed', error=dict(code='CLASSIFICATION_INVALID_RESPONSE', message='无效 JSON'))
    batch.update(status='failed', start_hash='fixture-start', preview_before_build=True)
    service.record_configuration(batch)
    await service.repo.save(batch, batch['version'])
    return batch


@pytest.mark.asyncio
async def test_rule_change_reanalysis_copies_originals_without_old_chunks_and_is_idempotent(tmp_path):
    async with isolated_client(tmp_path) as (service, client):
        batch = await prepared_batch(service, client)
        doc = batch['documents'][0]
        doc['chunks'][0].update(reviewed=True, category='weapon', side='blue', reason='人工复核')
        await service.repo.save(batch, batch['version'])
        before = await service.repo.get(batch['import_id'])
        service.config = {**service.config, 'chunker_version':'synthetic-next-version'}
        iid = batch['import_id']
        assert not (await client.get(f'/api/knowledge-imports/{iid}')).json()['processing_compatible']
        body = dict(expected_version=batch['version'], request_id='repeat-safe')
        response = await client.post(f'/api/knowledge-imports/{iid}/reanalyze', json=body)
        assert response.status_code == 201, response.text
        fresh = response.json()
        assert fresh['status'] == 'awaiting_configuration' and fresh['attempt'] == 0
        assert fresh['reanalysis_of'] == iid and fresh['processing_compatible']
        assert fresh['documents'][0]['chunk_count'] == 0
        new_doc = fresh['documents'][0]
        assert new_doc['document_id'] != doc['document_id']
        assert new_doc['configuration']['document_id'] == new_doc['document_id']
        assert (tmp_path/'uploads'/fresh['import_id']/new_doc['document_id']).read_bytes() == (tmp_path/'uploads'/iid/doc['document_id']).read_bytes()
        assert await service.repo.get(iid) == before
        again = await client.post(f'/api/knowledge-imports/{iid}/reanalyze', json=body)
        assert again.json()['import_id'] == fresh['import_id']
        assert len(await service.repo.history()) == 2
        stale = await client.post(f'/api/knowledge-imports/{iid}/reanalyze', json={**body,'request_id':'different','expected_version':1})
        assert stale.status_code == 409


@pytest.mark.asyncio
async def test_clear_removes_only_own_unpublished_data_and_refreshes_duplicate_hints(tmp_path):
    async with isolated_client(tmp_path) as (service, client):
        batch = await prepared_batch(service, client)
        other = await prepared_batch(service, client, key='other')
        iid = batch['import_id']
        before = (await client.get('/api/knowledge-imports/'+other['import_id'])).json()
        assert before['documents'][0]['existing_matches'][0]['import_id'] == iid
        stage = tmp_path/'staging'/('rev_'+'1'*32)
        stage.mkdir(); (stage/'scratch').write_text('scratch')
        batch['revision'] = stage.name
        await service.repo.save(batch, batch['version'])
        sentinel = tmp_path/'staging'/('rev_'+'2'*32)
        sentinel.mkdir(); (sentinel/'keep').write_text('keep')
        response = await client.post(f'/api/knowledge-imports/{iid}/clear-cache', json=dict(expected_version=batch['version']))
        assert response.status_code == 200, response.text
        cleared = response.json()
        assert cleared['status'] == 'cleared' and cleared['checkpoints_removed']
        assert not stage.exists() and not (tmp_path/'uploads'/iid).exists()
        assert (sentinel/'keep').read_text() == 'keep'
        assert (tmp_path/'uploads'/other['import_id']).is_dir()
        saved = await service.repo.get(iid)
        assert 'parsed' not in saved['documents'][0] and 'chunks' not in saved['documents'][0]
        assert (await client.get(f'/api/knowledge-imports/{iid}/chunks')).json()['total'] == 0
        assert not (await client.get('/api/knowledge-imports/'+other['import_id'])).json()['documents'][0]['existing_matches']
        assert (await client.post(f'/api/knowledge-imports/{iid}/clear-cache', json=dict(expected_version=1))).status_code == 200
        assert (await client.post(f'/api/knowledge-imports/{iid}/retry', json=dict(expected_version=cleared['version']))).status_code == 409
        assert (await client.post(f'/api/knowledge-imports/{iid}/reanalyze', json=dict(expected_version=cleared['version'],request_id='removed'))).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize('guard', ["active", "published", "referenced", "path"])
async def test_clear_refuses_unsafe_or_conflicting_targets(tmp_path, guard):
    async with isolated_client(tmp_path) as (service, client):
        batch = await prepared_batch(service, client)
        iid = batch['import_id']
        if guard == 'active':
            batch['status'] = 'classifying'
        elif guard == 'published':
            batch['status'] = 'succeeded'
        elif guard in ('referenced', 'manifest'):
            version = tmp_path/'versions'/('rev_'+'a'*32)
            version.mkdir()
            (version/'manifest.json').write_text(json.dumps({'documents':{'doc':{'import_id':iid}}}) if guard == 'referenced' else '{corrupt')
        elif guard == 'path':
            batch['revision'] = '../../outside'
        await service.repo.save(batch, batch['version'])
        files = {p:p.read_bytes() for p in (tmp_path/'uploads'/iid).iterdir()}
        response = await client.post(f'/api/knowledge-imports/{iid}/clear-cache', json=dict(expected_version=1 if guard=='version' else batch['version']))
        assert response.status_code == 409, response.text
        assert files == {p:p.read_bytes() for p in files}
        assert not (await service.repo.get(iid)).get('cleanup_pending')


@pytest.mark.asyncio
async def test_reanalysis_rejects_tampered_original_and_removes_failed_copy(tmp_path):
    async with isolated_client(tmp_path) as (service, client):
        batch = await prepared_batch(service, client)
        iid = batch['import_id']
        (tmp_path/'uploads'/iid/batch['documents'][0]['document_id']).write_text('changed')
        response = await client.post(f'/api/knowledge-imports/{iid}/reanalyze', json=dict(expected_version=batch['version'],request_id='tampered'))
        assert response.status_code == 409
        assert [p.name for p in (tmp_path/'uploads').iterdir()] == [iid]
