"""Offline field localization with immutable publication and resumable model work."""
import asyncio
import base64
import copy
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import uuid
import zlib

import networkx as nx
import numpy as np
from lightrag.utils import TiktokenTokenizer

from rag.unified_lightrag_adapter import UnifiedLightRAGAdapter, digest
from services.unified_knowledge_store import atomic_json
from models.settings import normalize_index_settings

LOCALIZATION_VERSION = 'scenario-graph-zh-v1'
DISPLAY_LOCALIZATION_VERSION = 'scenario-graph-display-zh-v1'
GRAPH = 'graph_chunk_entity_relation.graphml'


class TranslationResponseError(ValueError):
    pass


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def checksum(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def file_hashes(directory: Path) -> dict:
    return {p.relative_to(directory).as_posix(): checksum(p)
        for p in sorted(directory.rglob('*')) if p.is_file() and p.name != 'manifest.json'}


def verify_files(directory: Path, manifest: dict) -> None:
    for name, value in manifest['files'].items():
        target = (directory / name).resolve()
        if not target.is_relative_to(directory.resolve()) or checksum(target) != value:
            raise ValueError('版本文件摘要不符：' + name)


def validate_text(original: str, translated: str) -> None:
    if not isinstance(translated, str) or not translated.strip() or len(translated) > max(1000, len(original) * 4):
        raise ValueError('翻译字段为空或长度异常')
    # Chinese dates reorder year/month; English months and number words may
    # legitimately become digits. Existing numeric literals remain mandatory.
    pattern = r'\d+(?:[.,]\d+)*'
    expected = Counter(re.findall(pattern, original))
    actual = Counter(re.findall(pattern, translated))
    words = dict(zip(('january', 'february', 'march', 'april', 'may', 'june', 'july', 'august',
        'september', 'october', 'november', 'december'), map(str, range(1, 13))))
    words.update(dict(zip(('zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight',
        'nine', 'ten', 'eleven', 'twelve'), map(str, range(13)))))
    optional = Counter(words[word.lower()] for word in re.findall(r'\b[A-Za-z]+\b', original)
        if word.lower() in words)
    if expected - actual or (actual - expected) - optional:
        raise ValueError('翻译改变了数字或参数')
    if re.search(r'[A-Za-z]{2}', original) and not re.search(r'[\u3400-\u9fff]', translated):
        raise ValueError('翻译字段仍无中文')


def validate_display_text(original: str, translated: str) -> None:
    # Pure model codes and abbreviations can retain their exact spelling.
    code = re.fullmatch(r'[A-Za-z0-9_.+/-]+(?:\s+\d+(?:\.\d+)*)?', original)
    if (translated == original and original != 'UNKNOWN' and code
            and (sum(c.isupper() for c in original) >= 2 or any(c.isdigit() for c in original))):
        return
    validate_text(original, translated)


def vector_content(kind: str, row: dict, graph) -> str:
    if kind == 'entities':
        name = row['entity_name']
        return f"{name}\n{graph.nodes[name]['description']}"
    attrs = graph.edges[row['src_id'], row['tgt_id']]
    return f"{attrs['keywords']}\t{row['src_id']}\n{row['tgt_id']}\n{attrs['description']}"


def validate_vectors(directory: Path, graph, dimension: int) -> None:
    for kind in ('entities', 'relationships'):
        data = read_json(directory / f'vdb_{kind}.json')
        rows = data['data']
        if data['embedding_dim'] != dimension or len({r['__id__'] for r in rows}) != len(rows):
            raise ValueError('向量模型维度或记录ID异常')
        matrix = np.frombuffer(base64.b64decode(data['matrix']), dtype=np.float32).reshape(len(rows), dimension)
        identities = set()
        for index, row in enumerate(rows):
            identity = row['entity_name'] if kind == 'entities' else (row['src_id'], row['tgt_id'])
            if identity in identities or row['content'] != vector_content(kind, row, graph):
                raise ValueError('图与向量内容不一致或重复')
            identities.add(identity)
            attrs = graph.nodes[identity] if kind == 'entities' else graph.edges[identity]
            if row['source_id'] != attrs['source_id']:
                raise ValueError('图与向量来源不一致')
            vector = np.frombuffer(zlib.decompress(base64.b64decode(row['vector'])), dtype=np.float16).astype(np.float32)
            if vector.shape != (dimension,) or not np.isfinite(vector).all() or np.linalg.norm(vector) == 0:
                raise ValueError('向量编码无效')
            normalized = vector / np.linalg.norm(vector)
            if not np.allclose(matrix[index], normalized, atol=0.001, rtol=0.001):
                raise ValueError('检索矩阵与压缩向量不一致')
        expected = set(graph.nodes) if kind == 'entities' else set(graph.edges)
        if kind == 'relationships' and not graph.is_directed():
            expected = {frozenset(edge) for edge in expected}
            identities = {frozenset(edge) for edge in identities}
        if identities != expected:
            raise ValueError('向量记录未一一覆盖图')


class KnowledgeLocalizationService:
    """Caller owns the existing UnifiedKnowledgeStore writer lock throughout."""
    def __init__(self, store, llm, embedding, model_settings: dict, *, concurrency: int = 4,
            batch_size: int = 32, report=print, display_only: bool = False):
        if not store.writer:
            raise ValueError('中文化必须持有统一库写者锁')
        if not 1 <= concurrency <= 8 or not 1 <= batch_size <= 64:
            raise ValueError('并发或批量超出范围')
        self.store, self.llm, self.embedding = store, llm, embedding
        self.settings = model_settings
        self.concurrency, self.batch_size, self.report = concurrency, batch_size, report
        self.display_only = display_only
        self.version = DISPLAY_LOCALIZATION_VERSION if display_only else LOCALIZATION_VERSION
        prompt_name = 'knowledge_display_localization_prompt.txt' if display_only else 'knowledge_localization_prompt.txt'
        self.prompt = (Path(__file__).resolve().parents[1] / 'prompts' / prompt_name).read_text(encoding='utf-8')
        self.validate_translation = validate_display_text if display_only else validate_text
        self.calls = dict(translation=0, embedding=0, failures=0)
        self.state_path = None
        self.translation_models = set()

    def record_call(self, kind: str) -> None:
        self.calls[kind] += 1
        if self.state_path:
            self.state['calls'] = {k: self.prior_calls.get(k, 0) + v for k, v in self.calls.items()}
            atomic_json(self.state_path, self.state)

    def verify_model(self, manifest: dict) -> None:
        if manifest['embedding_dim'] != self.embedding.embedding_dim:
            raise ValueError('embedding 维度与原库不兼容')
        recorded = manifest.get('localization', {}).get('embedding_settings') or manifest.get('index_model_settings')
        if not recorded:
            # Legacy manifests keep their authoritative settings in the ledger snapshot.
            with closing(sqlite3.connect(f'file:{(self.store.root / "imports.db").as_posix()}?mode=ro', uri=True)) as conn:
                row = conn.execute('SELECT payload FROM knowledge_imports WHERE id=?', (manifest['import_id'],)).fetchone()
            snapshot = json.loads(row[0])['processing_config']
            recorded = snapshot.get('index_model_settings')
            if not recorded:
                signature = digest(dict(chat_model_name=snapshot['chat_model_name'], **self.settings))
                if signature != snapshot['model_signature']:
                    legacy = {key: self.settings.get(key) for key in ('embedding_model_name', 'base_url')}
                    legacy_signature = digest(dict(chat_model_name=snapshot['chat_model_name'], **legacy))
                    if (normalize_index_settings(legacy) != normalize_index_settings(self.settings)
                            or legacy_signature != snapshot['model_signature']):
                        raise ValueError('无法证明原 embedding 模型及地址与当前配置兼容')
                recorded = self.settings
        if normalize_index_settings(recorded) != normalize_index_settings(self.settings):
            raise ValueError('原 embedding 模型或地址与当前配置不同')

    def prepare(self, backup_directory: Path, revision: str | None = None) -> tuple[Path, dict]:
        if revision:
            if not re.fullmatch(r'rev_[a-f0-9]{32}', revision):
                raise ValueError('中文化版本ID无效')
            work = self.store.root / 'localizations' / revision
            state = read_json(work / 'localization_state.json')
            if state['version'] != self.version or state['prompt_hash'] != digest(self.prompt):
                raise ValueError('翻译工具或提示词变化，不能续接')
            if self.store.current()['revision'] not in (state['base_revision'], revision):
                raise ValueError('基线已改变，不能发布旧中文化副本')
            base = self.store.revision_path(state['base_revision'])
            if checksum(base / 'manifest.json') != state['base_manifest_hash'] or file_hashes(base) != state['base_files']:
                raise ValueError('原发布版本变化，不能续接')
            self.verify_model(read_json(base / 'manifest.json'))
            if normalize_index_settings(state['embedding_settings']) != normalize_index_settings(self.settings):
                raise ValueError('续接 embedding 配置变化')
            return work, state
        base = self.store.revision_path()
        manifest = read_json(base / 'manifest.json')
        metadata_key = 'display_localization' if self.display_only else 'localization'
        if manifest.get(metadata_key, {}).get('version') == self.version:
            raise ValueError('当前版本已经完成中文化')
        self.verify_model(manifest)
        verify_files(base, manifest)
        UnifiedLightRAGAdapter.validate(base, manifest)
        validate_vectors(base, nx.read_graphml(base / GRAPH), manifest['embedding_dim'])
        backup_directory = backup_directory.resolve()
        if backup_directory == self.store.root or backup_directory.is_relative_to(self.store.root):
            raise ValueError('完整备份必须放在统一根目录之外')
        self.store.disk_budget(sum(p.stat().st_size for p in self.store.root.rglob('*') if p.is_file()) * 2)
        backup_directory.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(self.store.root, backup_directory, ignore=shutil.ignore_patterns('.writer.lock'))
        original = {p.relative_to(self.store.root).as_posix(): checksum(p)
            for p in self.store.root.rglob('*') if p.is_file() and p.name != '.writer.lock'}
        if any(checksum(backup_directory / name) != value for name, value in original.items()):
            raise ValueError('完整备份验证失败')
        revision = 'rev_' + uuid.uuid4().hex
        work = self.store.root / 'localizations' / revision
        work.mkdir(parents=True)
        shutil.copytree(base, work / 'snapshot')
        state = dict(version=self.version, revision=revision, base_revision=base.name,
            base_manifest_hash=checksum(base / 'manifest.json'), base_files=file_hashes(base),
            backup=str(backup_directory), created_at=datetime.now(timezone.utc).isoformat(),
            prompt_hash=digest(self.prompt), embedding_settings=self.settings, calls=self.calls.copy())
        atomic_json(work / 'localization_state.json', state)
        self.report('已核验完整备份：' + str(backup_directory))
        self.report('可恢复中文化版本：' + revision)
        return work, state

    async def bounded(self, batches, operation) -> None:
        iterator = iter(batches)
        async def worker():
            for batch in iterator:
                await operation(batch)
        tasks = [asyncio.create_task(worker()) for _ in range(self.concurrency)]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    def batches(self, items, char_limit: int = 10000, batch_size: int | None = None):
        batch, characters = [], 0
        limit = batch_size or self.batch_size
        for item in items:
            size = len(item['text'])
            if batch and (len(batch) >= limit or characters + size > char_limit):
                yield batch
                batch, characters = [], 0
            batch.append(item)
            characters += size
        if batch:
            yield batch

    async def translate(self, work: Path, graph):
        cache = work / 'translations'
        cache.mkdir(exist_ok=True)
        if self.display_only:
            for name, attrs in graph.nodes(data=True):
                attrs['display_label'] = str(attrs.get('label') or name)
                attrs['entity_type_label'] = str(attrs.get('entity_type') or '未知')
            fields = [(attrs, field) for _, attrs in graph.nodes(data=True)
                for field in ('display_label', 'entity_type_label')]
        else:
            fields = [(attrs, field) for _, attrs in graph.nodes(data=True) for field in ('description',)]
            fields += [(attrs, field) for _, _, attrs in graph.edges(data=True) for field in ('description', 'keywords')]
        texts = {}
        contexts = {}
        for attrs, field in fields:
            for text in attrs.get(field, '').split('<SEP>'):
                if text.strip():
                    texts[digest(text)] = text
                    if self.display_only and field == 'display_label':
                        contexts[digest(text)] = attrs.get('description', '')[:240]
        translated, pending = {}, []
        for key, text in texts.items():
            path = cache / (key[:32] + '.json')
            if path.exists():
                row = read_json(path)
                if row['original'] != text or row['prompt_hash'] != digest(self.prompt):
                    raise ValueError('翻译断点身份不符')
                self.validate_translation(text, row['text'])
                translated[key] = row['text']
                self.translation_models.add(row['model'])
            elif not re.search(r'[A-Za-z]{2}', text):
                translated[key] = text
            else:
                failed = work / 'translation_failures' / (key[:32] + '.json')
                candidate = read_json(failed) if failed.exists() else None
                try:
                    if not candidate or candidate['original'] != text or candidate['prompt_hash'] != digest(self.prompt):
                        raise ValueError('没有可核验的历史候选')
                    self.validate_translation(text, candidate['candidate'])
                except ValueError:
                    pending.append(dict(id=key, text=text))
                else:
                    atomic_json(path, dict(original=text, text=candidate['candidate'],
                        prompt_hash=digest(self.prompt), model=candidate['model']))
                    translated[key] = candidate['candidate']
                    self.translation_models.add(candidate['model'])
        self.report(f'去重字段 {len(texts)}，待翻译 {len(pending)}，复用/中文原字段 {len(translated)}')
        async def operation(batch):
            for attempt in range(3):
                try:
                    self.record_call('translation')
                    request = [dict(id=str(i), text=row['text']) for i, row in enumerate(batch)]
                    if self.display_only:
                        for source, item in zip(batch, request):
                            item['context'] = contexts.get(source['id'], '实体类型')
                            item['display_hint'] = ('普通名称必须有中文；没有通行中文译名的软件名称，可在原名后括注'
                                'context明确支持的简短中文类型。数字不要重复写，例：Link16数据链，不重复括注16。')
                    if attempt:
                        for item in request:
                            item['required_numeric_literals'] = re.findall(r'\d+(?:[.,]\d+)*', item['text'])
                            item['retry_hint'] = '阿拉伯数字保持原字面写法；例如1990s译为1990年代，不转换为20世纪90年代。'
                    response = await asyncio.wait_for(self.llm(json.dumps(request, ensure_ascii=False),
                        system_prompt=self.prompt, response_format={'type': 'json_object'}, temperature=0,
                        max_tokens=24000), timeout=360)
                    if not isinstance(response, str):
                        raise TranslationResponseError('翻译响应不是JSON文本')
                    result = json.loads(response)
                    if not isinstance(result, dict) or set(result) != {'items'} or not isinstance(result['items'], list) or len(result['items']) != len(batch):
                        raise TranslationResponseError('翻译响应结构不符')
                    by_id = {}
                    for row in result['items']:
                        if (not isinstance(row, dict) or set(row) != {'id', 'text'}
                                or str(row['id']) in by_id):
                            raise TranslationResponseError('翻译响应没有一一对应')
                        by_id[str(row['id'])] = row
                    if set(by_id) != {row['id'] for row in request}:
                        raise TranslationResponseError('翻译响应没有一一对应')
                    invalid = []
                    for index, source in enumerate(batch):
                        row = by_id[str(index)]
                        try:
                            self.validate_translation(source['text'], row['text'])
                            if self.display_only and len(row['text']) > (1000 if source['id'] in contexts else 200):
                                raise ValueError('中文展示字段超过展示上限')
                        except ValueError as exc:
                            invalid.append(source)
                            failures = work / 'translation_failures'
                            failures.mkdir(exist_ok=True)
                            atomic_json(failures / (source['id'][:32] + '.json'), dict(original=source['text'],
                                candidate=row['text'], error=str(exc), attempt=attempt + 1,
                                prompt_hash=digest(self.prompt), model=self.store.config['chat_model_name']))
                            continue
                        atomic_json(cache / (source['id'][:32] + '.json'), dict(original=source['text'], text=row['text'],
                            prompt_hash=digest(self.prompt), model=self.store.config['chat_model_name'],
                            generation_options=self.store.config.get('localization_generation_options', {})))
                        translated[source['id']] = row['text']
                        self.translation_models.add(self.store.config['chat_model_name'])
                    self.report(f'翻译进度 {len(translated)}/{len(texts)}；调用 {self.calls["translation"]}；失败 {self.calls["failures"]}')
                    if invalid:
                        batch = invalid
                        raise ValueError('翻译改变了数字/参数、缺少中文或字段长度异常；有效字段已保存')
                    return
                except Exception as exc:
                    self.record_call('failures')
                    if getattr(exc, 'status_code', None) in (401, 403):
                        raise
                    if isinstance(exc, (json.JSONDecodeError, TranslationResponseError)) and len(batch) > 1:
                        # Thinking models may exhaust the completion budget
                        # before finishing JSON. Shrink within the same worker;
                        # never salvage a truncated response as a valid field.
                        middle = len(batch) // 2
                        await operation(batch[:middle])
                        await operation(batch[middle:])
                        return
                    if attempt == 2:
                        raise
                    await asyncio.sleep(2 * (attempt + 1))
        await self.bounded(self.batches(pending), operation)
        for attrs, field in fields:
            attrs[field] = '<SEP>'.join(translated[digest(text)] if text.strip() else text
                for text in attrs.get(field, '').split('<SEP>'))
        return dict(fields=len(fields), unique_fields=len(texts),
            translated_unique=sum(bool(re.search(r'[A-Za-z]{2}', text)) for text in texts.values()))

    async def embed_vectors(self, work: Path, graph, dimension: int) -> None:
        cache = work / 'embeddings'
        cache.mkdir(exist_ok=True)
        tokenizer = TiktokenTokenizer()
        snapshot = work / 'snapshot'
        for kind in ('entities', 'relationships'):
            data = read_json(snapshot / f'vdb_{kind}.json')
            rows = data['data']
            unique = {}
            for row in rows:
                row['content'] = vector_content(kind, row, graph)
                if len(tokenizer.encode(row['content'])) > self.embedding.max_token_size:
                    raise ValueError('中文向量正文超过模型上限；禁止截断字段后发布')
                unique[digest(row['content'])] = row['content']
            pending = [dict(id=key, text=text) for key, text in unique.items() if not (cache / (key[:32] + '.json')).exists()]
            async def operation(batch):
                for attempt in range(3):
                    try:
                        self.record_call('embedding')
                        vectors = np.asarray(await asyncio.wait_for(self.embedding([r['text'] for r in batch]), timeout=120), dtype=np.float32)
                        if vectors.shape != (len(batch), dimension) or not np.isfinite(vectors).all() or (np.linalg.norm(vectors, axis=1) == 0).any():
                            raise ValueError('embedding 返回维度、数量或数值无效')
                        for item, vector in zip(batch, vectors):
                            atomic_json(cache / (item['id'][:32] + '.json'), dict(content_hash=item['id'],
                                settings=self.settings, vector=base64.b64encode(vector.tobytes()).decode()))
                        self.report(f'{kind} 向量批次完成；调用 {self.calls["embedding"]}')
                        return
                    except Exception as exc:
                        self.record_call('failures')
                        if getattr(exc, 'status_code', None) in (401, 403):
                            raise
                        if attempt == 2:
                            raise
                        await asyncio.sleep(2 * (attempt + 1))
            await self.bounded(self.batches(pending, batch_size=min(self.batch_size, 10)), operation)
            matrix = []
            for row in rows:
                key = digest(row['content'])
                cached = read_json(cache / (key[:32] + '.json'))
                if cached['content_hash'] != key or cached['settings'] != self.settings:
                    raise ValueError('向量断点身份不符')
                vector = np.frombuffer(base64.b64decode(cached['vector']), dtype=np.float32)
                if vector.shape != (dimension,) or not np.isfinite(vector).all() or np.linalg.norm(vector) == 0:
                    raise ValueError('向量断点数值无效')
                row['vector'] = base64.b64encode(zlib.compress(vector.astype(np.float16).tobytes())).decode()
                matrix.append(vector / np.linalg.norm(vector))
            data['matrix'] = base64.b64encode(np.asarray(matrix, dtype=np.float32).tobytes()).decode()
            atomic_json(snapshot / f'vdb_{kind}.json', data)

    def validate(self, work: Path, state: dict, manifest: dict, directory: Path | None = None) -> dict:
        snapshot = directory or work / 'snapshot'
        base = self.store.revision_path(state['base_revision'])
        original = read_json(base / 'manifest.json')
        if manifest['documents'] != original['documents'] or manifest['fingerprint'] != original['fingerprint']:
            raise ValueError('中文化改变了原文清单')
        before, after = nx.read_graphml(base / GRAPH), nx.read_graphml(snapshot / GRAPH)
        if before.is_directed() != after.is_directed() or set(before.nodes) != set(after.nodes) or set(before.edges) != set(after.edges):
            raise ValueError('中文化改变了图结构')
        node_fields = {'display_label', 'entity_type_label'} if self.display_only else {'description'}
        edge_fields = set() if self.display_only else {'description', 'keywords'}
        for old, new, fields in [(before.nodes[n], after.nodes[n], node_fields) for n in before.nodes] + [
                (before.edges[e], after.edges[e], edge_fields) for e in before.edges]:
            if {k:v for k,v in old.items() if k not in fields} != {k:v for k,v in new.items() if k not in fields}:
                raise ValueError('中文化改变了图元数据')
            for field in fields:
                if not self.display_only and old.get(field, '').strip():
                    validate_text(old[field], new[field])
        if self.display_only:
            for name, attrs in before.nodes(data=True):
                label = after.nodes[name].get('display_label', '')
                entity_type = after.nodes[name].get('entity_type_label', '')
                validate_display_text(str(attrs.get('label') or name), label)
                validate_text(str(attrs.get('entity_type') or '未知'), entity_type)
                if len(label) > 1000 or len(entity_type) > 200:
                    raise ValueError('中文展示字段超过展示上限')
        changed = {GRAPH, 'vdb_entities.json', 'vdb_relationships.json'}
        if self.display_only:
            changed = {GRAPH}
        for name, value in state['base_files'].items():
            if name not in changed and checksum(snapshot / name) != value:
                raise ValueError('原文、缓存或检查点发生改写：' + name)
        for kind in ('entities', 'relationships'):
            old = read_json(base / f'vdb_{kind}.json')['data']
            new = read_json(snapshot / f'vdb_{kind}.json')['data']
            omit = {'content', 'vector'}
            if [{k:v for k,v in r.items() if k not in omit} for r in old] != [{k:v for k,v in r.items() if k not in omit} for r in new]:
                raise ValueError('向量ID或元数据发生改写')
        validate_vectors(snapshot, after, manifest['embedding_dim'])
        counts = UnifiedLightRAGAdapter.validate(snapshot, manifest)
        if counts != original['counts']:
            raise ValueError('中文化前后计数不符')
        return counts

    async def run(self, work: Path, state: dict, *, publish: bool = False) -> dict:
        if state['version'] != self.version or state['prompt_hash'] != digest(self.prompt):
            raise ValueError('翻译工具或提示词变化，不能续接')
        self.state, self.state_path = state, work / 'localization_state.json'
        self.prior_calls = state['calls'].copy()
        base = self.store.revision_path(state['base_revision'])
        manifest = copy.deepcopy(read_json(base / 'manifest.json'))
        published = self.store.root / 'versions' / state['revision']
        if published.exists():
            ready = read_json(published / 'manifest.json')
            if ready['revision'] != state['revision'] or ready['base_revision'] != state['base_revision']:
                raise ValueError('待发布中文化版本身份不符')
            verify_files(published, ready)
            self.validate(work, state, ready, directory=published)
            if publish:
                atomic_json(self.store.root / 'current.json', dict(revision=state['revision'], import_id=ready['import_id']))
            return ready
        try:
            graph = nx.read_graphml(base / GRAPH)
            stats = await self.translate(work, graph)
            if not self.display_only:
                await self.embed_vectors(work, graph, manifest['embedding_dim'])
            nx.write_graphml(graph, work / 'snapshot' / GRAPH)
            manifest.update(revision=state['revision'], base_revision=state['base_revision'])
            metadata_key = 'display_localization' if self.display_only else 'localization'
            manifest[metadata_key] = dict(version=self.version, language='Chinese',
                source_revision=state['base_revision'], protected_documents=list(manifest['documents']),
                embedding_settings=self.settings, prompt_hash=digest(self.prompt),
                translation_models=sorted(self.translation_models),
                last_generation_options=self.store.config.get('localization_generation_options', {}),
                completed_at=datetime.now(timezone.utc).isoformat(), stats=stats,
                cache_policy='original-immutable-no-replay', calls={k: self.prior_calls.get(k, 0) + v for k,v in self.calls.items()})
            if state.get('interrupted_call_count_lower_bound'):
                manifest[metadata_key]['call_count_note'] = dict(
                    interrupted_call_count_lower_bound=state['interrupted_call_count_lower_bound'],
                    interrupted_inflight_upper_bound=state['interrupted_inflight_upper_bound'])
            manifest['counts'] = self.validate(work, state, manifest)
            manifest['files'] = file_hashes(work / 'snapshot')
            atomic_json(work / 'snapshot' / 'manifest.json', manifest)
            verify_files(work / 'snapshot', manifest)
            self.store.fault('localization_after_validation')
            if publish:
                if self.store.current()['revision'] != state['base_revision']:
                    raise ValueError('发布基线已改变')
                self.store.fault('localization_before_rename')
                # Keep the validated work snapshot available for recovery even after rename.
                candidate = work / 'publication'
                if candidate.exists():
                    try:
                        if read_json(candidate / 'manifest.json') != manifest:
                            raise ValueError('发布候选清单不符')
                        verify_files(candidate, manifest)
                    except (OSError, ValueError):
                        # Preserve an interrupted copy inside this owned job;
                        # never remove staging or another import's work files.
                        candidate.rename(work / ('publication-incomplete-' + uuid.uuid4().hex[:8]))
                if not candidate.exists():
                    shutil.copytree(work / 'snapshot', candidate)
                verify_files(candidate, manifest)
                candidate.rename(published)
                self.store.fault('localization_before_pointer')
                atomic_json(self.store.root / 'current.json', dict(revision=state['revision'], import_id=manifest['import_id']))
            return manifest
        finally:
            state['calls'] = {k: self.prior_calls.get(k, 0) + v for k,v in self.calls.items()}
            state['translation_models'] = sorted(self.translation_models)
            self.calls = dict(translation=0, embedding=0, failures=0)
            atomic_json(work / 'localization_state.json', state)
