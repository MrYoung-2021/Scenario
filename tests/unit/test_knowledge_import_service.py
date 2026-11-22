from pathlib import Path
import zipfile

from docx import Document
import pytest
from services.document_parse_service import parse_document, parse_isolated
from services.knowledge_chunk_service import prepare_chunks
from services.knowledge_import_service import KnowledgeImportService, load_config
from services.unified_knowledge_store import UnifiedKnowledgeStore
from rag.unified_lightrag_adapter import CONTRACT, ImportFailure, digest


def checkpoint_batch(service, tmp_path):
    from datetime import datetime, timedelta, timezone
    batch = dict(import_id='imp_checkpoint', status='failed', contract=CONTRACT,
        start_hash='started', recoverable_until=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        documents=[dict(document_id='doc_checkpoint', configuration={'classification_mode': 'auto'})])
    folder = tmp_path / 'uploads' / batch['import_id']
    folder.mkdir(parents=True)
    (folder / 'doc_checkpoint').write_text('synthetic original', encoding='utf-8')
    service.record_configuration(batch)
    return batch


def test_operational_changes_do_not_invalidate_checkpoints(tmp_path):
    service = KnowledgeImportService(tmp_path)
    batch = checkpoint_batch(service, tmp_path)
    original_hash = batch['config_hash']
    service.config['parse_timeout'] += 1
    assert service.configuration_hash(batch) == original_hash
    assert service.recovery(batch)['can_resume']
    assert service.public(batch)['processing_compatible']
    assert 'processing_config' not in service.public(batch)


def test_processing_changes_still_block_recovery(tmp_path):
    service = KnowledgeImportService(tmp_path)
    batch = checkpoint_batch(service, tmp_path)
    service.config['chunker_version'] = 'synthetic changed value'
    result = service.recovery(batch)
    assert not result['can_resume']
    assert result['resume_reason'].startswith('处理配置或回调版本变化')
    assert not service.public(batch)['processing_compatible']


@pytest.mark.parametrize('known_adapter', [True, False])
def test_token_budget_upgrade_keeps_only_compatible_frozen_checkpoints(tmp_path, known_adapter):
    import copy
    from rag.unified_import_progress import LEGACY_TOKEN_CAP_ADAPTER_HASH
    service = KnowledgeImportService(tmp_path)
    batch = checkpoint_batch(service, tmp_path)
    snapshot = batch['processing_config']
    snapshot.update(chunk_tokens=1000, chunk_max_tokens=1000,
        extraction_code_hash=LEGACY_TOKEN_CAP_ADAPTER_HASH if known_adapter else 'unknown-adapter')
    batch['config_hash'] = digest(snapshot)
    assert not service.recovery(batch)['can_resume']  # Unfrozen blocks must be reanalyzed.
    batch['frozen_chunks_hash'] = 'frozen-checkpoint'
    original = copy.deepcopy(batch)
    assert service.recovery(batch)['can_resume'] is known_adapter
    assert batch == original


@pytest.mark.parametrize('opaque', [False, True])
def test_pre_packing_checkpoints_remain_compatible_without_rewriting(tmp_path, opaque):
    import copy
    service = KnowledgeImportService(tmp_path)
    batch = checkpoint_batch(service, tmp_path)
    if opaque:
        batch.pop('processing_config')
        batch['config_hash'] = digest({k: v for k, v in service.config.items() if k != 'chunk_packing'})
    else:
        batch['processing_config'].pop('chunk_packing')
        batch['config_hash'] = digest(batch['processing_config'])
    original = copy.deepcopy(batch)
    assert service.recovery(batch)['can_resume']
    assert batch == original
    service.config['chunk_tokens'] += 1
    assert not service.recovery(batch)['can_resume']


def test_new_packing_settings_are_part_of_the_processing_contract(tmp_path):
    service = KnowledgeImportService(tmp_path)
    batch = checkpoint_batch(service, tmp_path)
    service.config['chunk_packing']['target_tokens'] = 800
    assert not service.recovery(batch)['can_resume']
    assert '分块规则' in service.recovery(batch)['resume_reason']


@pytest.mark.parametrize('changed', ['chat', 'chat_address', 'chat_and_address', 'embedding', 'embedding_address', 'dimensions', 'max_token_size', 'extraction', 'unknown_index_setting'])
def test_model_replacement_preserves_checkpoint_but_not_extraction_changes(tmp_path, changed):
    service = KnowledgeImportService(tmp_path)
    batch = checkpoint_batch(service, tmp_path)
    import copy
    original = copy.deepcopy(batch)
    if changed in ('chat', 'chat_and_address'):
        service.config['chat_model_name'] = 'replacement-model'
    if changed in ('chat_address', 'chat_and_address'):
        service.config['chat_model_settings']['base_url'] = 'https://replacement.example/v1'
    if changed == 'embedding':
        service.config['index_model_settings']['embedding_model_name'] = 'different-embedding'
    if changed == 'embedding_address':
        service.config['index_model_settings']['base_url'] = 'https://replacement.example/v1'
        service.config['chat_model_settings']['base_url'] = 'https://replacement.example/v1'
    if changed == 'dimensions':
        service.config['index_model_settings']['dimensions'] = 512
    if changed == 'max_token_size':
        service.config['index_model_settings']['max_token_size'] = 4096
    if changed == 'unknown_index_setting':
        service.config['index_model_settings']['unknown_setting'] = 'changed'
    if changed == 'extraction':
        service.config['extraction_language_options']['entity_types_guidance'] += '\nChanged guidance'
        service.config['chat_model_settings']['base_url'] = 'https://replacement.example/v1'
    service.config['model_signature'] = digest({**service.config['index_model_settings'],
        'chat_model_name': service.config['chat_model_name']})
    assert service.recovery(batch)['can_resume'] is (changed not in ('extraction', 'unknown_index_setting'))
    assert batch == original


@pytest.mark.parametrize('protocol', ['openai', 'dashscope'])
def test_protocol_history_is_checked_without_rewriting_checkpoint(tmp_path, protocol):
    import copy
    service = KnowledgeImportService(tmp_path)
    batch = checkpoint_batch(service, tmp_path)
    batch['processing_config']['chat_model_settings']['backend'] = protocol
    batch['config_hash'] = digest(batch['processing_config'])
    original = copy.deepcopy(batch)
    service.config['chat_model_settings']['base_url'] = 'https://replacement.example/v1'
    assert service.recovery(batch)['can_resume'] is (protocol == 'openai')
    assert batch == original


@pytest.mark.parametrize('missing_chat_settings,unknown_setting', [(False, False), (True, False), (True, True)])
def test_legacy_model_signature_allows_vector_changes_without_unknown_options(tmp_path, missing_chat_settings, unknown_setting):
    import copy
    service = KnowledgeImportService(tmp_path)
    batch = checkpoint_batch(service, tmp_path)
    snapshot = batch['processing_config']
    old_index = snapshot.pop('index_model_settings')
    if missing_chat_settings:
        snapshot.pop('chat_model_settings')
    snapshot['model_signature'] = digest(dict(chat_model_name=snapshot['chat_model_name'],
        **{key: old_index[key] for key in ('embedding_model_name', 'base_url')}))
    batch['config_hash'] = digest(snapshot)
    original = copy.deepcopy(batch)
    service.config['index_model_settings'].update(embedding_model_name='replacement',
        base_url='https://embedding.example/v1', dimensions=512, max_token_size=4096)
    if unknown_setting:
        service.config['index_model_settings']['unknown_setting'] = 'changed'
    service.config['chat_model_name'] = 'replacement-chat'
    service.config['chat_model_settings']['base_url'] = 'https://chat.example/v1'
    service.config['model_signature'] = digest({**service.config['index_model_settings'],
        'chat_model_name': service.config['chat_model_name']})
    assert service.recovery(batch)['can_resume'] is (not unknown_setting)
    assert batch == original


@pytest.mark.asyncio
@pytest.mark.parametrize('setting_change', ['unchanged', 'address_and_limit', 'revert_model'])
async def test_vector_migration_failure_resumes_completed_namespaces(tmp_path, setting_change):
    import base64
    import json
    import numpy as np
    from lightrag.utils import EmbeddingFunc
    from services.unified_knowledge_store import atomic_json

    config = load_config()
    recorded = {**config['index_model_settings'], 'dimensions': 4}
    config['index_model_settings'] = {**recorded, 'dimensions': 6, 'embedding_model_name': 'replacement'}
    manifest = dict(index_model_settings=recorded)
    atomic_json(tmp_path / 'manifest.json', manifest)
    for kind in ('chunks', 'entities', 'relationships'):
        atomic_json(tmp_path / f'vdb_{kind}.json', dict(embedding_dim=4,
            data=[dict(__id__=kind, content=kind, source_id='source', vector='old')], matrix='old'))
    original_entities = (tmp_path / 'vdb_entities.json').read_bytes()
    calls = []
    async def fail_entities(texts, **kwargs):
        calls.extend(texts)
        if texts == ['entities']:
            raise OSError('synthetic quota failure')
        return np.ones((len(texts), 6))
    store = UnifiedKnowledgeStore(tmp_path, config, None)
    with pytest.raises(OSError):
        await store.migrate_vectors(tmp_path, manifest, EmbeddingFunc(embedding_dim=6, max_token_size=2048, func=fail_entities))
    chunks = (tmp_path / 'vdb_chunks.json').read_bytes()
    assert (tmp_path / 'vdb_entities.json').read_bytes() == original_entities
    assert json.loads((tmp_path / 'manifest.json').read_text())['index_model_settings'] == recorded
    assert store.current() is None
    calls.clear()
    if setting_change == 'revert_model':
        config['index_model_settings'] = recorded
    elif setting_change == 'address_and_limit':
        config['index_model_settings'] = {**config['index_model_settings'],
            'base_url': 'https://embedding.example/v1', 'max_token_size': 1024}
    dimension = config['index_model_settings']['dimensions']
    async def recovered(texts, **kwargs):
        calls.extend(texts)
        return np.ones((len(texts), dimension))
    await store.migrate_vectors(tmp_path, manifest, EmbeddingFunc(embedding_dim=dimension, max_token_size=2048, func=recovered))
    assert calls == (['chunks', 'entities', 'relationships'] if setting_change == 'revert_model' else ['entities', 'relationships'])
    if setting_change != 'revert_model':
        assert (tmp_path / 'vdb_chunks.json').read_bytes() == chunks
    assert manifest['index_model_settings'] == config['index_model_settings']
    assert not (tmp_path / 'scenario_vector_migration.json').exists()
    for kind in ('chunks', 'entities', 'relationships'):
        data = json.loads((tmp_path / f'vdb_{kind}.json').read_text())
        assert data['embedding_dim'] == dimension
        assert data['data'][0]['source_id'] == 'source'
        assert len(np.frombuffer(base64.b64decode(data['matrix']), dtype=np.float32)) == dimension


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', ['address', 'token_limit', 'both'])
async def test_address_and_token_limit_changes_keep_existing_vector_files(tmp_path, changed):
    import json
    from lightrag.utils import EmbeddingFunc
    from services.unified_knowledge_store import atomic_json

    config = load_config()
    recorded = {**config['index_model_settings'], 'dimensions': 4}
    manifest = dict(index_model_settings=recorded)
    atomic_json(tmp_path / 'manifest.json', manifest)
    for kind in ('chunks', 'entities', 'relationships'):
        atomic_json(tmp_path / f'vdb_{kind}.json', dict(embedding_dim=4,
            data=[dict(__id__=kind, content='Existing vector content.', vector='old')], matrix='old'))
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    config['index_model_settings'] = dict(recorded)
    if changed in ('address', 'both'):
        config['index_model_settings']['base_url'] = 'https://embedding.example/v1'
    if changed in ('token_limit', 'both'):
        config['index_model_settings']['max_token_size'] = 1
    async def forbidden(texts, **kwargs):
        raise AssertionError('existing vectors must not be embedded again')
    store = UnifiedKnowledgeStore(tmp_path, config, None)
    await store.migrate_vectors(tmp_path, manifest, EmbeddingFunc(embedding_dim=4, max_token_size=1, func=forbidden))
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert json.loads((tmp_path / 'manifest.json').read_text())['index_model_settings'] == recorded


def test_native_markdown_tables_formula_long_chinese_and_no_image_io(tmp_path):
    path = tmp_path / 'sample.md'
    path.write_text('# Heading\n\n<table><tr><th>Name</th><th>Value</th></tr><tr><td rowspan="2">A</td><td>1</td></tr></table>\n\n$$x^2$$\n\n![caption](http://127.0.0.1:9/private)\n\n' + '长中文句子。'*3000, encoding='utf-8')
    config = load_config()
    parsed = parse_document(path, '.md', config)
    body = '\n'.join(b['content'] for b in parsed['blocks'])
    assert 'Name | Value' in body and 'rowspan=2' in body and 'x^2' in body
    assert 'http://' not in body and 'caption（图片内容未解析）' in body
    assert parsed['issues'][0]['code'] == 'IMAGES_NOT_PARSED'
    chunks = prepare_chunks(parsed, 'doc-a', config)
    assert len(chunks) > 10
    assert all(c['location']['heading_path'] == ['Heading'] for c in chunks)
    assert prepare_chunks(parsed, 'doc-a', config) == chunks


def test_native_docx_interleaved_text_table(tmp_path):
    doc = Document()
    doc.add_heading('Title', level=1)
    doc.add_paragraph('Before table')
    table = doc.add_table(rows=1, cols=2)
    table.cell(0,0).text = 'Cell A'
    table.cell(0,1).text = 'Cell B'
    doc.add_paragraph('After table')
    path = tmp_path / 'sample.docx'
    doc.save(path)
    parsed = parse_document(path, '.docx', load_config())
    text = '\n'.join(b['content'] for b in parsed['blocks'])
    assert text.index('Before') < text.index('Cell A') < text.index('After')
    assert all('page' not in b['location'] for b in parsed['blocks'])


def test_zip_traversal_rejected(tmp_path):
    path = tmp_path / 'bad.docx'
    with zipfile.ZipFile(path,'w') as z:
        for name in ['word/document.xml','[Content_Types].xml','../outside']:
            z.writestr(name, 'x')
    with pytest.raises(ImportFailure):
        parse_document(path,'.docx',load_config())


def test_cross_process_writer_lock(tmp_path):
    a = UnifiedKnowledgeStore(tmp_path,load_config(),lambda:None)
    b = UnifiedKnowledgeStore(tmp_path,load_config(),lambda:None)
    a.acquire()
    try:
        with pytest.raises(ImportFailure) as error:
            b.acquire()
        assert error.value.code == 'UNIFIED_WRITER_BUSY'
    finally:
        a.close()


def test_pdf_partial_and_no_text_coverage(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location('capacity',Path(__file__).resolve().parents[2]/'scripts/check_import_capacity.py')
    capacity = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(capacity)
    path = tmp_path/'mixed.pdf'
    capacity.pdf_fixture(path,3,empty_pages=(0,1))
    parsed = parse_document(path,'.pdf',load_config())
    assert len(parsed['pages']) == 3
    assert parsed['issues'][0]['pages'] == [1,2]
    assert parsed['blocks'][0]['location']['page'] == 3
    capacity.pdf_fixture(path,3,empty_pages=(0,1,2))
    with pytest.raises(ImportFailure) as error:
        parse_document(path,'.pdf',load_config())
    assert error.value.code == 'NO_EXTRACTABLE_TEXT'


@pytest.mark.asyncio
async def test_offline_version_retention_protects_current_and_recovery(tmp_path):
    import importlib.util
    import json
    import os
    from services.knowledge_import_service import KnowledgeImportService
    spec = importlib.util.spec_from_file_location('maintenance',Path(__file__).resolve().parents[2]/'scripts/unified_import_maintenance.py')
    maintenance = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(maintenance)
    service = KnowledgeImportService(tmp_path)
    await service.open(start_worker=False)
    try:
        for index in range(5):
            revision = 'rev_' + str(index)*32
            directory = tmp_path/'versions'/revision
            directory.mkdir()
            path = directory/'manifest.json'
            path.write_text(json.dumps({'revision':revision,'base_revision':None,'documents':{}}))
            os.utime(path,(index+1,index+1))
        current = 'rev_' + '0'*32
        (tmp_path/'current.json').write_text(json.dumps({'revision':current,'import_id':'test'}))
        removed = await maintenance.prune_versions(service)
        assert removed == ['rev_' + '1'*32]
        assert (tmp_path/'versions'/current).exists()
        assert service.worker is None
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_parser_budget_terminates_worker(tmp_path):
    path = tmp_path/'budget.md'
    path.write_text('temporary synthetic text')
    config = load_config()
    config['parse_timeout'] = -1
    with pytest.raises(ImportFailure) as error:
        await parse_isolated(path,'.md',config)
    assert error.value.code == 'PARSE_TIMEOUT'
    assert list(tmp_path.iterdir()) == [path]


def test_disk_budget_refuses_before_write(tmp_path, monkeypatch):
    import shutil
    from types import SimpleNamespace
    monkeypatch.setattr(shutil,'disk_usage',lambda _:SimpleNamespace(free=1))
    store = UnifiedKnowledgeStore(tmp_path,load_config(),lambda:None)
    with pytest.raises(ImportFailure) as error:
        store.disk_budget(1)
    assert error.value.code == 'INSUFFICIENT_DISK_SPACE'
