import copy

import pytest

from services.knowledge_chunk_service import pack_classified_chunks, slice_location
from rag.unified_lightrag_adapter import digest, ImportFailure


CONFIG = dict(enabled=True, version='classified-adjacent-v1', target_tokens=10, max_tokens=12)


class CharacterTokenizer:
    def encode(self, text):
        return list(text)


def chunk(index, content='正文甲。', **changes):
    return dict(chunk_id=f'doc-c{index:06d}', content=content, content_hash=digest(content),
        category='environment', side='shared', reviewed=True, classified=True, excluded=False,
        reason='正文类别关键词：environment', defaulted_fields=[],
        location=dict(structure=index, structure_offset=2, start=1, end=1+len(content),
            heading_path=['总章', f'小节{index}']), **changes)


@pytest.fixture(autouse=True)
def tokenizer(monkeypatch):
    monkeypatch.setattr('services.knowledge_chunk_service.TiktokenTokenizer', CharacterTokenizer)


def test_pack_preserves_order_source_spans_and_sentence_boundaries():
    original = [chunk(i) for i in range(4)]
    before = copy.deepcopy(original)
    packed, stats = pack_classified_chunks(original, CONFIG)
    assert len(packed) == 2 and stats['before_chunks'] == 4 and stats['after_chunks'] == 2
    assert stats['before_average_tokens'] == 4 and stats['after_average_tokens'] == 10
    assert stats['completed'] and original == before
    assert len({c['chunk_id'] for c in packed}) == 2
    for merged in packed:
        assert len(merged['content']) <= 12 and merged['content'].endswith('。')
        assert merged['location']['heading_path'] == ['总章']
        assert merged['content_hash'] == digest(merged['content'])
        for span in merged['location']['segments']:
            source = original[span['structure']]
            assert merged['content'][span['chunk_start']:span['chunk_end']] == source['content']
            assert (span['start'], span['end'], span['structure_offset']) == (1, 5, 2)
    assert [span['structure'] for c in packed for span in c['location']['segments']] == list(range(4))


@pytest.mark.parametrize('change', [
    {'category': 'weapon'}, {'side': 'blue'}, {'reviewed': False}, {'classified': False},
    {'excluded': True}, {'reason': '人工复核'},
    {'location': {'heading_path': ['另一章']}}, {'location': {'table': 1}},
    {'location': {'repeated_header': True}},
])
def test_barriers_do_not_merge_or_allow_nonadjacent_packing(change):
    chunks = [chunk(0), chunk(1), chunk(2)]
    chunks[1].update(change)
    packed, _ = pack_classified_chunks(chunks, CONFIG)
    assert packed == chunks


def test_nested_spans_remain_exact_after_packing_and_slicing():
    first, second = chunk(0, '甲。'), chunk(1, '乙。')
    first['location'] = dict(start=0, end=2, heading_path=['总章', '小节'], segments=[dict(
        structure=8, start=7, end=9, chunk_start=0, chunk_end=2, heading_path=['总章', '小节'])])
    packed, _ = pack_classified_chunks([first, second], CONFIG)
    assert len(packed) == 1
    loc = slice_location(packed[0]['location'], 1, 5)
    assert loc['segments'][0]['start'] == 8 and loc['segments'][0]['end'] == 9
    assert loc['segments'][0]['chunk_start'] == 0 and loc['segments'][0]['chunk_end'] == 1
    assert loc['segments'][1]['start'] == 1 and loc['segments'][1]['end'] == 2
    assert loc['segments'][1]['chunk_start'] == 3 and loc['segments'][1]['chunk_end'] == 4


def test_target_and_maximum_disabled_and_invalid_settings():
    chunks = [chunk(0, '甲。'*4), chunk(1, '乙。'*3)]
    assert pack_classified_chunks(chunks, CONFIG)[0] == chunks
    assert pack_classified_chunks(chunks, {**CONFIG, 'enabled': False})[0] == chunks
    for invalid in ({'max_tokens': 1001}, {'target_tokens': 13}, {'target_tokens': True}, {'version': 'unknown'}):
        with pytest.raises(ImportFailure, match='短块合并配置'):
            pack_classified_chunks(chunks, {**CONFIG, **invalid})


def test_live_comparison_watchdog_stops_after_timeout_without_inventing_usage(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path
    import subprocess
    spec = importlib.util.spec_from_file_location('packing_check',
        Path(__file__).resolve().parents[2] / 'scripts/check_chunk_packing.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []
    def timeout(command, **kwargs):
        calls.append(command)
        assert kwargs['timeout'] == 180
        raise subprocess.TimeoutExpired(command, kwargs['timeout'])
    monkeypatch.setattr(module.subprocess, 'run', timeout)
    output = module.live_comparison([chunk(0), chunk(1)], {'chunk_packing': CONFIG}, tmp_path)
    assert len(calls) == 1 and not (tmp_path / 'after').exists()
    assert output['before']['status'] == 'failed' and output['before']['error_type'] == 'TimeoutError'
    assert output['before']['llm_token_usage'] is None
