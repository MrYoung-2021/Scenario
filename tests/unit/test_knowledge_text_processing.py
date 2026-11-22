import pytest

from rag.unified_lightrag_adapter import ImportFailure
from services.knowledge_chunk_service import prepare_chunks
from services.knowledge_import_service import load_config


class CharacterTokenizer:
    def encode(self, text):
        return list(text)


def test_chunker_preserves_paragraphs_then_complete_sentences(monkeypatch):
    from services import knowledge_chunk_service as module
    monkeypatch.setattr(module, 'TiktokenTokenizer', CharacterTokenizer)
    text = '第一段完整。\n\n第二段甲句。第二段乙句。第二段丙句。\n\n末段完整。'
    config = {**load_config(), 'chunk_tokens': 13, 'chunk_max_tokens': 18}
    parsed = {'blocks':[dict(content=text, location={'structure':1})]}
    chunks = prepare_chunks(parsed, 'doc', config)
    assert [c['content'] for c in chunks] == ['第一段完整。', '第二段甲句。第二段乙句。', '第二段丙句。\n\n末段完整。']
    previous = 0
    for chunk in chunks:
        start, end = chunk['location']['start'], chunk['location']['end']
        assert not text[previous:start].strip()
        assert text[start:end] == chunk['content']
        assert chunk['content'].endswith('。') and not chunk['content'].startswith('。')
        previous = end
    assert not text[previous:].strip()


def test_oversized_sentence_fails_instead_of_cutting_words(monkeypatch):
    from services import knowledge_chunk_service as module
    monkeypatch.setattr(module, 'TiktokenTokenizer', CharacterTokenizer)
    with pytest.raises(ImportFailure) as error:
        prepare_chunks({'blocks':[dict(content='没有分隔的长句'*10, location={})]}, 'doc',
            {**load_config(), 'chunk_tokens':10, 'chunk_max_tokens':20})
    assert error.value.code == 'DOCUMENT_LIMIT_EXCEEDED'
    assert '不会截断句子' in error.value.message


def test_final_chunks_pack_markdown_before_classification_and_keep_source_spans():
    from lightrag.utils import TiktokenTokenizer
    config = load_config()
    assert config['chunk_tokens'] == config['chunk_max_tokens'] == 1200
    assert not config['chunk_packing']['enabled']
    blocks = [dict(content=f'第{i}段地形说明。' * 30,
        location={'structure': i + 1, 'heading_path': ['总章', f'小节{i}']}) for i in range(4)]
    chunks = prepare_chunks({'blocks': blocks}, 'doc', config)
    assert len(chunks) < len(blocks)
    assert all(len(TiktokenTokenizer().encode(c['content'])) <= 1200 for c in chunks)
    observed = []
    for chunk in chunks:
        assert chunk['category'] is None and not chunk['reviewed']
        assert '-p' not in chunk['chunk_id']
        for span in chunk['location']['segments']:
            original = blocks[span['structure'] - 1]['content'][span['start']:span['end']]
            assert chunk['content'][span['chunk_start']:span['chunk_end']] == original
            observed.append(original)
    assert ''.join(observed).replace('\n', '') == ''.join(b['content'] for b in blocks).replace('\n', '')


@pytest.mark.parametrize('tokens', [1000, 1200, 1201])
def test_final_chunk_token_boundary_preserves_complete_text(tokens):
    from lightrag.utils import TiktokenTokenizer
    content = 'word' + ' word' * (tokens - 1)
    assert len(TiktokenTokenizer().encode(content)) == tokens
    parsed = {'blocks': [dict(content=content, location={'structure': 1})]}
    if tokens > 1200:
        with pytest.raises(ImportFailure) as failure:
            prepare_chunks(parsed, 'doc-boundary', load_config())
        assert failure.value.code == 'DOCUMENT_LIMIT_EXCEEDED'
    else:
        chunks = prepare_chunks(parsed, 'doc-boundary', load_config())
        assert len(chunks) == 1 and chunks[0]['content'] == content
