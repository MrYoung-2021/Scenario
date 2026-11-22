"""GraphML / Nano 文件只读适配；不导入 LightRAG，不保留向量或正文。"""
import hashlib
from io import BytesIO
import json
from pathlib import Path
from typing import BinaryIO
import xml.etree.ElementTree as ET

import ijson

from rag.knowledge_graph_provider import GraphError
from rag.knowledge_graph_language import entity_type_label
from schemas.knowledge_graph import SCOPES, Source


def opaque(prefix: str, *parts) -> str:
    return prefix + hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:32]


class BudgetReader:
    """解析期间文件增长也不能绕过读取预算。"""

    def __init__(self, stream: BinaryIO, budget: int):
        self.stream, self.remaining = stream, budget

    def read(self, size: int = -1) -> bytes:
        size = self.remaining + 1 if size < 0 else min(size, self.remaining + 1)
        raw = self.stream.read(size)
        self.remaining -= len(raw)
        if self.remaining < 0:
            raise GraphError('GRAPH_RESOURCE_LIMIT', '文件超过只读解析预算')
        return raw


class FileGraphProvider:
    def __init__(self, source: Source, root: Path, max_file_bytes: int, unified: bool = False):
        self.source = source
        self.directory = (root / source.working_dir).resolve() if source.working_dir else None
        self.budget = max_file_bytes
        self.scope = None if unified else source.scope
        self.category_side = source.metadata_version == 2

    def path(self, component: str) -> Path:
        if self.directory is None:
            raise GraphError('GRAPH_SOURCE_UNCONFIGURED', '统一图谱目录尚未配置')
        return self.directory / ('graph_chunk_entity_relation.graphml' if component == 'graph' else f'vdb_{component}.json')

    def describe(self) -> dict:
        available = {c: self.directory is not None and self.path(c).is_file() for c in ('graph', 'chunks', 'entities', 'relationships')}
        return dict(availability='unconfigured' if self.directory is None else ('ready' if all(available.values()) else 'unavailable'),
                    graph_backend='NetworkXStorage', vector_backend='NanoVectorDBStorage',
                    capabilities=dict(graph=available['graph'], vector_counts={c: available[c] for c in available if c != 'graph'},
                                      scope_counts={c: bool(self.scope) and available[c] for c in available if c != 'graph'},
                                      available_scopes=[self.scope] if self.scope else []),
                    message='文件浅检查；分类能力在读取统计后更新' if self.directory else '请配置统一库目录')

    @staticmethod
    def identity(path: Path) -> tuple:
        s = path.stat()
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns

    def revision(self, component: str) -> str:
        return opaque('r_', component, self.identity(self.path(component)))

    def read(self, component: str) -> dict:
        path = self.path(component)
        for attempt in range(2):
            try:
                before = self.identity(path)
                if before[2] > self.budget:
                    raise GraphError('GRAPH_RESOURCE_LIMIT', '文件超过只读解析预算')
                try:
                    with path.open('rb') as stream:
                        reader = BudgetReader(stream, self.budget)
                        value = self.parse_graph(reader.read()) if component == 'graph' else self.parse_vectors(reader, component)
                except (ValueError, TypeError, KeyError, ET.ParseError, UnicodeError, ijson.JSONError):
                    if before != self.identity(path):
                        continue
                    raise GraphError('GRAPH_DATA_INVALID', '持久化数据格式损坏或不支持') from None
                if before == self.identity(path):
                    return dict(value=value, source_revision=opaque('r_', component, before))
            except OSError:
                raise GraphError('GRAPH_SOURCE_UNAVAILABLE', '数据文件缺失或不可读') from None
        raise GraphError('GRAPH_SOURCE_UPDATING', '数据文件正在更新，请稍后刷新')

    @staticmethod
    def vector_records(stream: BinaryIO):
        """只构建当前 data 记录，仍校验完整 JSON 和根对象/数组契约。"""
        # Nano 的 matrix 是一个很长的 Base64 字符串；过小缓冲会反复复制
        # 未完成的 token，使大型文件解析退化。仍不解码或保存矩阵。
        events = ijson.parse(stream, buf_size=4 * 1024**2)
        if next(events, None) != ('', 'start_map', None):
            raise ValueError('Nano object required')

        def data_events():
            depth, key, in_data, seen_data = 1, None, False, False
            for prefix, event, value in events:
                if depth == 1 and event == 'map_key':
                    key = value
                elif depth == 1 and event != 'end_map' and key == 'data':
                    if seen_data or event != 'start_array':
                        raise ValueError('Nano data array required')
                    seen_data = in_data = True
                if in_data:
                    yield prefix, event, value
                if event in ('start_map', 'start_array'):
                    depth += 1
                elif event in ('end_map', 'end_array'):
                    depth -= 1
                if in_data and depth == 1:
                    in_data = False
            if not seen_data:
                raise ValueError('Nano data required')

        yield from ijson.items(data_events(), 'data.item')

    def parse_vectors(self, raw: bytes | BinaryIO, component: str = 'chunks') -> dict:
        records = self.vector_records(BytesIO(raw) if isinstance(raw, bytes) else raw)
        seen, groups = set(), {}
        unclassified = 0
        category_groups = {}
        for row in records:
            if not isinstance(row, dict) or not isinstance(row.get('__id__'), str) or not row['__id__'] or row['__id__'] in seen:
                raise ValueError('invalid vector record')
            seen.add(row['__id__'])
            if self.category_side:
                category, side = row.get('category'), row.get('side')
                if component == 'chunks' and isinstance(category, str) and isinstance(side, str) and category in ('environment', 'formation', 'weapon', 'task') and side in ('red', 'blue', 'shared', 'unknown'):
                    key = (category, side)
                    category_groups[key] = category_groups.get(key, 0) + 1
                    # Compatibility views are computed at read time only.
                    scope = 'environment' if category == 'environment' else f'{side}_{category}'
                    if scope in SCOPES:
                        groups[(scope,)] = groups.get((scope,), 0) + 1
                else:
                    unclassified += 1
                continue
            scopes = [self.scope] if self.scope else row.get('scopes')
            valid = isinstance(scopes, list) and bool(scopes) and all(isinstance(s, str) and s in SCOPES for s in scopes)
            if not self.scope and row.get('metadata_version') != self.source.metadata_version:
                valid = False
            if valid:
                key = tuple(sorted(set(scopes)))
                groups[key] = groups.get(key, 0) + 1
            else:
                unclassified += 1
        status = 'complete' if unclassified == 0 and (groups or self.scope) else ('partial' if groups else 'unsupported')
        if self.category_side:
            status = ('complete' if unclassified == 0 else 'partial' if category_groups else 'unsupported') if component == 'chunks' else 'unsupported'
            if component != 'chunks':
                unclassified = 0
        return dict(count=len(seen), groups=groups, category_groups=category_groups, unclassified=unclassified, classification_status=status)

    def parse_graph(self, raw: bytes) -> dict:
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise ValueError('DTD forbidden')
        root = ET.fromstring(raw)
        ns = '{http://graphml.graphdrawing.org/xmlns}'
        if root.tag != ns + 'graphml':
            raise ValueError('GraphML required')
        keys = {k.attrib['id']: (k.attrib.get('attr.name', ''), k.findtext(ns + 'default')) for k in root.findall(ns + 'key')}
        graphs = root.findall(ns + 'graph')
        if len(graphs) != 1:
            raise ValueError('single graph required')
        graph = graphs[0]
        if graph.findall('.//' + ns + 'graph') or graph.findall(ns + 'hyperedge'):
            raise ValueError('nested graphs/hyperedges unsupported')
        if graph.attrib.get('edgedefault') not in ('directed', 'undirected'):
            raise ValueError('direction required')

        def attrs(element):
            result = {name: default for name, default in keys.values() if default is not None}
            result.update({keys[d.attrib['key']][0]: d.text or '' for d in element.findall(ns + 'data')})
            return result

        nodes, native, edges, adjacency = {}, {}, {}, {}
        for element in graph.findall(ns + 'node'):
            key = element.attrib['id']
            if key in native:
                raise ValueError('duplicate node')
            nid = opaque('n_', self.source.source_id, key)
            native[key] = nid
            a = attrs(element)
            original_label = str(a.get('label') or key)[:1000]
            nodes[nid] = dict(id=nid, label=str(a.get('display_label') or '').strip()[:1000] or original_label,
                original_label=original_label,
                entity_type=str(a.get('entity_type_label') or '').strip()[:200] or entity_type_label(str(a.get('entity_type') or '未知'))[:200],
                **self.details(a))
            adjacency[nid] = set()
        for element in graph.findall(ns + 'edge'):
            u, v = native[element.attrib['source']], native[element.attrib['target']]
            if element.attrib.get('directed', 'true') not in ('true', 'false'):
                raise ValueError('invalid direction')
            directed = element.attrib.get('directed', str(graph.attrib['edgedefault'] == 'directed').lower()) == 'true'
            ends = (u, v) if directed else tuple(sorted((u, v)))
            eid = opaque('e_', self.source.source_id, *ends, directed, element.attrib.get('id'))
            if eid in edges:
                raise ValueError('parallel edges require native IDs')
            a = attrs(element)
            # 原生 LightRAG 用 keywords 表达关系语义；relation_type 仅兼容外部图谱。
            label = str(a.get('keywords') or '').strip() or str(a.get('relation_type') or '').strip() or '关联'
            edges[eid] = dict(id=eid, source=u, target=v, directed=directed, label=label[:200], **self.details(a))
            adjacency[u].add(v)
            adjacency[v].add(u)
        ordered = sorted(nodes, key=lambda n: (nodes[n]['label'].casefold(), n))
        degree = dict.fromkeys(nodes, 0)
        for e in edges.values():
            degree[e['source']] += 1
            degree[e['target']] += 1
        return dict(nodes=nodes, edges=edges, adjacency=adjacency, ordered=ordered, overview=sorted(nodes, key=lambda n: (-degree[n], n)))

    @staticmethod
    def details(a: dict) -> dict:
        description = str(a.get('description') or '')
        # 不提供 file_path、原文、任意 URL 或原始属性；内部 chunk 引用保持独立。
        refs = str(a.get('source_id') or '').split('<SEP>')
        refs = [r for r in refs if r.startswith(('chunk-', 'doc_')) and len(r) <= 100][:20]
        weight = None
        try:
            import math
            candidate = float(a.get('weight'))
            weight = candidate if math.isfinite(candidate) else None
        except (ValueError, TypeError):
            pass
        return dict(description=description[:4000] or None, description_truncated=len(description) > 4000,
                    weight=weight, keywords=str(a.get('keywords') or '')[:1000] or None,
                    sources=refs, verified={'true': True, 'false': False}.get(str(a.get('verified')).lower()))

    def close(self) -> None:
        pass
