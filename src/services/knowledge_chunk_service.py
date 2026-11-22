"""Prepare token-bounded paragraphs/sentences with exact source locations."""
from collections.abc import Iterator
from functools import lru_cache
from lightrag.utils import TiktokenTokenizer
from rag.unified_lightrag_adapter import ImportFailure, digest
from services.knowledge_text_service import nonsemantic_reason, paragraph_offsets, sentence_offsets, semantic_split_offsets


def valid_split_offsets(content: str, offsets: object) -> bool:
    """Only accept complete sentence/paragraph boundaries with nonempty parts."""
    if not isinstance(offsets, list) or not 1 <= len(offsets) <= 8:
        return False
    if any(type(offset) is not int or not 0 < offset < len(content) for offset in offsets):
        return False
    if offsets != sorted(set(offsets)):
        return False
    if not set(offsets).issubset(semantic_split_offsets(content)):
        return False
    bounds = [0, *offsets, len(content)]
    return all(content[start:end].strip() for start, end in zip(bounds, bounds[1:]))


def slice_location(location: dict, start: int, end: int) -> dict:
    """Slice a chunk and, for merged paragraphs/pages, its original spans."""
    result = {**location, 'start': location.get('start', 0) + start, 'end': location.get('start', 0) + end}
    if 'segments' in location:
        segments = []
        for segment in location['segments']:
            left, right = max(start, segment['chunk_start']), min(end, segment['chunk_end'])
            if left < right:
                segments.append({**segment,
                    'start': segment['start'] + left - segment['chunk_start'],
                    'end': segment['start'] + right - segment['chunk_start'],
                    'chunk_start': left - start, 'chunk_end': right - start})
        result['segments'] = segments
        paths = [segment.get('heading_path', []) for segment in segments]
        if paths:
            headings = list(paths[0])
            for path in paths[1:]:
                while headings != path[:len(headings)]:
                    headings.pop()
            result['heading_path'] = headings
    return result


def coalesce_blocks(blocks: list[dict], *, markdown: bool = False) -> Iterator[dict]:
    """Pack prose before classification; tables and top-level sections are barriers."""
    pending, key = [], None

    def assembled():
        if len(pending) == 1:
            return pending[0]
        texts, segments, offset = [], [], 0
        for block in pending:
            if texts:
                separator = '\n' if 'page' in block['location'] else '\n\n'
                texts.append(separator)
                offset += len(separator)
            body = block['content']
            segments.append({**block['location'], 'start': 0, 'end': len(body),
                'chunk_start': offset, 'chunk_end': offset + len(body)})
            texts.append(body)
            offset += len(body)
        headings = list(pending[0]['location'].get('heading_path', []))
        for block in pending[1:]:
            path = block['location'].get('heading_path', [])
            while headings != path[:len(headings)]:
                headings.pop()
        return dict(content=''.join(texts), location={**pending[0]['location'],
            'heading_path': headings, 'segments':segments})

    for block in blocks:
        location = block['location']
        merge_key = None
        if not block.get('table_rows'):
            if 'paragraph' in location:
                merge_key = ('docx', location.get('section'), tuple(location.get('heading_path', [])))
            elif 'page' in location:
                merge_key = ('pdf',)
            elif markdown and 'structure' in location:
                merge_key = ('markdown', tuple(location.get('heading_path', [])[:1]))
        if pending and (merge_key is None or merge_key != key):
            yield assembled()
            pending = []
        if merge_key is None:
            yield block
        else:
            pending.append(block)
        key = merge_key
    if pending:
        yield assembled()


def prose_spans(content: str, tokenizer, target: int, maximum: int) -> Iterator[tuple[int, int]]:
    """Pack paragraphs first, expanding only oversized paragraphs into sentences."""
    @lru_cache(maxsize=256)
    def token_count(text: str) -> int:
        return len(tokenizer.encode(text))

    def units():
        bounds = [0, *paragraph_offsets(content), len(content)]
        for start, end in zip(bounds, bounds[1:]):
            paragraph = content[start:end]
            if token_count(paragraph) <= target:
                yield start, end
            else:
                sentences = [0, *sentence_offsets(paragraph), len(paragraph)]
                for left, right in zip(sentences, sentences[1:]):
                    yield start + left, start + right

    start = end = None
    for left, right in units():
        # Trim only outside whitespace; sentence punctuation remains attached.
        body = content[left:right]
        left += len(body) - len(body.lstrip())
        right -= len(body) - len(body.rstrip())
        if left >= right:
            continue
        if token_count(content[left:right]) > maximum:
            raise ImportFailure('DOCUMENT_LIMIT_EXCEEDED', '单个完整句子超过单块 token 上限；请整理缺失的段落/句号或拆分该长句，系统不会截断句子')
        if start is not None and token_count(content[start:right]) > target:
            yield start, end
            start = None
        if start is None:
            start = left
        end = right
    if start is not None:
        yield start, end


def table_groups(content, tokenizer, target):
    """Keep rows together and repeat the header before review, with a source map."""
    lines = content.splitlines(keepends=True)
    if len(lines) < 2:
        return None
    header = lines[0].rstrip('\n') + '\n'
    if len(tokenizer.encode(header)) >= target:
        raise ImportFailure('DOCUMENT_LIMIT_EXCEEDED', '表头超过单块预算，请拆分宽表')
    groups, body, start, offset = [], '', len(lines[0]), len(lines[0])
    for line in lines[1:]:
        if len(tokenizer.encode(header + line)) > target:
            raise ImportFailure('DOCUMENT_LIMIT_EXCEEDED', '单个表格行超过单块预算，请拆分长单元格')
        if body and len(tokenizer.encode(header + body + line)) > target:
            groups.append((header + body, start, offset))
            body, start = '', offset
        body += line
        offset += len(line)
    if body:
        groups.append((header + body, start, offset))
    return [(text.rstrip('\n'), dict(start=start, end=end, header_start=0, header_end=len(lines[0]), repeated_header=True)) for text,start,end in groups]


def prepare_chunks(parsed: dict, document_id: str, config: dict) -> list[dict]:
    tokenizer = TiktokenTokenizer()
    result = []
    for block in coalesce_blocks(parsed['blocks'], markdown=config.get('chunker_version') == 'final-structure-v3'):
        if not block.get('table_rows') and nonsemantic_reason(block['content'], block['location'].get('heading_path')):
            continue
        groups = table_groups(block['content'], tokenizer, config['chunk_tokens']) if block.get('table_rows') else None
        if groups:
            for body, position in groups:
                result.append(dict(chunk_id=f'{document_id}-c{len(result):06d}',content=body,
                    content_hash=digest(body),category=None,side='unknown',excluded=False,reviewed=False,
                    reason='',location={**block['location'],**position}))
            continue
        for start, end in prose_spans(block['content'], tokenizer, config['chunk_tokens'], config['chunk_max_tokens']):
            body = block['content'][start:end]
            if nonsemantic_reason(body, block['location'].get('heading_path')):
                continue
            result.append(dict(chunk_id=f'{document_id}-c{len(result):06d}', content=body,
                content_hash=digest(body), category=None, side='unknown', excluded=False,
                reviewed=False, reason='', location=slice_location(block['location'], start, end)))
    if not result:
        raise ImportFailure('NO_EXTRACTABLE_TEXT', '没有可导入正文；标题、页码和分隔符已自动过滤')
    if len(result) > config['max_chunks']:
        raise ImportFailure('DOCUMENT_LIMIT_EXCEEDED', '文档最终块数超限')
    return result


def pack_classified_chunks(chunks: list[dict], config: dict) -> tuple[list[dict], dict]:
    """Pack approved Markdown occurrences without crossing classification barriers.

    Call once before preview; callers persist the result and completion marker
    together. Source spans refer to the original parsed blocks, not the joined
    body, and existing nested spans are flattened without losing their offsets.
    """
    if (config.get('version') != 'classified-adjacent-v1'
            or type(config.get('enabled')) is not bool
            or type(config.get('target_tokens')) is not int
            or type(config.get('max_tokens')) is not int
            or not 0 < config['target_tokens'] <= config['max_tokens'] <= 1000):
        raise ImportFailure('INVALID_CONFIGURATION', '短块合并配置须满足 0 < target_tokens <= max_tokens <= 1000')
    tokenizer = TiktokenTokenizer()
    result, pending = [], []
    prior_key = None

    def flush() -> None:
        if not pending:
            return
        if len(pending) == 1:
            result.append(pending[0])
        else:
            first = pending[0]
            body = '\n\n'.join(c['content'] for c in pending)
            segments, offset = [], 0
            headings = list(first['location'].get('heading_path', []))
            for chunk in pending:
                location = chunk['location']
                path = location.get('heading_path', [])
                while headings != path[:len(headings)]:
                    headings.pop()
                spans = location.get('segments')
                if spans:
                    segments.extend({**span, 'chunk_start': offset + span['chunk_start'],
                        'chunk_end': offset + span['chunk_end']} for span in spans)
                else:
                    segments.append({**location, 'start': location.get('start', 0),
                        'end': location.get('end', location.get('start', 0) + len(chunk['content'])),
                        'chunk_start': offset, 'chunk_end': offset + len(chunk['content'])})
                offset += len(chunk['content']) + 2
            ids = [c['chunk_id'] for c in pending]
            merged = {**first, 'chunk_id': first['chunk_id'] + '-p' + digest(ids)[:12],
                'content': body, 'content_hash': digest(body), 'packed_from': ids,
                'location': dict(start=0, end=len(body), heading_path=headings, segments=segments),
                'reason': '；'.join(dict.fromkeys(c.get('reason', '') for c in pending if c.get('reason')))}
            if any('defaulted_fields' in c for c in pending):
                merged['defaulted_fields'] = list(dict.fromkeys(
                    field for c in pending for field in c.get('defaulted_fields', [])))
            for field in ('parent_chunk_id', 'split_depth'):
                merged.pop(field, None)
            result.append(merged)
        pending.clear()

    for chunk in chunks:
        location = chunk.get('location', {})
        key = (chunk.get('category'), chunk.get('side'), tuple(location.get('heading_path', [])[:1]))
        barrier = (not config['enabled'] or not chunk.get('classified') or not chunk.get('reviewed')
            or chunk.get('excluded') or not chunk.get('category') or not chunk.get('side')
            or chunk.get('reason') == '人工复核' or 'table' in location
            or location.get('repeated_header') or chunk.get('table_rows'))
        combined = '\n\n'.join([*(c['content'] for c in pending), chunk['content']])
        if pending and (barrier or key != prior_key or len(tokenizer.encode(combined)) > config['max_tokens']):
            flush()
        if barrier:
            result.append(chunk)
            prior_key = None
            continue
        pending.append(chunk)
        prior_key = key
        if len(tokenizer.encode('\n\n'.join(c['content'] for c in pending))) >= config['target_tokens']:
            flush()
    flush()
    before_tokens = sum(len(tokenizer.encode(c['content'])) for c in chunks)
    after_tokens = sum(len(tokenizer.encode(c['content'])) for c in result)
    return result, dict(version=config['version'], completed=True, enabled=config['enabled'],
        before_chunks=len(chunks), after_chunks=len(result),
        before_average_tokens=round(before_tokens / len(chunks), 1) if chunks else 0,
        after_average_tokens=round(after_tokens / len(result), 1) if result else 0)
