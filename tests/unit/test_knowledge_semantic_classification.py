from copy import deepcopy
import asyncio
import importlib.util
from pathlib import Path

import numpy as np
import pytest
from lightrag.utils import EmbeddingFunc

from rag.unified_lightrag_adapter import ImportFailure
from services.knowledge_classification_service import HybridKnowledgeClassifier
from services.knowledge_embedding_cache import ImportEmbeddingCache
from services.knowledge_import_service import KnowledgeImportService, load_config


def semantic_fixture(tmp_path, *, body_vector=None, failure=False):
    config = load_config()
    config['index_model_settings']['dimensions'] = 8
    labels = list(config['classification_semantic']['prototypes'])
    prototypes = {text: np.eye(8)[labels.index(label)]
        for label, texts in config['classification_semantic']['prototypes'].items() for text in texts}
    calls = []

    async def embed(texts, **kwargs):
        calls.extend(texts)
        if failure:
            raise OSError('synthetic offline provider')
        return np.array([prototypes.get(text, body_vector if body_vector is not None else np.eye(8)[0]) for text in texts])

    provider = EmbeddingFunc(embedding_dim=8, max_token_size=2048, func=embed)
    cache = ImportEmbeddingCache(tmp_path / 'bodies', config['index_model_settings'], provider)
    proto = ImportEmbeddingCache(tmp_path / 'prototypes', config['index_model_settings'], provider)
    return config, provider, cache, proto, calls


@pytest.mark.asyncio
async def test_semantic_override_and_explicit_ownership_constraint(tmp_path):
    config, _, cache, proto, calls = semantic_fixture(tmp_path)
    chunk = {'content': '中国军队的导弹射程为100千米，用于对抗美军。'}
    classifier = HybridKnowledgeClassifier(config, cache, proto)
    await classifier.prepare([chunk])
    result = await classifier(chunk, config)
    assert (result['category'], result['side']) == ('environment', 'red')
    evidence = result['classification_evidence']
    assert evidence['category']['rule'] == 'weapon'
    assert evidence['category']['overrode_rule']
    assert evidence['side']['constraint'] == 'country'
    assert evidence['side']['selected'] == 'red'
    assert result['side_score'] == evidence['side']['scores']['red']
    assert calls.count(chunk['content']) == 1


@pytest.mark.asyncio
async def test_low_margin_rejects_category_without_losing_side(tmp_path):
    config, _, cache, proto, _ = semantic_fixture(tmp_path, body_vector=np.ones(8))
    classifier = HybridKnowledgeClassifier(config, cache, proto)
    chunk = {'content': '中国军队的导弹射程为100千米。'}
    await classifier.prepare([chunk])
    result = await classifier(chunk, config)
    assert (result['category'], result['side']) == (None, 'red')
    assert not result['classification_evidence']['category']['accepted']


@pytest.mark.asyncio
async def test_fusion_uses_the_same_heading_evidence_as_local_rules(tmp_path):
    config, _, cache, proto, _ = semantic_fixture(tmp_path, body_vector=np.eye(8)[2])
    classifier = HybridKnowledgeClassifier(config, cache, proto)
    chunk = dict(content='环境评估内容。', location={'heading_path': ['Weapons']})
    await classifier.prepare([chunk])
    result = await classifier(chunk, config)
    assert result['category'] == 'weapon' and result['category_score'] > 0.99
    assert result['classification_evidence']['category']['rule_scores']['weapon'] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [
    'Missiles are used against Chinese forces.',
    'According to Chinese reports, missiles are deployed.',
    'Chinese and American missiles are compared.',
    'The terrain has several slopes.',
])
async def test_vectors_do_not_create_ownership_from_opponents_citations_or_absence(tmp_path, text):
    config, _, cache, proto, _ = semantic_fixture(tmp_path, body_vector=np.eye(8)[4])
    classifier = HybridKnowledgeClassifier(config, cache, proto)
    chunk = {'content': text}
    await classifier.prepare([chunk])
    result = await classifier(chunk, config)
    assert result['side'] == 'unknown'


@pytest.mark.asyncio
async def test_embedding_failure_degrades_once_to_rules(tmp_path):
    config, _, cache, proto, calls = semantic_fixture(tmp_path, failure=True)
    classifier = HybridKnowledgeClassifier(config, cache, proto)
    chunk = {'content': '中国军队的导弹射程为100千米。'}
    await classifier.prepare([chunk])
    before = len(calls)
    result = await classifier(chunk, config)
    await classifier(chunk, config)
    assert (result['category'], result['side']) == ('weapon', 'red')
    assert result['classification_evidence']['mode'] == 'rules_fallback'
    assert len(calls) == before


@pytest.mark.asyncio
async def test_cache_survives_restart_deduplicates_and_partitions_vector_spaces(tmp_path):
    config, provider, cache, _, calls = semantic_fixture(tmp_path)
    first = await cache.embed(['原文甲', '原文乙', '原文甲'], context='document')
    assert calls == ['原文甲', '原文乙']
    moved = {**config['index_model_settings'], 'base_url': 'https://moved.invalid/v1', 'max_token_size': 4096}
    reopened = ImportEmbeddingCache(cache.directory, moved, provider)
    assert np.array_equal(first, await reopened.embedding(['原文甲', '原文乙', '原文甲'], context='document'))
    assert calls == ['原文甲', '原文乙']
    changed = ImportEmbeddingCache(cache.directory, {**moved, 'embedding_model_name': 'different'}, provider)
    await changed.embed(['原文甲'])
    assert calls.count('原文甲') == 2
    cache.path('原文乙', 'document').write_text('{broken', encoding='utf-8')
    await reopened.embed(['原文乙'])
    assert calls.count('原文乙') == 2


def test_final_chunk_budget_respects_smaller_embedding_limit(monkeypatch):
    from services import knowledge_import_service as module
    settings = {**load_config()['index_model_settings'], 'max_token_size': 512}
    monkeypatch.setattr(module, 'index_model_settings', lambda: settings)
    config = module.load_config()
    assert config['chunk_tokens'] == config['chunk_max_tokens'] == 512


def test_semantic_timeout_is_operational_but_prototypes_are_part_of_contract(tmp_path):
    from rag.unified_lightrag_adapter import CONTRACT
    service = KnowledgeImportService(tmp_path)
    batch = dict(contract=CONTRACT, start_hash='started', documents=[dict(configuration={'classification_mode': 'auto'})])
    service.record_configuration(batch)
    service.config['classification_semantic']['timeout'] += 10
    assert service.processing_compatible(batch)
    service.config['classification_semantic']['prototypes']['weapon'][0] += '新说明'
    assert not service.processing_compatible(batch)


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [[[0., 0.]], [[float('nan'), 1.]], [[1., 2., 3.]]])
async def test_bad_vectors_are_never_cached(tmp_path, bad):
    async def embed(texts, **kwargs):
        return np.array(bad)
    cache = ImportEmbeddingCache(tmp_path, {'embedding_model_name': 'fake'},
        EmbeddingFunc(embedding_dim=2, max_token_size=2048, func=embed))
    with pytest.raises((ImportFailure, ValueError)):
        await cache.embed(['正文'])
    assert not list(tmp_path.glob('*.json'))


@pytest.mark.asyncio
async def test_cancelled_embedding_does_not_leave_a_partial_cache_or_locked_queue(tmp_path):
    started, release = asyncio.Event(), asyncio.Event()
    async def embed(texts, **kwargs):
        started.set()
        await release.wait()
        return np.ones((len(texts), 2))
    cache = ImportEmbeddingCache(tmp_path, {'embedding_model_name': 'fake'},
        EmbeddingFunc(embedding_dim=2, max_token_size=2048, func=embed))
    task = asyncio.create_task(cache.embed(['正文']))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not list(tmp_path.glob('*.json'))
    release.set()
    assert (await cache.embed(['正文'])).tolist() == [[1., 1.]]


def test_evaluation_reports_automatic_quality_separately_from_defaults():
    spec = importlib.util.spec_from_file_location('classification_eval',
        Path(__file__).resolve().parents[2] / 'scripts/evaluate_knowledge_classification.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rows = [dict(category='weapon', side='red', default_category='task', default_side='blue'),
        dict(category='task', side='blue', default_category='task', default_side='blue')]
    report = module.summarize(rows, [dict(category='weapon', side='unknown'), dict(category=None, side='blue')])
    assert report['category'] == dict(automatic_coverage=0.5, automatic_accuracy=1., fallback_rate=0.5, final_accuracy=1.)
    assert report['side'] == dict(automatic_coverage=0.5, automatic_accuracy=1., fallback_rate=0.5, final_accuracy=0.5)


def test_pending_classification_blocks_model_changes_but_frozen_classification_does_not(tmp_path):
    from rag.unified_lightrag_adapter import CONTRACT, digest
    service = KnowledgeImportService(tmp_path)
    batch = dict(contract=CONTRACT, start_hash='started',
        documents=[dict(configuration={'classification_mode': 'auto'})])
    service.record_configuration(batch)
    batch['classification_embedding_settings'] = deepcopy(service.config['index_model_settings'])
    batch['documents'][0]['chunks'] = [{'classified': True}]
    service.config['index_model_settings']['embedding_model_name'] = 'different'
    service.config['model_signature'] = digest({**service.config['index_model_settings'],
        'chat_model_name': service.config['chat_model_name']})
    assert not service.processing_compatible(batch)
    assert '分类向量模型变化' in service.configuration_change_reason(batch)
    batch['frozen_chunks_hash'] = 'frozen'
    original = deepcopy(batch)
    assert service.processing_compatible(batch)
    assert batch == original
