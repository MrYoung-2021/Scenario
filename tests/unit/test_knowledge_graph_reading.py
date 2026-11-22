"""图谱冷读取、稳定文件缓存和发布切换的回归测试。"""
import asyncio
from collections import Counter
import json
from pathlib import Path
import threading

import pytest

from rag.knowledge_graph_file_provider import BudgetReader, FileGraphProvider
from rag.knowledge_graph_provider import GraphError
from schemas.knowledge_graph import GraphConfig, Source
from services.knowledge_graph_service import KnowledgeGraphService


@pytest.fixture(autouse=True)
def isolate_publication(monkeypatch):
    monkeypatch.delenv('SCENARIO_UNIFIED_RAG_ROOT', raising=False)


def write_source(directory, node='a'):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'graph_chunk_entity_relation.graphml').write_text(
        '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">'
        f'<graph edgedefault="undirected"><node id="{node}"/></graph></graphml>', encoding='utf-8')
    for component in ('chunks', 'entities', 'relationships'):
        (directory / f'vdb_{component}.json').write_text(json.dumps({'data': [
            {'__id__': component, 'category': 'task', 'side': 'red'}], 'matrix': 'unused'}), encoding='utf-8')
    return Source(source_id='unified', label='test', working_dir=str(directory), metadata_version=2)


def make_service(tmp_path, **limits):
    source = write_source(tmp_path)
    return KnowledgeGraphService(GraphConfig(unified_source=source, limits=limits))


@pytest.mark.parametrize('raw', [
    b'[]', b'{"matrix": []}', b'{"data": {}}', b'{"data": [1]}',
    b'{"data": [{"__id__":"x"},{"__id__":"x"}]}', b'{"data": []} trailing',
])
def test_streamed_vectors_reject_invalid_files(tmp_path, raw):
    provider = FileGraphProvider(write_source(tmp_path), tmp_path, 4096, True)
    (tmp_path / 'vdb_chunks.json').write_bytes(raw)
    with pytest.raises(GraphError) as exc:
        provider.read('chunks')
    assert exc.value.code == 'GRAPH_DATA_INVALID'


def test_vector_stream_is_bounded_and_validates_data_array(tmp_path):
    from io import BytesIO

    provider = FileGraphProvider(write_source(tmp_path), tmp_path, 4096, True)
    raw = json.dumps({'matrix': list(range(10000)), 'data': [
        {'__id__': 'chunk', 'category': 'task', 'side': 'red'}],
        'data.item': {'__id__': 'must-not-count'}}).encode()

    class ChunkedStream(BytesIO):
        def read(self, size=-1):
            assert size >= 0, '向量解析不能无界读取整个文件'
            return super().read(min(size, 37))

    value = provider.parse_vectors(ChunkedStream(raw))
    assert value['count'] == 1
    assert value['category_groups'] == {('task', 'red'): 1}
    assert provider.parse_vectors(b'{"data": []}')['count'] == 0
    # 模拟打开后文件增长：实际读取也必须执行预算，而非只依赖 stat。
    with pytest.raises(GraphError) as exc:
        provider.parse_vectors(BudgetReader(BytesIO(raw), 10))
    assert exc.value.code == 'GRAPH_RESOURCE_LIMIT'


@pytest.mark.asyncio
async def test_graph_requests_finish_while_vectors_are_blocked(tmp_path, monkeypatch):
    service = make_service(tmp_path, read_timeout_seconds=2)
    provider = service.providers['unified']
    read = provider.read
    started, release = threading.Event(), threading.Event()
    calls = Counter()

    def blocked(component):
        calls[component] += 1
        if component == 'chunks':
            started.set()
            assert release.wait(10)
        return read(component)

    monkeypatch.setattr(provider, 'read', blocked)
    stats = asyncio.create_task(service.stats('unified'))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        graph = await asyncio.wait_for(service.subgraph('unified'), 1)
        node = graph['nodes'][0]
        assert (await service.search('unified', 'a'))['items'] == [node]
        assert (await service.detail('unified', node['id']))['label'] == 'a'
        with pytest.raises(GraphError) as exc:
            await stats
        assert exc.value.code == 'GRAPH_READ_TIMEOUT'
        # 超时不取消工作线程，重试共享同一向量读取。
        retry = asyncio.create_task(service.stats('unified'))
        await asyncio.sleep(0)
        release.set()
        assert (await retry)['vectors']['total'] == 3
        assert calls == {'graph': 1, 'chunks': 1, 'entities': 1, 'relationships': 1}
    finally:
        release.set()
        await asyncio.gather(stats, return_exceptions=True)
        await service.close()


@pytest.mark.asyncio
async def test_static_refresh_reuses_unchanged_files_and_preserves_valid_graph(tmp_path, monkeypatch):
    service = make_service(tmp_path, max_parallel_reads=1)
    provider = service.providers['unified']
    read, calls = provider.read, Counter()

    def counted(component):
        calls[component] += 1
        return read(component)

    monkeypatch.setattr(provider, 'read', counted)
    try:
        assert (await service.stats('unified'))['vectors']['total'] == 3
        for cached in service.cache['unified'].values():
            cached['checked'] -= 3600
        assert (await service.stats('unified'))['vectors']['total'] == 3
        assert (await service.stats('unified', refresh=True))['vectors']['total'] == 3
        assert set(calls.values()) == {1}
        (tmp_path / 'vdb_chunks.json').write_text('{"data": []}', encoding='utf-8')
        assert (await service.stats('unified', refresh=True))['vectors']['total'] == 2
        assert calls['chunks'] == 2
        graph = await service.subgraph('unified')
        (tmp_path / 'graph_chunk_entity_relation.graphml').write_text('broken', encoding='utf-8')
        fallback = await service.subgraph('unified', refresh=True)
        assert fallback['nodes'] == graph['nodes']
        assert fallback['observed_at'] == graph['observed_at']
        assert fallback['stale'] and fallback['warnings'] == ['GRAPH_DATA_INVALID']
        (tmp_path / 'graph_chunk_entity_relation.graphml').unlink()
        missing = await service.subgraph('unified', refresh=True)
        assert missing['nodes'] == graph['nodes']
        assert missing['warnings'] == ['GRAPH_SOURCE_UNAVAILABLE']
    finally:
        await service.close()


def publish(root, revision, node):
    directory = root / 'versions' / revision
    write_source(directory, node)
    (directory / 'manifest.json').write_text('{"metadata_format": "category_side_v2"}', encoding='utf-8')
    (root / 'current.json').write_text(json.dumps({'revision': revision}), encoding='utf-8')
    return directory


@pytest.mark.asyncio
async def test_publication_cache_survives_ttl_and_switches_revision(tmp_path, monkeypatch):
    publish(tmp_path, 'rev_' + 'a' * 32, 'old')
    monkeypatch.setenv('SCENARIO_UNIFIED_RAG_ROOT', str(tmp_path))
    service = KnowledgeGraphService()
    read_text, manifests = Path.read_text, []

    def counted(path, *args, **kwargs):
        if path.name == 'manifest.json':
            manifests.append(path)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', counted)
    try:
        await service.stats('unified')
        for cached in service.cache['unified'].values():
            cached['checked'] -= 3600
        provider = service.providers['unified']
        monkeypatch.setattr(provider, 'read', lambda c: pytest.fail('相同发布版本不应重新读取'))
        assert (await service.subgraph('unified'))['nodes'][0]['label'] == 'old'
        assert (await service.stats('unified'))['vectors']['total'] == 3
        assert len(manifests) == 1
        publish(tmp_path, 'rev_' + 'b' * 32, 'new')
        assert (await service.subgraph('unified'))['nodes'][0]['label'] == 'new'
        assert len(manifests) == 2
        assert 'vectors' not in service.cache['unified']
        (tmp_path / 'current.json').write_text(json.dumps({'revision': 'rev_' + 'a' * 32}), encoding='utf-8')
        assert (await service.subgraph('unified'))['nodes'][0]['label'] == 'old'
        assert len(manifests) == 3
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_old_inflight_read_cannot_overwrite_new_publication(tmp_path, monkeypatch):
    publish(tmp_path, 'rev_' + 'a' * 32, 'old')
    monkeypatch.setenv('SCENARIO_UNIFIED_RAG_ROOT', str(tmp_path))
    service = KnowledgeGraphService()
    provider = service.provider('unified')
    read = provider.read
    started, release = threading.Event(), threading.Event()

    def blocked(component):
        started.set()
        assert release.wait(5)
        return read(component)

    monkeypatch.setattr(provider, 'read', blocked)
    old = asyncio.create_task(service.subgraph('unified'))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        publish(tmp_path, 'rev_' + 'b' * 32, 'new')
        assert (await service.subgraph('unified'))['nodes'][0]['label'] == 'new'
        release.set()
        assert (await old)['nodes'][0]['label'] == 'new'
        assert service.cache['unified']['graph']['provider_identity'] == id(service.providers['unified'])
    finally:
        release.set()
        await asyncio.gather(old, return_exceptions=True)
        await service.close()
