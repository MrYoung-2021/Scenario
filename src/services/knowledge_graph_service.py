"""有界只读快照、分类计数和确定性图查询。"""
import asyncio
import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time

from rag.knowledge_graph_file_provider import FileGraphProvider
from rag.knowledge_graph_provider import GraphError
from schemas.knowledge_graph import GraphConfig, SCOPES, Source
from utils.config_handler import ConfigHandler

COMPONENTS = ('chunks', 'entities', 'relationships', 'graph')
READ_GROUPS = {'graph': ('graph',), 'vectors': COMPONENTS[:3]}


class KnowledgeGraphService:
    def __init__(self, config: GraphConfig | None = None, providers: dict | None = None):
        self.config_error = False
        try:
            self.config = config or GraphConfig.model_validate(ConfigHandler.load_knowledge_graph_config())
        except Exception:
            self.config = GraphConfig()
            self.config_error = True
        self.sources = {s.source_id: s for s in (self.config.legacy_sources if self.config.mode == 'legacy' else [self.config.unified_source])}
        self.providers = providers if providers is not None else {
            sid: FileGraphProvider(s, Path(__file__).resolve().parents[2], self.config.limits.max_file_bytes, self.config.mode == 'unified')
            for sid, s in self.sources.items() if s.provider == 'file'
        }
        self.cache = OrderedDict()
        self.tasks = {}
        self.pool = ThreadPoolExecutor(max_workers=self.config.limits.max_parallel_reads, thread_name_prefix='graph-read')
        self.closed = False
        self.publication_root = os.getenv('SCENARIO_UNIFIED_RAG_ROOT')
        self.publication_revision = None

    def sync_publication(self):
        if not self.publication_root:
            return
        root = Path(self.publication_root)
        if not root.is_absolute():
            root = Path(__file__).resolve().parents[2] / root
        pointer = root / 'current.json'
        if not pointer.is_file():
            return
        try:
            import re
            revision = json.loads(pointer.read_text(encoding='utf-8'))['revision']
            if not re.fullmatch(r'rev_[a-f0-9]{32}', revision):
                raise ValueError('revision')
            if revision == self.publication_revision:
                return
            path = root / 'versions' / revision
            manifest = json.loads((path / 'manifest.json').read_text(encoding='utf-8'))
            if manifest.get('metadata_format') != 'category_side_v2':
                raise ValueError('metadata format')
        except (OSError, ValueError, KeyError):
            raise GraphError('GRAPH_DATA_INVALID', '统一发布指针或版本清单无效') from None
        if revision != self.publication_revision:
            source = Source(source_id='unified', label='统一知识库', working_dir=str(path), metadata_version=2)
            self.sources['unified'] = source
            self.providers['unified'] = FileGraphProvider(source, root, self.config.limits.max_file_bytes, True)
            self.cache.pop('unified', None)
            self.publication_revision = revision

    def provider(self, sid: str):
        self.sync_publication()
        if self.config_error or not self.config.enabled:
            raise GraphError('GRAPH_SOURCE_UNAVAILABLE', '图谱配置无效或功能未启用')
        if sid not in self.sources:
            raise GraphError('GRAPH_SOURCE_NOT_FOUND', '未注册的图谱数据源', 404)
        if sid not in self.providers:
            raise GraphError('GRAPH_BACKEND_UNSUPPORTED', '该后端尚无只读适配器')
        return self.providers[sid]

    def describe(self) -> dict:
        self.sync_publication()
        if self.config_error or not self.config.enabled:
            raise GraphError('GRAPH_SOURCE_UNAVAILABLE', '图谱配置无效或功能未启用')
        sources = []
        for sid, source in self.sources.items():
            description = self.providers[sid].describe() if sid in self.providers else dict(
                availability='unsupported', graph_backend='unsupported', vector_backend='unsupported',
                capabilities=dict(graph=False, vector_counts={c: False for c in COMPONENTS[:3]}, scope_counts={c: False for c in COMPONENTS[:3]}, available_scopes=[]),
                message='该后端尚无只读适配器')
            snapshot = self.cache.get(sid)
            if snapshot:
                caps = description['capabilities']
                caps['scope_counts'], caps['available_scopes'] = self.classification_capabilities(self.combine_snapshots(snapshot.values()))
            sources.append(dict(source_id=sid, label=source.label, **description))
        default = self.config.default_source_id if self.config.default_source_id in self.sources else next(iter(self.sources), None)
        return dict(mode=self.config.mode, default_source_id=default, sources=sources)

    @staticmethod
    def classification_capabilities(snapshot):
        counts, scopes = {}, set()
        for c in COMPONENTS[:3]:
            value = snapshot['data'].get(c, {}).get('value')
            counts[c] = bool(value and value['classification_status'] != 'unsupported')
            if value:
                for group in value['groups']:
                    scopes.update(group)
        return counts, sorted(scopes)

    @staticmethod
    def combine_snapshots(snapshots) -> dict:
        snapshots = list(snapshots)
        return dict(data={c: item for snap in snapshots for c, item in snap['data'].items()},
                    errors={c: code for snap in snapshots for c, code in snap['errors'].items()},
                    stale=any(snap['stale'] for snap in snapshots),
                    observed_at=min(snap['observed_at'] for snap in snapshots))

    def fresh_cache(self, sid: str, group: str, provider) -> dict | None:
        cached = self.cache.get(sid, {}).get(group)
        if not cached or cached['provider_identity'] != id(provider):
            return None
        # 发布版本不可变；失败组件仍按 TTL 重试，不永久缓存缺失或损坏。
        immutable = sid == 'unified' and self.publication_revision is not None and not cached['errors']
        if immutable or time.monotonic() - cached['checked'] < self.config.limits.cache_ttl_seconds:
            return cached
        return None

    def cache_hit(self, sid: str, graph_only: bool = False) -> bool:
        provider = self.providers.get(sid)
        groups = ('graph',) if graph_only else READ_GROUPS
        return all(self.fresh_cache(sid, group, provider) is not None for group in groups)

    async def snapshot(self, sid: str, refresh: bool = False, graph_only: bool = False) -> dict:
        provider = self.provider(sid)
        if self.closed:
            raise GraphError('GRAPH_SOURCE_UNAVAILABLE', '图谱服务已关闭')
        groups = ('graph',) if graph_only else READ_GROUPS
        if self.config.limits.max_parallel_reads == 1:
            snapshots = [await self._snapshot_group(sid, group, provider, refresh) for group in groups]
        else:
            snapshots = await asyncio.gather(*(self._snapshot_group(sid, group, provider, refresh) for group in groups))
        if provider is not self.provider(sid):
            return await self.snapshot(sid, refresh, graph_only)
        return self.combine_snapshots(snapshots)

    async def _snapshot_group(self, sid, group, provider, refresh):
        cached = self.cache.get(sid, {}).get(group)
        if not refresh and self.fresh_cache(sid, group, provider):
            self.cache.move_to_end(sid)
            return cached
        key = (sid, id(provider), group)
        if key not in self.tasks:
            # 图与向量各占一个槽位；超时后保留任务，同版本同组继续合并。
            if len(self.tasks) >= self.config.limits.max_parallel_reads:
                raise GraphError('GRAPH_RESOURCE_LIMIT', '读取繁忙，请稍后重试')
            task = asyncio.create_task(self._read(sid, group, provider, cached))
            self.tasks[key] = task
            task.add_done_callback(lambda done: self.tasks.pop(key, None))
        try:
            return await asyncio.wait_for(asyncio.shield(self.tasks[key]), self.config.limits.read_timeout_seconds)
        except asyncio.TimeoutError:
            if cached:
                return {**cached, 'stale': True, 'errors': {**cached['errors'], 'read': 'GRAPH_READ_TIMEOUT'}}
            raise GraphError('GRAPH_READ_TIMEOUT', '读取超时，请稍后重试', 504) from None

    async def _read(self, sid, group, provider, previous):
        def read_components():
            data, errors = {}, {}
            for c in READ_GROUPS[group]:
                try:
                    # 静态目录到期或手动刷新时先核对文件身份，未变化无需重解析。
                    old = previous['data'].get(c) if previous else None
                    if old and hasattr(provider, 'revision') and provider.revision(c) == old['source_revision']:
                        data[c] = old
                        continue
                    data[c] = provider.read(c)
                except GraphError as exc:
                    errors[c] = exc.code
                except OSError:
                    errors[c] = 'GRAPH_SOURCE_UNAVAILABLE'
                except Exception:
                    errors[c] = 'GRAPH_DATA_INVALID'
            return data, errors

        data, errors = await asyncio.get_running_loop().run_in_executor(self.pool, read_components)
        now = datetime.now(timezone.utc).isoformat()
        data = {c: {**item, 'observed_at': now} for c, item in data.items()}
        stale = False
        if previous:
            for c in errors:
                if c in previous['data']:
                    data[c] = previous['data'][c]
                    stale = True
        result = dict(data=data, errors=errors, stale=stale, observed_at=min((d['observed_at'] for d in data.values()), default=now), checked=time.monotonic(), provider_identity=id(provider))
        if data and not self.closed and self.providers.get(sid) is provider:
            self.cache.setdefault(sid, {})[group] = result
            self.cache.move_to_end(sid)
            while len(self.cache) > self.config.limits.max_cached_sources:
                self.cache.popitem(last=False)
        return result

    @staticmethod
    def require_graph(snapshot):
        if 'graph' not in snapshot['data']:
            code = snapshot['errors'].get('graph', 'GRAPH_SOURCE_UNAVAILABLE')
            raise GraphError(code, '图数据不可用，请检查持久化文件并重试')
        return snapshot['data']['graph']['value']

    async def stats(self, sid: str, scopes: list[str] | None = None, refresh: bool = False, category=None, side=None) -> dict:
        if scopes and any(s not in SCOPES for s in scopes):
            raise GraphError('GRAPH_FILTER_UNSUPPORTED', 'scope 必须是已定义的类别与阵营组合', 422)
        snap = await self.snapshot(sid, refresh)
        if category is not None or side is not None:
            if not getattr(self.providers[sid], 'category_side', False):
                raise GraphError('GRAPH_FILTER_UNSUPPORTED', '该源不支持 category/side 筛选', 422)
        if not snap['data']:
            code = next(iter(snap['errors'].values()), 'GRAPH_SOURCE_UNAVAILABLE')
            raise GraphError(code, '所有图谱组件均不可用')
        vectors = {c: snap['data'][c]['value']['count'] if c in snap['data'] else None for c in COMPONENTS[:3]}
        vectors['total'] = sum(vectors.values()) if all(v is not None for v in vectors.values()) else None
        vectors['count_unit'] = 'persisted_vector_record'
        filtered = None
        caps, available = self.classification_capabilities(snap)
        if scopes:
            if not any(caps.values()):
                raise GraphError('GRAPH_FILTER_UNSUPPORTED', '该源没有可分类的向量元数据', 422)
            selected = set(scopes)
            filtered = dict(scopes=sorted(selected), classification_status={}, unclassified_counts={})
            for c in COMPONENTS[:3]:
                value = snap['data'].get(c, {}).get('value')
                filtered[c] = sum(n for group, n in value['groups'].items() if selected.intersection(group)) if caps[c] else None
                filtered['classification_status'][c] = value['classification_status'] if value else 'unsupported'
                filtered['unclassified_counts'][c] = value['unclassified'] if value else None
            filtered['total'] = sum(filtered[c] for c in COMPONENTS[:3]) if all(filtered[c] is not None for c in COMPONENTS[:3]) else None
        graph = snap['data'].get('graph', {}).get('value')
        if getattr(self.providers[sid], 'category_side', False):
            groups = snap['data'].get('chunks', {}).get('value', {}).get('category_groups', {})
            filtered = dict(chunks=sum(n for (c, s), n in groups.items() if (category is None or c == category) and (side is None or side == 'all' or s == side)
                and (not scopes or ('environment' if c == 'environment' else f'{s}_{c}') in scopes)),
                category=category, side=side, entities=vectors['entities'], relationships=vectors['relationships'], note='仅文本块按分类筛选；实体、关系和整图为全库值')
        return dict(source_id=sid, status='partial' if snap['errors'] else 'ok', observed_at=snap['observed_at'],
                    consistency='per_component_snapshot', stale=snap['stale'], vectors=vectors,
                    graph=dict(nodes=len(graph['nodes']), edges=len(graph['edges'])) if graph is not None else dict(nodes=None, edges=None),
                    filtered_vectors=filtered, capabilities=dict(scope_counts=caps, available_scopes=available, category_side=getattr(self.providers[sid], 'category_side', False)),
                    classification={c: dict(status=snap['data'][c]['value']['classification_status'], unclassified_count=snap['data'][c]['value']['unclassified']) if c in snap['data'] else dict(status='unsupported', unclassified_count=None) for c in COMPONENTS[:3]},
                    components={c: dict(status='error' if c in snap['errors'] else 'ok', source_revision=snap['data'].get(c, {}).get('source_revision'),
                                        observed_at=snap['data'].get(c, {}).get('observed_at'), error_code=snap['errors'].get(c)) for c in COMPONENTS},
                    warnings=sorted(set(snap['errors'].values())))

    @staticmethod
    def brief(item: dict, edge=False):
        fields = ('id', 'source', 'target', 'label', 'directed') if edge else ('id', 'label', 'entity_type')
        return {k: item[k] for k in fields}

    async def search(self, sid: str, q: str, limit: int = 20, cursor: str | None = None):
        q = q.strip().casefold()
        if not 1 <= len(q) <= 100 or not 1 <= limit <= self.config.limits.search_max_page_size:
            raise GraphError('GRAPH_QUERY_INVALID', 'q 长度应为 1–100；limit 超出范围', 422)
        snap = await self.snapshot(sid, graph_only=True)
        graph = self.require_graph(snap)
        revision = snap['data']['graph']['source_revision']
        offset = 0
        if cursor:
            try:
                decoded = json.loads(base64.urlsafe_b64decode(cursor.encode()))
                if decoded[:3] != [sid, q, revision]:
                    raise GraphError('CURSOR_EXPIRED', '游标已过期，请重新搜索', 409)
                offset = decoded[3]
                if len(decoded) != 4 or type(offset) is not int or offset < 0:
                    raise ValueError()
            except GraphError:
                raise
            except Exception:
                raise GraphError('GRAPH_QUERY_INVALID', 'cursor 无效', 422) from None
        matches = [n for n in graph['ordered'] if any(q in graph['nodes'][n].get(field, '').casefold()
            for field in ('label', 'original_label'))]
        if offset > len(matches):
            raise GraphError('GRAPH_QUERY_INVALID', 'cursor 超出范围', 422)
        next_cursor = base64.urlsafe_b64encode(json.dumps([sid, q, revision, offset + limit]).encode()).decode() if offset + limit < len(matches) else None
        return dict(items=[self.brief(graph['nodes'][n]) for n in matches[offset:offset + limit]], next_cursor=next_cursor, source_revision=revision)

    async def subgraph(self, sid: str, center_id: str | None = None, depth: int = 1, max_nodes: int | None = None, max_edges: int | None = None, refresh: bool = False):
        limits = self.config.limits
        max_nodes = limits.default_nodes if max_nodes is None else max_nodes
        max_edges = limits.default_edges if max_edges is None else max_edges
        if not 1 <= depth <= limits.max_depth or not 1 <= max_nodes <= limits.max_nodes or not 1 <= max_edges <= limits.max_edges:
            raise GraphError('GRAPH_QUERY_INVALID', 'depth/max_nodes/max_edges 超出服务端范围', 422)
        snap = await self.snapshot(sid, refresh, graph_only=True)
        graph = self.require_graph(snap)
        if center_id is None:
            targets = graph['overview']
        else:
            if center_id not in graph['nodes']:
                raise GraphError('GRAPH_ELEMENT_NOT_FOUND', '节点不存在', 404)
            targets, visited, frontier = [center_id], {center_id}, {center_id}
            for _ in range(depth):
                frontier = set().union(*(graph['adjacency'][n] for n in frontier)) - visited if frontier else set()
                targets.extend(sorted(frontier))
                visited.update(frontier)
        selected = set(targets[:max_nodes])
        eligible = [e for e in graph['edges'].values() if e['source'] in selected and e['target'] in selected]
        edges = sorted(eligible, key=lambda e: e['id'])[:max_edges]
        reasons = []
        if len(targets) > max_nodes:
            reasons.append('node_limit')
        if len(eligible) > max_edges:
            reasons.append('edge_limit')
        return dict(source_id=sid, source_revision=snap['data']['graph']['source_revision'],
                    nodes=[self.brief(graph['nodes'][n]) for n in targets[:max_nodes]], edges=[self.brief(e, True) for e in edges],
                    displayed_nodes=len(selected), displayed_edges=len(edges), truncated=bool(reasons), truncation_reasons=reasons,
                    selection=dict(kind='neighborhood' if center_id else 'overview', depth=depth if center_id else None),
                    observed_at=snap['data']['graph']['observed_at'], stale=snap['stale'], warnings=sorted(set(snap['errors'].values())))

    async def detail(self, sid: str, element_id: str, edge: bool = False):
        graph = self.require_graph(await self.snapshot(sid, graph_only=True))
        item = graph['edges' if edge else 'nodes'].get(element_id)
        if item is None:
            raise GraphError('GRAPH_ELEMENT_NOT_FOUND', '节点或关系不存在', 404)
        if edge:
            return {**item, 'source_label': graph['nodes'][item['source']]['label'], 'target_label': graph['nodes'][item['target']]['label']}
        return item

    async def close(self):
        self.closed = True
        if self.tasks:
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.pool.shutdown(wait=False, cancel_futures=True)
        for provider in self.providers.values():
            provider.close()
        self.cache.clear()
