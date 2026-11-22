"""Single writer and immutable complete revisions, with read-only probes."""
import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import uuid
import zlib

import numpy as np
from lightrag.utils import TiktokenTokenizer
from rag.unified_lightrag_adapter import CONTRACT, ImportFailure, UnifiedLightRAGAdapter, digest
from models.settings import same_embedding_space
from services.knowledge_index_metrics import IndexCallMetrics
from utils.logger import get_logger, log_event

logger = get_logger(__name__)


def atomic_json(path: Path, value: dict):
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class UnifiedKnowledgeStore:
    def __init__(self, root: Path, config: dict, model_provider, fault=None):
        self.root, self.config, self.model_provider = root.resolve(), config, model_provider
        self.fault = fault or (lambda point: None)
        self.writer = None

    def acquire(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self.writer = (self.root / '.writer.lock').open('a+b')
        try:
            self.writer.seek(0)
            if not self.writer.read(1):
                self.writer.write(b'0')
                self.writer.flush()
            self.writer.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.writer.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.writer.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.writer.close()
            self.writer = None
            raise ImportFailure('UNIFIED_WRITER_BUSY', '统一库已有活动写者', 503) from exc
        for name in ('uploads', 'staging', 'versions'):
            (self.root / name).mkdir(exist_ok=True)

    def close(self):
        if self.writer:
            self.writer.close()
            self.writer = None

    def current(self):
        path = self.root / 'current.json'
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None

    def revision_path(self, revision=None):
        import re
        revision = revision or (self.current() or {}).get('revision')
        if not revision or not re.fullmatch(r'rev_[a-f0-9]{32}', revision):
            raise ImportFailure('UNIFIED_STORE_UNCONFIGURED', '尚无已发布统一版本', 503)
        path = self.root / 'versions' / revision
        if not (path / 'manifest.json').is_file():
            raise ImportFailure('REVISION_NOT_FOUND', '已发布版本不存在', 404)
        return path

    def manifest(self, revision=None):
        return json.loads((self.revision_path(revision) / 'manifest.json').read_text(encoding='utf-8'))

    def disk_budget(self, size):
        if shutil.disk_usage(self.root).free < size + 64 * 1024**2:
            raise ImportFailure('INSUFFICIENT_DISK_SPACE', '统一库磁盘空间不足', 503)

    async def migrate_vectors(self, work: Path, manifest: dict, embedding) -> None:
        """Re-embed all existing namespaces before opening native storage.

        Each complete namespace is atomic and recorded by checksum. A failed
        migration cannot be opened/published, and retries reuse finished files.
        The source publication and extraction checkpoints are never rewritten.
        """
        expected = self.config.get('index_model_settings')
        if not expected:
            return
        recorded = manifest.get('localization', {}).get('embedding_settings') or manifest.get('index_model_settings')
        progress_path = work / 'scenario_vector_migration.json'
        if same_embedding_space(recorded, expected) and not progress_path.exists():
            return
        progress = json.loads(progress_path.read_text(encoding='utf-8')) if progress_path.exists() else {}
        if not same_embedding_space(progress.get('settings'), expected):
            progress = dict(settings=expected, completed={})
        else:
            progress['settings'] = expected
        # Persist intent before replacing even the first file, including when
        # settings are switched back during an interrupted migration.
        atomic_json(progress_path, progress)
        tokenizer = TiktokenTokenizer()
        for kind in ('chunks', 'entities', 'relationships'):
            path = work / f'vdb_{kind}.json'
            if not path.exists():
                continue
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
            if progress['completed'].get(kind) == checksum:
                continue
            data = json.loads(path.read_text(encoding='utf-8'))
            rows, matrix = data['data'], []
            for start in range(0, len(rows), 10):
                batch = rows[start:start + 10]
                texts = [row['content'] for row in batch]
                if any(len(tokenizer.encode(text)) > embedding.max_token_size for text in texts):
                    raise ImportFailure('EMBEDDING_INPUT_TOO_LONG', '已有向量正文超过新模型 token 上限；检查点已保留', 409)
                vectors = np.asarray(await embedding(texts, context='document'), dtype=np.float32)
                if (vectors.shape != (len(batch), embedding.embedding_dim) or not np.isfinite(vectors).all()
                        or (np.linalg.norm(vectors, axis=1) == 0).any()):
                    raise ImportFailure('EMBEDDING_OUTPUT_INVALID', '新向量数量、维度或数值无效；检查点已保留', 503)
                for row, vector in zip(batch, vectors):
                    compressed = vector.astype(np.float16)
                    if not np.isfinite(compressed).all() or np.linalg.norm(compressed.astype(np.float32)) == 0:
                        raise ImportFailure('EMBEDDING_OUTPUT_INVALID', '新向量无法保存为有效压缩向量', 503)
                    row['vector'] = base64.b64encode(zlib.compress(compressed.tobytes())).decode()
                    matrix.append(vector / np.linalg.norm(vector))
            data['embedding_dim'] = embedding.embedding_dim
            data['matrix'] = base64.b64encode(np.asarray(matrix, dtype=np.float32).tobytes()).decode()
            self.disk_budget(len(json.dumps(data).encode('utf-8')))
            atomic_json(path, data)
            progress['completed'][kind] = hashlib.sha256(path.read_bytes()).hexdigest()
            atomic_json(progress_path, progress)
        manifest['index_model_settings'] = dict(expected)
        manifest['embedding_dim'] = embedding.embedding_dim
        if manifest.get('localization'):
            manifest['localization'] = {**manifest['localization'], 'embedding_settings': dict(expected)}
        atomic_json(work / 'manifest.json', manifest)
        progress_path.unlink()

    async def build(self, batch, stage):
        current = self.current()
        revision = batch['revision']
        work = self.root / 'staging' / revision
        published = self.root / 'versions' / revision
        if current and current['revision'] == revision:
            return self.manifest(revision)
        expected = self.config.get('index_model_settings')
        if published.exists():
            manifest = json.loads((published / 'manifest.json').read_text(encoding='utf-8'))
        elif work.exists():
            manifest = json.loads((work / 'manifest.json').read_text(encoding='utf-8'))
        else:
            docs = {}
            if current:
                base = self.revision_path()
                self.disk_budget(sum(p.stat().st_size for p in base.rglob('*') if p.is_file()) * 2)
                await asyncio.to_thread(shutil.copytree, base, work)
                docs.update(self.manifest()['documents'])
            else:
                work.mkdir()
            for doc in batch['documents']:
                if doc.get('excluded'):
                    continue
                accepted = [c for c in doc.get('chunks', []) if not c['excluded']]
                if not accepted:
                    continue
                docs[doc['document_id']] = dict(content='\n\n'.join(c['content'] for c in accepted), chunks=accepted,
                    name=doc['name'], file_hash=doc['file_hash'], configuration=doc['configuration'],
                    import_id=batch['import_id'], track_id=batch['import_id'])
            manifest = dict(contract=CONTRACT, metadata_format='category_side_v2', lightrag_version='1.5.7',
                revision=revision, base_revision=current['revision'] if current else None,
                import_id=batch['import_id'], configuration_hash=batch['config_hash'],
                documents=docs, fingerprint=digest(docs))
            manifest['index_model_settings'] = self.manifest().get('index_model_settings', {}) if current else (expected or {})
            if current and self.manifest().get('localization'):
                manifest['localization'] = self.manifest()['localization']
            atomic_json(work / 'manifest.json', manifest)
        if manifest['base_revision'] != (current or {}).get('revision'):
            raise ImportFailure('RESUME_CONFIGURATION_CONFLICT', '期间已有新版本发布，须基于最新版本重新构建', 409)
        if manifest['contract'] != CONTRACT or digest(manifest['documents']) != manifest['fingerprint']:
            raise ImportFailure('CHUNKING_CONFIGURATION_MISMATCH', '冻结清单或回调版本变化', 409)
        if not published.exists():
            llm, embedding = self.model_provider()
            from services.knowledge_embedding_cache import ImportEmbeddingCache
            cache = ImportEmbeddingCache(self.root / 'uploads' / batch['import_id'] / 'embedding_cache',
                self.config.get('index_model_settings') or {}, embedding)
            embedding = cache.embedding
            await self.migrate_vectors(work, manifest, embedding)
            manifest['embedding_dim'] = embedding.embedding_dim
            old_model = (batch.get('processing_config') or {}).get('chat_model_name')
            metrics = IndexCallMetrics(llm)
            adapter = UnifiedLightRAGAdapter(work, manifest, llm=metrics.call, embedding=embedding,
                extraction_config=self.config, checkpoint_model_names=[old_model] if old_model else None)
            try:
                await adapter.build()
            finally:
                batch['build_metrics'] = {**adapter.metrics, **metrics.summary(),
                    'embedding_cache_hits': cache.hits, 'embedding_texts_submitted': cache.submitted}
                metrics_path = work / 'scenario_build_metrics.json'
                try:
                    history = json.loads(metrics_path.read_text(encoding='utf-8')) if metrics_path.exists() else []
                    history.append(dict(at=datetime.now(timezone.utc).isoformat(),
                        import_id=batch['import_id'], **batch['build_metrics']))
                    atomic_json(metrics_path, history)
                except (OSError, ValueError):
                    log_event(logger, logging.WARNING, 'knowledge_import_metrics_write_failed',
                        import_id=batch['import_id'], revision=revision)
                log_event(logger, logging.INFO, 'knowledge_import_build_metrics',
                    import_id=batch['import_id'], revision=revision, **batch['build_metrics'])
            self.fault('after_index')
            await stage('validating')
            for name in ('graph_chunk_entity_relation.graphml', 'vdb_chunks.json', 'vdb_entities.json', 'vdb_relationships.json'):
                size = (work / name).stat().st_size
                budget = self.config['index_file_bytes']
                if size > budget:
                    raise ImportFailure('GRAPH_RESOURCE_LIMIT',
                        f'索引文件 {name} 大小 {size} 字节（{size / 1024**2:.2f} MiB），'
                        f'超过读取预算 {budget} 字节（{budget / 1024**2:.2f} MiB）；'
                        '检查点已保留，请调整 knowledge_import.yml 的 index_file_bytes 和 '
                        'knowledge_graph.yml 的 limits.max_file_bytes，重启后继续原批次', 503)
            manifest['counts'] = await asyncio.to_thread(adapter.validate, work, manifest)
            manifest['files'] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in work.iterdir() if p.is_file() and p.name != 'manifest.json'}
            atomic_json(work / 'manifest.json', manifest)
            self.fault('after_validation')
            await stage('publishing')
            os.replace(work, published)
        else:
            await stage('publishing')
            await asyncio.to_thread(UnifiedLightRAGAdapter.validate, published, manifest)
            for name, checksum in manifest.get('files', {}).items():
                if Path(name).name != name or hashlib.sha256((published / name).read_bytes()).hexdigest() != checksum:
                    raise ImportFailure('VALIDATION_FAILED', '待发布版本文件校验失败', 409)
        self.fault('before_pointer')
        atomic_json(self.root / 'current.json', dict(revision=revision, import_id=batch['import_id']))
        self.fault('after_pointer')
        return manifest

    async def probe(self, request):
        return await self.search(request.query, revision=request.revision, category=request.category,
            side=request.side, include_shared=request.include_shared, top_k=request.top_k)

    async def search(self, query: str, *, revision: str | None = None, category: str | None = None,
            side: str = 'all', include_shared: bool = True, include_unknown: bool = True, top_k: int = 5) -> dict:
        # 固定一次指针读取，后续发布或回退不改变本次查询的版本。
        path, manifest, allowed = await asyncio.to_thread(
            self._search_manifest, revision, category, side, include_shared, include_unknown)
        if not allowed:
            return dict(revision=path.name, items=[])
        expected = self.config.get('index_model_settings')
        recorded = manifest.get('localization', {}).get('embedding_settings') or manifest.get('index_model_settings')
        if expected and not same_embedding_space(recorded, expected):
            raise ImportFailure('EMBEDDING_CONFIGURATION_MISMATCH',
                '查询向量模型或维度与所选发布版本不一致；请完成续传后查询新版本，或使用该版本原模型和维度', 409)
        _, embedding = self.model_provider()
        vector = np.asarray((await embedding([query]))[0], dtype=np.float32)
        if vector.ndim != 1 or not np.isfinite(vector).all() or np.linalg.norm(vector) == 0:
            raise ImportFailure('EMBEDDING_OUTPUT_INVALID', '查询向量无效', 503)
        items = await asyncio.to_thread(self._rank_chunks, path, allowed, vector, top_k)
        return dict(revision=path.name, items=items)

    def _search_manifest(self, revision, category, side, include_shared, include_unknown):
        path = self.revision_path(revision)
        manifest = self.manifest(path.name)
        if (manifest.get('contract') != CONTRACT or manifest.get('metadata_format') != 'category_side_v2'
                or manifest.get('revision') != path.name):
            raise ImportFailure('VALIDATION_FAILED', '统一库发布清单或分类契约无效', 503)
        allowed = {c['chunk_id']: (doc, c) for doc in manifest['documents'].values() for c in doc['chunks']
            if (category is None or c['category'] == category)
            and (include_unknown or c['side'] != 'unknown')
            and (side == 'all' or c['side'] == side or (include_shared and side in ('red', 'blue') and c['side'] == 'shared'))}
        return path, manifest, allowed

    def _rank_chunks(self, path, allowed, vector, top_k):
        index = path / 'vdb_chunks.json'
        if index.stat().st_size > self.config.get('index_file_bytes', 1073741824):
            raise ImportFailure('GRAPH_RESOURCE_LIMIT', '文本块索引超过读取预算', 503)
        data = json.loads(index.read_text(encoding='utf-8'))['data']
        ranked = []
        for record in data:
            cid = record['__id__']
            if cid not in allowed:
                continue
            raw = np.frombuffer(zlib.decompress(base64.b64decode(record['vector'])), dtype=np.float16).astype(np.float32)
            if len(raw) != len(vector) or not np.isfinite(raw).all() or np.linalg.norm(raw) == 0:
                raise ImportFailure('FILTER_UNSUPPORTED', '查询 embedding 维度与发布版本不一致', 503)
            score = float(np.dot(raw, vector) / max(np.linalg.norm(raw) * np.linalg.norm(vector), 1e-12))
            ranked.append((score, cid))
        ranked.sort(key=lambda row: (-row[0], row[1]))
        items = []
        for score, cid in ranked[:top_k]:
            doc, chunk = allowed[cid]
            items.append(dict(chunk_id=cid, score=score, content=chunk['content'], category=chunk['category'], side=chunk['side'],
                source=dict(name=doc['name'], import_id=doc['import_id'], location=chunk['location'])))
        return items
