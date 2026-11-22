"""Persistent batch orchestration around native LightRAG indexing."""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import time
import uuid

from lightrag import LightRAG
from rag.unified_lightrag_adapter import CONTRACT, ImportFailure, digest
from rag.unified_import_progress import COMPATIBLE_NATIVE_ADAPTER_HASHES
from rag.knowledge_graph_language import language_options
from repositories.knowledge_import_repository import KnowledgeImportRepository, now
from services.document_parse_service import parse_isolated
from services.knowledge_chunk_service import prepare_chunks, valid_split_offsets, slice_location, pack_classified_chunks
from services.knowledge_classification_service import classify_chunk, index_models, HybridKnowledgeClassifier
from services.knowledge_embedding_cache import ImportEmbeddingCache
from models.lightrag import index_embedding
from services.unified_knowledge_store import UnifiedKnowledgeStore, atomic_json
from utils.logger import bind_log_context, get_logger, log_event
from models.settings import get_model_config, effective_base_url, index_model_settings, normalize_index_settings, same_embedding_space
from utils.config_handler import ConfigHandler

logger = get_logger(__name__)

ACTIVE = {'queued', 'parsing', 'chunking', 'classifying', 'ready_to_build', 'building', 'validating', 'publishing'}
OPERATIONAL_CONFIG = {
    'enabled', 'max_files', 'max_batch_bytes', 'file_bytes', 'max_pdf_pages',
    'max_batch_pages', 'max_text_characters', 'max_batch_characters', 'max_chunks',
    'max_batch_chunks', 'queue_depth', 'classification_concurrency', 'parse_timeout',
    'parse_unit_timeout', 'parse_memory_bytes', 'index_file_bytes',
    'draft_retention_days', 'recovery_retention_days', 'published_versions_retained',
}


def load_config():
    base = Path(__file__).resolve().parents[1]
    config = ConfigHandler.load_knowledge_import_config()
    config['classifier_code_hash'] = digest((base / 'services/knowledge_classification_service.py').read_text(encoding='utf-8'))
    config['extraction_code_hash'] = digest([
        (base / 'rag/unified_lightrag_adapter.py').read_text(encoding='utf-8'),
        (base / 'rag/unified_import_progress.py').read_text(encoding='utf-8'),
        (base / 'rag/knowledge_graph_language.py').read_text(encoding='utf-8')])
    config['extraction_native_settings'] = {key: LightRAG.__dataclass_fields__[key].default for key in (
        'entity_extraction_use_json', 'entity_extract_max_gleaning',
        'entity_extract_max_records', 'entity_extract_max_entities')}
    chat = get_model_config('chat_model')
    config['chat_model_name'] = chat.model_name
    config['chat_model_settings'] = dict(backend='openai', base_url=effective_base_url(chat))
    config['extraction_language'] = config.pop('lightrag_language', 'Chinese')
    labels = config.pop('lightrag_entity_types_zh')
    config['extraction_language_options'] = language_options(config['extraction_language'], {'lightrag_entity_types_zh': labels})
    config['index_model_settings'] = index_model_settings()
    limit = min(config['chunk_max_tokens'], config['index_model_settings']['max_token_size'])
    config['chunk_max_tokens'] = limit
    config['chunk_tokens'] = min(config['chunk_tokens'], limit)
    semantic = config.get('classification_semantic', {})
    if semantic.get('enabled'):
        expected = {'environment', 'formation', 'weapon', 'task', 'red', 'blue', 'shared'}
        prototypes = semantic.get('prototypes', {})
        if (set(prototypes) != expected or any(not isinstance(values, list) or len(values) < 2
                or any(not isinstance(text, str) or not text.strip() for text in values)
                for values in prototypes.values())
                or len({len(values) for values in prototypes.values()}) != 1):
            raise ValueError('语义分类须为四个类别及 red/blue/shared 配置等量、至少两个非空原型')
        for name in ('rule_weight', 'min_similarity', 'min_similarity_margin', 'min_score', 'min_margin',
                'override_similarity', 'override_similarity_margin', 'override_score', 'override_margin'):
            if type(semantic.get(name)) not in (int, float) or not 0 <= semantic[name] <= 1:
                raise ValueError(f'classification_semantic.{name} 必须在 0 到 1 之间')
        if semantic.get('temperature', 0) <= 0 or semantic.get('timeout', 0) <= 0:
            raise ValueError('语义分类温度和超时必须为正数')
    config['model_signature'] = digest({**config['index_model_settings'], 'chat_model_name': chat.model_name})
    return config


class KnowledgeImportService:
    def __init__(self, root=None, config=None, parser=parse_isolated, classifier=classify_chunk, model_provider=index_models, fault=None, embedding_provider=None):
        self.config = config or load_config()
        configured = root or os.getenv('SCENARIO_UNIFIED_RAG_ROOT')
        self.root = Path(configured) if configured else None
        if self.root and not self.root.is_absolute():
            self.root = Path(__file__).resolve().parents[2] / self.root
        if self.root:
            self.root = self.root.resolve()
            repository = Path(__file__).resolve().parents[2]
            protected = [repository / name for name in ('environment', 'red_formation', 'blue_formation', 'red_weapon', 'blue_weapon', 'red_task', 'blue_task', 'src/lw_db')]
            if any(self.root == p.resolve() or self.root.is_relative_to(p.resolve()) for p in protected):
                raise ImportFailure('UNIFIED_STORE_UNCONFIGURED', '统一库不能指向真实旧库目录', 503)
        self.parser, self.classifier = parser, classifier
        self.embedding_provider = embedding_provider or (index_embedding if model_provider is index_models else lambda: model_provider()[1])
        self.store = UnifiedKnowledgeStore(self.root, self.config, model_provider, fault) if self.root else None
        self.repo = KnowledgeImportRepository(self.root / 'imports.db') if self.root else None
        self.lock, self.wakeup = asyncio.Lock(), asyncio.Event()
        self.worker, self.closing, self.opened = None, False, False

    def require_enabled(self):
        if not self.store or not self.config['enabled']:
            raise ImportFailure('UNIFIED_STORE_UNCONFIGURED', '请由管理员配置独立统一库根目录', 503)

    async def open(self, *, start_worker=True):
        self.require_enabled()
        async with self.lock:
            if self.opened:
                return
            try:
                self.store.acquire()
                await self.repo.open()
                for batch in await self.repo.history(limit=100000):
                    pointer = self.store.current()
                    if pointer and pointer['import_id'] == batch['import_id']:
                        batch['status'] = 'succeeded'
                    elif batch['status'] in ACTIVE:
                        log_event(logger, logging.WARNING, 'knowledge_import_interrupted',
                            import_id=batch['import_id'], attempt=batch['attempt'], stage=batch['status'],
                            error_code='IMPORT_INTERRUPTED')
                        batch['status'] = 'failed'
                        batch['error'] = dict(code='IMPORT_INTERRUPTED', message='服务重启中断；请继续上次导入')
                    else:
                        continue
                    await self.repo.save(batch, batch['version'])
                self.opened = True
                self.closing = False
                if start_worker:
                    self.worker = asyncio.create_task(self._run())
            except BaseException:
                try:
                    await self.repo.close()
                finally:
                    self.store.close()
                raise

    async def close(self):
        self.closing = True
        try:
            if self.worker:
                self.wakeup.set()
                try:
                    await asyncio.wait_for(asyncio.shield(self.worker), 10)
                except asyncio.TimeoutError:
                    self.worker.cancel()
                    await asyncio.gather(self.worker, return_exceptions=True)
                except BaseException:
                    self.worker.cancel()
                    await asyncio.gather(self.worker, return_exceptions=True)
                    raise
        finally:
            self.worker = None
            if self.opened:
                try:
                    await self.repo.close()
                finally:
                    self.opened = False
                    self.store.close()

    def capabilities(self):
        return dict(enabled=bool(self.root and self.config['enabled']), limits=self.config,
            categories=['environment', 'formation', 'weapon', 'task'], sides=['red', 'blue', 'shared', 'unknown'],
            current_revision=(self.store.current() or {}).get('revision') if self.store else None)

    async def upload(self, files, key, description=''):
        await self.open()
        if not key or len(key) > 200:
            raise ImportFailure('IDEMPOTENCY_KEY_REQUIRED', '需要 Idempotency-Key', 422)
        if not 1 <= len(files) <= self.config['max_files']:
            raise ImportFailure('FILE_TOO_LARGE', '批次文件数量超限', 413)
        iid = 'imp_' + uuid.uuid4().hex
        folder = self.root / 'uploads' / iid
        folder.mkdir()
        docs, total = [], 0
        try:
            for upload in files:
                name = (upload.filename or '').replace('\\', '/').split('/')[-1][:240]
                ext = Path(name).suffix.lower()
                if ext not in self.config['file_bytes']:
                    raise ImportFailure('UNSUPPORTED_FILE_TYPE', '仅支持 Markdown、PDF、DOCX；旧 Word 请另存为 DOCX', 415)
                did = 'doc_' + uuid.uuid4().hex
                path = folder / did
                hasher, size = hashlib.sha256(), 0
                with path.open('wb') as stream:
                    while data := await upload.read(1024 * 1024):
                        size += len(data)
                        total += len(data)
                        if size > self.config['file_bytes'][ext] or total > self.config['max_batch_bytes']:
                            raise ImportFailure('FILE_TOO_LARGE', '文件或批次容量超限，请拆批上传', 413)
                        self.store.disk_budget(len(data))
                        hasher.update(data)
                        stream.write(data)
                if not size:
                    raise ImportFailure('NO_EXTRACTABLE_TEXT', '不能上传空文件')
                with path.open('rb') as stream:
                    signature = stream.read(8)
                if (ext == '.pdf' and not signature.startswith(b'%PDF-')) or (ext == '.docx' and not signature.startswith(b'PK')):
                    raise ImportFailure('INVALID_DOCUMENT', '扩展名与文件结构不符')
                docs.append(dict(document_id=did, name=name, extension=ext, file_hash=hasher.hexdigest(),
                    bytes=size, status='awaiting_configuration', existing_matches=[], verified=False))
            request_hash = digest(dict(files=[(d['file_hash'], d['name']) for d in docs], description=description))
            async with self.lock:
                prior = await self.repo.by_key(key)
                if prior:
                    if prior['request_hash'] != request_hash:
                        raise ImportFailure('VERSION_CONFLICT', '相同幂等键对应不同上传', 409)
                    return self.public(prior)
                for doc in docs:
                    for match in await self.repo.matches(doc['file_hash']):
                        batch = await self.repo.get(match['import_id'])
                        old = next(d for d in batch['documents'] if d['document_id'] == match['id'])
                        doc['existing_matches'].append(dict(import_id=batch['import_id'], document_id=old['document_id'],
                            created_at=batch['created_at'], status=batch['status'], configuration=old.get('configuration'), **self.recovery(batch)))
                batch = dict(import_id=iid, idempotency_key=key, request_hash=request_hash, description=description,
                    status='awaiting_configuration', version=1, attempt=0, created_at=now(), documents=docs,
                    contract=CONTRACT, config_hash=digest(self.config), error=None, cancel_requested=False,
                    recoverable_until=(datetime.now(timezone.utc) + timedelta(days=self.config['recovery_retention_days'])).isoformat())
                self.record_configuration(batch)
                await self.repo.save(batch)
            return self.public(batch)
        except OSError as exc:
            code = 'INSUFFICIENT_DISK_SPACE' if exc.errno == 28 or getattr(exc, 'winerror', None) == 112 else 'UPLOAD_FAILED'
            raise ImportFailure(code, '上传存储失败，请检查统一库磁盘空间及权限', 503) from exc
        finally:
            # A failed/interrupted upload owns only these generated files.
            if not await self.repo.by_key(key) or (await self.repo.by_key(key))['import_id'] != iid:
                for child in folder.iterdir():
                    child.unlink()
                folder.rmdir()

    def recovery(self, batch):
        reason = None
        if batch.get('cleanup_pending'):
            reason = '缓存清理未完成，请重试清理'
        elif batch.get('checkpoints_removed'):
            reason = '检查点已清理'
        elif datetime.fromisoformat(batch['recoverable_until']) < datetime.now(timezone.utc):
            reason = '检查点保留期限已过'
        elif not self.processing_compatible(batch):
            reason = self.configuration_change_reason(batch)
        else:
            for doc in batch['documents']:
                path = self.root / 'uploads' / batch['import_id'] / doc['document_id']
                if not path.is_file():
                    reason = '原始文件检查点缺失'
                    break
        revision = batch.get('revision')
        # A stale baseline must not mask an incompatible configuration and make
        # the rebuild command bypass the compatibility gate.
        if revision and not reason:
            work = self.root / 'staging' / revision / 'manifest.json'
            if not work.exists() and (self.store.current() or {}).get('revision') != revision:
                work = self.root / 'versions' / revision / 'manifest.json'
            if work.exists():
                try:
                    manifest = json.loads(work.read_text(encoding='utf-8'))
                    if manifest['contract'] != CONTRACT:
                        reason = '处理配置或回调版本变化'
                    elif manifest['fingerprint'] != digest(manifest['documents']):
                        reason = '冻结检查点损坏'
                    elif manifest['base_revision'] != (self.store.current() or {}).get('revision'):
                        reason = '期间已有新版本发布，需要基于最新版本重新构建'
                except (ValueError, KeyError):
                    reason = '冻结检查点损坏'
        return dict(can_resume=not reason and batch['status'] in ('failed', 'cancelled'),
            resume_stage='building' if revision else 'parsing/classifying', resume_reason=reason,
            requires_rebuild=bool(reason), recoverable_until=batch['recoverable_until'])

    def processing_configuration(self, batch: dict) -> dict:
        config = dict(self.config)
        if 'classification_semantic' in config:
            config['classification_semantic'] = {k: v for k, v in config['classification_semantic'].items() if k != 'timeout'}
        if batch.get('start_hash') and all(d.get('configuration', {}).get('classification_mode') == 'manual' for d in batch['documents']):
            for key in ('classifier_version', 'classifier_code_hash', 'classification_rules', 'classification_threshold', 'classification_semantic'):
                config.pop(key, None)
        return {k: v for k, v in config.items() if k not in OPERATIONAL_CONFIG}

    def configuration_hash(self, batch: dict) -> str:
        return digest(self.processing_configuration(batch))

    def record_configuration(self, batch: dict) -> None:
        # Round-trip to detach nested rule dictionaries from live configuration.
        batch['processing_config'] = json.loads(json.dumps(self.processing_configuration(batch)))
        batch['config_hash'] = digest(batch['processing_config'])

    def processing_compatible(self, batch: dict) -> bool:
        if batch.get('contract') != CONTRACT:
            return False
        if (batch.get('classification_embedding_settings') and not batch.get('frozen_chunks_hash')
                and any(c.get('classified') for d in batch['documents']
                    if d.get('configuration', {}).get('classification_mode') == 'auto' for c in d.get('chunks', []))
                and not same_embedding_space(batch['classification_embedding_settings'], self.config.get('index_model_settings'))):
            return False
        snapshot = batch.get('processing_config')
        if snapshot is not None:
            return digest(snapshot) == batch['config_hash'] == digest(self.resume_configuration(batch))
        # Legacy checkpoints saved only a full-config digest. Without a snapshot
        # a mismatch cannot safely be attributed to an operational setting.
        config = dict(self.config)
        config.pop('chunk_packing', None)
        if batch.get('start_hash') and all(d.get('configuration', {}).get('classification_mode') == 'manual' for d in batch['documents']):
            for key in ('classifier_version', 'classifier_code_hash', 'classification_rules', 'classification_threshold', 'classification_semantic'):
                config.pop(key, None)
        if batch['config_hash'] == digest(config):
            return True
        config.pop('index_model_settings', None)
        return batch['config_hash'] == digest(config)

    def resume_configuration(self, batch: dict) -> dict:
        """Allow model replacements without changing the persisted checkpoint.

        Native retry keeps processed documents and partitions extraction caches
        by model identity. Changed embedding spaces trigger vector migration
        in the working copy; endpoint/limit changes reuse existing vectors.
        Extraction contracts remain strictly checked.
        """
        current = self.processing_configuration(batch)
        snapshot = batch.get('processing_config') or {}
        if batch.get('frozen_chunks_hash'):
            # Frozen content/classifications are verified separately. New preprocessing
            # applies only to new batches, never to an already frozen checkpoint.
            for key in ('parser_version', 'chunker_version', 'chunk_tokens', 'chunk_max_tokens',
                    'chunk_overlap', 'chunk_packing', 'classifier_version', 'classifier_code_hash',
                    'classification_rules', 'classification_threshold', 'classification_semantic'):
                if key in snapshot:
                    current[key] = snapshot[key]
                else:
                    current.pop(key, None)
        # This additive feature is disabled for pre-packing checkpoints. Never
        # rewrite their frozen IDs or require re-extraction just to upgrade.
        if 'chunk_packing' not in snapshot:
            current.pop('chunk_packing', None)
        # Only the provider factory moved; the classification rules are identical.
        if (snapshot.get('classifier_code_hash') == '0a945f7511e6166370dabc906b1910fa7b3bcf8e9b304ae31c20ff857262b3db'
                and current.get('classifier_code_hash') == '2c71c3d7b6b2d8034802d984b856ba49b5f12ef73dde1fa220f79ebf1bf75627'):
            current['classifier_code_hash'] = snapshot['classifier_code_hash']
        if (snapshot.get('extraction_code_hash') in COMPATIBLE_NATIVE_ADAPTER_HASHES
                and snapshot.get('extraction_version') == current.get('extraction_version') == 'lightrag-native-1.5.7-v1'):
            current['extraction_code_hash'] = snapshot['extraction_code_hash']
        index_settings = current.get('index_model_settings')
        if isinstance(index_settings, dict) and snapshot.get('chat_model_name'):
            old_settings = snapshot.get('index_model_settings') or index_settings
            old_signature = digest({**old_settings, 'chat_model_name': snapshot['chat_model_name']})
            new_signature = digest({**index_settings, 'chat_model_name': current.get('chat_model_name')})
            mutable = {'embedding_model_name', 'base_url', 'dimensions', 'max_token_size'}
            old_fixed = {k: v for k, v in normalize_index_settings(old_settings).items() if k not in mutable}
            new_fixed = {k: v for k, v in normalize_index_settings(index_settings).items() if k not in mutable}
            if 'index_model_settings' not in snapshot:
                old_fixed = {'backend': 'openai'}
            # Older snapshots have only an opaque composite model signature.
            # Unknown vector provenance is handled by re-embedding, not reuse.
            old_signature_valid = ('index_model_settings' not in snapshot
                or snapshot.get('model_signature') == old_signature)
            if (old_fixed == new_fixed and old_signature_valid
                    and current.get('model_signature') == new_signature):
                current['chat_model_name'] = snapshot['chat_model_name']
                current['model_signature'] = snapshot.get('model_signature')
                if 'index_model_settings' in snapshot:
                    current['index_model_settings'] = old_settings
                else:
                    current.pop('index_model_settings')
                old_chat = snapshot.get('chat_model_settings')
                new_chat = current.get('chat_model_settings')
                # Only the extraction endpoint may differ. Preserve protocol
                # checks and reject unknown setting changes as before.
                if (isinstance(old_chat, dict) and isinstance(new_chat, dict)
                        and old_chat.get('backend') == new_chat.get('backend') == 'openai'
                        and {**new_chat, 'base_url': old_chat.get('base_url')} == old_chat):
                    current['chat_model_settings'] = old_chat
            if 'chat_model_settings' not in snapshot:
                # The legacy native contract used OpenAI-compatible callbacks;
                # its shared address need not match the replacement embedding
                # endpoint. Unknown chat options still fail compatibility.
                chat_settings = current.get('chat_model_settings') or {}
                if chat_settings.get('backend') == 'openai' and set(chat_settings) == {'backend', 'base_url'}:
                    current.pop('chat_model_settings')
        return current

    def configuration_change_reason(self, batch: dict) -> str:
        if (batch.get('classification_embedding_settings') and not batch.get('frozen_chunks_hash')
                and not same_embedding_space(batch['classification_embedding_settings'], self.config.get('index_model_settings'))):
            return '分类向量模型变化；未完成分类须用当前规则重新分析'
        snapshot = batch.get('processing_config')
        if batch.get('contract') != CONTRACT or snapshot is None:
            return '处理配置或回调版本变化'
        if digest(snapshot) != batch['config_hash']:
            return '处理配置检查点损坏'
        current = self.resume_configuration(batch)
        changed = {key for key in snapshot.keys() | current.keys() if snapshot.get(key) != current.get(key)}
        labels = []
        if changed & {'parser_version', 'chunker_version', 'chunk_tokens', 'chunk_max_tokens', 'chunk_overlap', 'chunk_packing'}:
            labels.append('正文解析或分块规则')
        if any(key.startswith('classif') for key in changed):
            labels.append('分类规则或实现')
        if any(key.startswith('extraction_') or key in ('model_signature', 'chat_model_settings', 'index_model_settings') for key in changed):
            labels.append('抽取模型、结构约束或回调实现')
        return '处理配置或回调版本变化' + ('：' + '、'.join(labels) if labels else '')

    async def cleanup_expired(self):
        """Explicit administrator maintenance, protected by the same writer lock."""
        import shutil
        await self.open()
        removed = []
        async with self.lock:
            referenced = set()
            for manifest_path in (self.root / 'versions').glob('rev_*/manifest.json'):
                manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
                referenced.update(d['import_id'] for d in manifest['documents'].values())
            for batch in await self.repo.history(limit=100000):
                if batch['status'] not in ('awaiting_configuration', 'failed', 'cancelled') or batch['import_id'] in referenced:
                    continue
                days = self.config['draft_retention_days'] if batch['status'] == 'awaiting_configuration' else self.config['recovery_retention_days']
                if datetime.fromisoformat(batch['updated_at']) + timedelta(days=days) >= datetime.now(timezone.utc):
                    continue
                targets = [self.root / 'uploads' / batch['import_id']]
                if batch.get('revision'):
                    targets.append(self.root / 'staging' / batch['revision'])
                for target in targets:
                    target = target.resolve()
                    if target.parent not in ((self.root / 'uploads').resolve(), (self.root / 'staging').resolve()):
                        raise ImportFailure('UNSAFE_STORAGE_PATH', '清理目标不属于导入暂存目录', 409)
                    if target.is_dir():
                        await asyncio.to_thread(shutil.rmtree, target)
                batch['checkpoints_removed'] = True
                await self.repo.save(batch, batch['version'])
                await self.repo.clear_checkpoints(batch['import_id'])
                removed.append(batch['import_id'])
        return removed

    def owned_directory(self, parent: str, name: str) -> Path:
        """Validate resolved targets before copying or removing any import data."""
        directory = self.root / parent
        target = directory / name
        if directory.resolve() != directory or target.resolve().parent != directory or target.is_symlink():
            raise ImportFailure('UNSAFE_STORAGE_PATH', '目标不属于导入暂存目录', 409)
        return target

    async def reanalyze(self, iid: str, request) -> dict:
        """Create a fresh draft from verified originals; keep the old review intact."""
        await self.open()
        key = 'reanalyze:' + request.request_id
        request_hash = digest(dict(source=iid, version=request.expected_version))
        async with self.lock:
            prior = await self.repo.by_key(key)
            if prior:
                if prior['request_hash'] != request_hash:
                    raise ImportFailure('VERSION_CONFLICT', '相同请求标识对应其他重新分析操作', 409)
                return self.public(prior)
            source = await self.repo.get(iid)
            if source['version'] != request.expected_version:
                raise ImportFailure('VERSION_CONFLICT', '任务已更新，请刷新', 409)
            if source['status'] in ACTIVE or source['status'] == 'succeeded' or source.get('cleanup_pending') or source.get('checkpoints_removed'):
                raise ImportFailure('REANALYZE_UNAVAILABLE', '仅保有原件的未发布、已停止批次可以重新分析', 409)
            originals = self.owned_directory('uploads', iid)
            new_id = 'imp_' + uuid.uuid4().hex
            folder = self.owned_directory('uploads', new_id)
            folder.mkdir()
            saved = False
            try:
                docs = []
                for doc in source['documents']:
                    original = originals / doc['document_id']
                    if original.resolve().parent != originals or not original.is_file():
                        raise ImportFailure('RESUME_UNAVAILABLE', '原件检查点缺失，需要重新上传', 409)
                    self.store.disk_budget(doc['bytes'])
                    did = 'doc_' + uuid.uuid4().hex
                    copy = folder / did
                    await asyncio.to_thread(shutil.copyfile, original, copy)
                    if await asyncio.to_thread(file_digest, copy) != doc['file_hash']:
                        raise ImportFailure('RESUME_UNAVAILABLE', '原件哈希不匹配，需要重新上传', 409)
                    item = {k: doc[k] for k in ('name', 'extension', 'file_hash', 'bytes')}
                    item.update(document_id=did, status='awaiting_configuration', existing_matches=[], verified=False)
                    if doc.get('configuration'):
                        item['configuration'] = {**doc['configuration'], 'document_id': did}
                    docs.append(item)
                batch = dict(import_id=new_id, idempotency_key=key, request_hash=request_hash,
                    description=source.get('description', ''), status='awaiting_configuration', version=1,
                    attempt=0, created_at=now(), documents=docs, reanalysis_of=iid,
                    preview_before_build=source.get('preview_before_build', False),
                    contract=CONTRACT, config_hash=digest(self.config), error=None, cancel_requested=False,
                    recoverable_until=(datetime.now(timezone.utc) + timedelta(days=self.config['recovery_retention_days'])).isoformat())
                self.record_configuration(batch)
                await self.repo.save(batch)
                saved = True
                log_event(logger, logging.INFO, 'knowledge_import_reanalysis_created', import_id=new_id, source_import_id=iid)
                return self.public(batch)
            except OSError as exc:
                raise ImportFailure('UPLOAD_FAILED', '复制原件失败，请检查磁盘空间和权限', 503) from exc
            finally:
                if not saved:
                    await asyncio.to_thread(shutil.rmtree, folder)

    async def clear_cache(self, iid: str, request) -> dict:
        """Remove unpublished scratch data, retaining a lightweight audit record."""
        await self.open()
        async with self.lock:
            batch = await self.repo.get(iid)
            if batch['status'] == 'cleared':
                return self.public(batch)
            if batch['version'] != request.expected_version:
                raise ImportFailure('VERSION_CONFLICT', '任务已更新，请刷新', 409)
            if batch['status'] in ACTIVE or batch['status'] == 'succeeded':
                raise ImportFailure('CACHE_CLEAR_UNAVAILABLE', '处理中的批次请先取消；已发布批次不能清理', 409)
            if (self.store.current() or {}).get('import_id') == iid:
                raise ImportFailure('CACHE_CLEAR_UNAVAILABLE', '当前已发布版本引用该批次，不能清理', 409)
            try:
                for path in (self.root / 'versions').glob('rev_*/manifest.json'):
                    manifest = json.loads(path.read_text(encoding='utf-8'))
                    if any(d['import_id'] == iid for d in manifest['documents'].values()):
                        raise ImportFailure('CACHE_CLEAR_UNAVAILABLE', '该批次被已发布知识版本引用，不能清理', 409)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ImportFailure('CACHE_CLEAR_UNAVAILABLE', '无法核验已发布版本引用，未执行清理', 409) from exc
            revisions = set(batch.get('previous_builds', []))
            if batch.get('revision'):
                revisions.add(batch['revision'])
            targets = [self.owned_directory('uploads', iid)] + [self.owned_directory('staging', revision) for revision in revisions]
            # Persist intent first: a crash or Windows file lock must not leave a
            # partially removed checkpoint resumable. The same action can retry.
            batch['cleanup_pending'] = True
            await self.repo.save(batch, batch['version'])
            try:
                for target in targets:
                    if target.exists():
                        await asyncio.to_thread(shutil.rmtree, target)
                await self.repo.clear_checkpoints(iid)
                for doc in batch['documents']:
                    for key in ('parsed', 'chunks', 'split_parents', 'content_matches', 'normalized_text_hash', 'chunk_packing'):
                        doc.pop(key, None)
                    doc.update(status='cleared', chunk_count=0, accepted_chunks=0, excluded_chunks=0, existing_matches=[], error=None)
                batch.update(status='cleared', checkpoints_removed=True, cleanup_pending=False, error=None)
                await self.repo.save(batch, batch['version'])
            except OSError as exc:
                raise ImportFailure('CACHE_CLEAR_FAILED', '部分缓存清理失败，请关闭占用文件的程序后重试清理', 503) from exc
            log_event(logger, logging.INFO, 'knowledge_import_cache_cleared', import_id=iid)
            return self.public(batch)

    def public(self, batch):
        return {k: v for k, v in batch.items() if k not in ('idempotency_key', 'request_hash', 'config_hash', 'processing_config', 'contract', 'documents')} | dict(
            documents=[{k: v for k, v in d.items() if k not in ('chunks', 'parsed', 'file_hash')} | dict(
                chunk_count=len(d['chunks']) if 'chunks' in d else d.get('chunk_count', 0),
                accepted_chunks=sum(not c['excluded'] for c in d.get('chunks',[])) if 'chunks' in d else d.get('accepted_chunks',0),
                excluded_chunks=sum(c['excluded'] for c in d.get('chunks',[])) if 'chunks' in d else d.get('excluded_chunks',0),
                issues=d.get('parsed', {}).get('issues', [])) for d in batch['documents']],
            review_summary=self.review_summary(batch),
            processing_compatible=self.processing_compatible(batch),
            **self.recovery(batch))

    def review_summary(self, batch: dict) -> dict | None:
        if any('chunks' not in d and d.get('chunk_count') for d in batch['documents']):
            return None  # History stubs are not enough to infer review counts.
        rows = [c for d in batch['documents'] if not d.get('excluded') for c in d.get('chunks', [])]
        return dict(total=len(rows), excluded=sum(bool(c['excluded']) for c in rows),
            accepted=sum(c['reviewed'] and not c['excluded'] for c in rows),
            needs_review=sum(bool(c.get('classified')) and not c['reviewed'] and not c['excluded'] for c in rows),
            awaiting_classification=sum(not c.get('classified') and not c['reviewed'] and not c['excluded'] for c in rows))

    async def detail(self, iid):
        await self.open()
        batch = await self.repo.get(iid)
        # Upload-time matches are historical hints, not reusable chunk caches.
        for doc in batch['documents']:
            doc['existing_matches'] = []
            if batch.get('checkpoints_removed') or batch.get('cleanup_pending'):
                continue
            for match in await self.repo.matches(doc['file_hash']):
                if match['import_id'] == iid:
                    continue
                prior = await self.repo.get(match['import_id'])
                doc['existing_matches'].append(dict(import_id=prior['import_id'], document_id=match['id'],
                    created_at=prior['created_at'], status=prior['status'], processing_compatible=self.processing_compatible(prior),
                    **self.recovery(prior)))
        result = self.public(batch)
        if result['can_resume']:
            for doc in batch['documents']:
                path = self.root / 'uploads' / iid / doc['document_id']
                try:
                    valid = await asyncio.to_thread(file_digest, path) == doc['file_hash']
                except OSError:
                    valid = False
                if not valid:
                    result.update(can_resume=False, requires_rebuild=True, resume_reason='原件检查点缺失或哈希损坏')
                    break
        return result

    async def history(self, limit=50, cursor='', status=None):
        await self.open()
        batches = await self.repo.history(limit + 1, cursor, status)
        return dict(items=[self.public(b) for b in batches[:limit]], next_cursor=batches[limit - 1]['import_id'] if len(batches) > limit else None)

    async def chunks(self, iid, offset=0, limit=50, problems=False, chunk_id=None, document_id=None, category=None, side=None, q='', include_content=False, review_state=None):
        await self.open()
        batch = await self.repo.get(iid)
        rows = [{**c, 'document_id': d['document_id'], 'name': d['name']} for d in batch['documents'] for c in d.get('chunks', [])
            if (not problems or (c.get('classified') and not c['reviewed'] and not c['excluded'] and not d.get('excluded')))
            and (not review_state or self.chunk_review_state(c) == review_state)
            and (not chunk_id or c['chunk_id'] == chunk_id)
            and (not document_id or d['document_id'] == document_id) and (not category or c['category'] == category)
            and (not side or c['side'] == side)
            and (not q or q.casefold() in (d['name'] + c['content'] + c['reason'] + json.dumps(c['location'],ensure_ascii=False)).casefold())]
        items = []
        for row in rows[offset:offset + limit]:
            item = {k:v for k,v in row.items() if k != 'content'}
            item.update(summary=row['content'][:500], content_characters=len(row['content']),
                summary_truncated=len(row['content']) > 500, review_state=self.chunk_review_state(row))
            if include_content or chunk_id:
                item['content'] = row['content']
            items.append(item)
        return dict(version=batch['version'], total=len(rows), review_summary=self.review_summary(batch), items=items)

    @staticmethod
    def chunk_review_state(chunk: dict) -> str:
        if chunk['excluded']:
            return 'excluded'
        if chunk['reviewed']:
            return 'accepted'
        return 'needs_review' if chunk.get('classified') else 'awaiting_classification'

    async def command(self, iid, action, request):
        await self.open()
        async with self.lock:
            batch = await self.repo.get(iid)
            if batch.get('cleanup_pending') or batch.get('checkpoints_removed'):
                raise ImportFailure('RESUME_UNAVAILABLE', '导入资料已清理或正在清理，请重新上传', 409)
            if action in ('retry', 'cancel') and batch['status'] in ('succeeded', 'publishing'):
                return self.public(batch)
            if action == 'retry' and batch['status'] in ACTIVE:
                return self.public(batch)
            if action == 'start' and batch.get('start_hash'):
                if batch['start_hash'] == digest(request.model_dump(exclude={'expected_version'})):
                    return self.public(batch)
                raise ImportFailure('VERSION_CONFLICT', '已启动任务不能变更设置', 409)
            if batch['version'] != request.expected_version:
                raise ImportFailure('VERSION_CONFLICT', '任务已更新，请刷新', 409)
            if action in ('start', 'continue', 'retry', 'rebuild'):
                queued = [b for b in await self.repo.history(limit=100000) if b['status'] in ACTIVE]
                if len(queued) >= self.config['queue_depth']:
                    raise ImportFailure('IMPORT_QUEUE_FULL', '导入队列已满，上传仍保留', 429)
            if action == 'start':
                if batch['status'] != 'awaiting_configuration':
                    raise ImportFailure('VERSION_CONFLICT', '当前状态不能开始', 409)
                configs = {d.document_id: d.model_dump() for d in request.documents}
                if len(configs) != len(request.documents) or set(configs) != {d['document_id'] for d in batch['documents']}:
                    raise ImportFailure('INVALID_CONFIGURATION', '必须且只能配置本批次全部文件')
                for doc in batch['documents']:
                    doc['configuration'] = configs[doc['document_id']]
                    # Same bytes with a new classification must never silently
                    # replace a published source. A fresh same-class occurrence
                    # remains valid and keeps its independent location.
                    for match in await self.repo.matches(doc['file_hash']):
                        prior = await self.repo.get(match['import_id'])
                        if prior['status'] != 'succeeded':
                            continue
                        previous = next(d for d in prior['documents'] if d['document_id'] == match['id'])
                        old_cfg = {k:v for k,v in previous.get('configuration', {}).items() if k != 'document_id'}
                        new_cfg = {k:v for k,v in doc['configuration'].items() if k != 'document_id'}
                        if old_cfg != new_cfg:
                            raise ImportFailure('PUBLISHED_CLASSIFICATION_CONFLICT', '相同文件已按其他分类发布；需从有效文档清单重新构建，不能原地覆盖', 409)
                batch['preview_before_build'] = request.preview_before_build
                batch['start_hash'] = digest(request.model_dump(exclude={'expected_version'}))
                self.record_configuration(batch)
                batch['status'] = 'queued'
            elif action == 'edit':
                if batch['status'] not in ('needs_review', 'failed') or batch.get('revision'):
                    raise ImportFailure('VERSION_CONFLICT', '仅待复核草稿可以修改', 409)
                rows = {c['chunk_id']: c for d in batch['documents'] for c in d.get('chunks', [])}
                if len({e.chunk_id for e in request.edits}) != len(request.edits):
                    raise ImportFailure('INVALID_CONFIGURATION', '编辑中存在重复块')
                for edit in request.edits:
                    if edit.chunk_id not in rows or (not edit.excluded and (edit.category is None or edit.side is None)):
                        raise ImportFailure('INVALID_CONFIGURATION', '块不存在或分类不完整')
                    rows[edit.chunk_id].update(category=edit.category, side=edit.side or rows[edit.chunk_id]['side'],
                        excluded=edit.excluded, reviewed=True, reason='人工复核')
                    for key in ('category_score', 'side_score'):
                        rows[edit.chunk_id].pop(key, None)
                    rows[edit.chunk_id]['classification_evidence'] = {'mode': 'manual'}
                for doc in batch['documents']:
                    if doc.get('chunks') and all(c['reviewed'] or c['excluded'] for c in doc['chunks']):
                        doc['error'] = None
                        doc['status'] = 'prepared'
                batch['status'] = 'failed' if any(d.get('error') for d in batch['documents']) else 'needs_review'
            elif action == 'continue':
                if batch['status'] not in ('needs_review', 'failed') or batch.get('revision'):
                    raise ImportFailure('VERSION_CONFLICT', '当前状态不能确认', 409)
                if set(request.excluded_documents + request.accept_partial_documents) - {d['document_id'] for d in batch['documents']}:
                    raise ImportFailure('INVALID_CONFIGURATION', '排除或接受范围包含其他批次文件')
                for doc in batch['documents']:
                    if doc['document_id'] in request.excluded_documents:
                        doc['excluded'] = True
                        continue
                    if doc.get('error') or not doc.get('chunks'):
                        raise ImportFailure('UNRESOLVED_DOCUMENT', '仍有文件未处理完成')
                    if any(i.get('requires_acceptance') for i in doc['parsed']['issues']) and doc['document_id'] not in request.accept_partial_documents:
                        raise ImportFailure('PARTIAL_TEXT_EXTRACTION', '须明确接受仅导入可提取页面')
                    for chunk in doc['chunks']:
                        if not chunk['excluded'] and (not chunk['reviewed'] or chunk['category'] is None):
                            raise ImportFailure('UNRESOLVED_CLASSIFICATION', '请修正或明确排除问题块')
                if not any(not d.get('excluded') and any(not c['excluded'] for c in d.get('chunks', [])) for d in batch['documents']):
                    raise ImportFailure('NO_EXTRACTABLE_TEXT', '不能发布全部排除的空批次')
                batch['status'] = 'ready_to_build'
            elif action in ('retry', 'rebuild'):
                if batch['status'] not in ('failed', 'cancelled'):
                    raise ImportFailure('VERSION_CONFLICT', '当前状态无需恢复', 409)
                recovery = self.recovery(batch)
                allowed_rebuild = action == 'rebuild' and recovery['resume_reason'] == '期间已有新版本发布，需要基于最新版本重新构建'
                if not recovery['can_resume'] and not allowed_rebuild:
                    raise ImportFailure('RESUME_UNAVAILABLE', recovery['resume_reason'] or '无法恢复', 409)
                for doc in batch['documents']:
                    path = self.root / 'uploads' / iid / doc['document_id']
                    if await asyncio.to_thread(file_digest, path) != doc['file_hash']:
                        raise ImportFailure('RESUME_UNAVAILABLE', '原件哈希不匹配', 409)
                if action == 'rebuild':
                    if not allowed_rebuild or not batch.get('frozen_chunks_hash'):
                        raise ImportFailure('RESUME_UNAVAILABLE', '该任务不具备可复用的冻结块重建检查点', 409)
                    batch.setdefault('previous_builds', []).append(batch['revision'])
                    batch['revision'] = 'rev_' + uuid.uuid4().hex
                    batch['rebuild_notice'] = '使用最新发布版本重放索引；复用原解析、分类和冻结块'
                else:
                    # A failed pointer switch may leave an immutable candidate.
                    # Re-embed a copy under a new revision instead of editing it.
                    candidate = self.root / 'versions' / batch.get('revision', '') / 'manifest.json'
                    if batch.get('revision') and candidate.is_file():
                        manifest = json.loads(candidate.read_text(encoding='utf-8'))
                        recorded = manifest.get('localization', {}).get('embedding_settings') or manifest.get('index_model_settings')
                        expected = self.config.get('index_model_settings')
                        if expected and not same_embedding_space(recorded, expected):
                            revision = 'rev_' + uuid.uuid4().hex
                            work = self.owned_directory('staging', revision)
                            self.store.disk_budget(sum(p.stat().st_size for p in candidate.parent.rglob('*') if p.is_file()) * 2)
                            await asyncio.to_thread(shutil.copytree, candidate.parent, work)
                            manifest['revision'] = revision
                            atomic_json(work / 'manifest.json', manifest)
                            batch.setdefault('previous_builds', []).append(batch['revision'])
                            batch['revision'] = revision
                batch['cancel_requested'] = False
                batch['status'] = 'ready_to_build' if batch.get('revision') else 'queued'
                batch['error'] = None
            elif action == 'cancel':
                batch['cancel_requested'] = True
                if batch['status'] not in ACTIVE or batch['status'] in ('queued', 'ready_to_build'):
                    batch['status'] = 'cancelled'
            else:
                raise ImportFailure('INVALID_COMMAND', '未知导入操作')
            await self.repo.save(batch, batch['version'])
            self.wakeup.set()
            return self.public(batch)

    async def _stage(self, iid, status):
        async with self.lock:
            batch = await self.repo.get(iid)
            if batch['cancel_requested'] and batch['status'] != 'publishing':
                raise ImportFailure('IMPORT_CANCELLED', '导入已取消，发布版本保持不变')
            batch['status'] = status
            if status == 'publishing':
                batch['publication_prepared'] = True
                batch['validated_frozen_hash'] = batch.get('frozen_chunks_hash')
            await self.repo.save(batch, batch['version'])
        log_event(logger, logging.INFO, 'knowledge_import_stage',
            import_id=iid, attempt=batch['attempt'], stage=status, version=batch['version'])
        return batch

    async def _run(self):
        try:
            while not self.closing:
                self.wakeup.clear()
                batches = await self.repo.history(limit=100000)
                pending = next((b for b in batches if b['status'] in ('queued', 'ready_to_build')), None)
                if pending:
                    await self._execute(pending['import_id'])
                else:
                    await self.wakeup.wait()
        except Exception:
            log_event(logger, logging.ERROR, 'knowledge_import_worker_failed', exc_info=True)
            raise

    async def _save_document(self, iid, document):
        async with self.lock:
            batch = await self.repo.get(iid)
            batch['documents'] = [document if d['document_id'] == document['document_id'] else d for d in batch['documents']]
            await self.repo.save(batch, batch['version'])

    async def _execute(self, iid):
        started = time.monotonic()
        document_id = chunk_id = None
        stage = 'queued'
        with bind_log_context(import_id=iid):
            try:
                batch = await self.repo.get(iid)
                batch['attempt'] += 1
                batch.pop('build_metrics', None)
                await self.repo.save(batch, batch['version'])
                log_event(logger, logging.INFO, 'knowledge_import_started',
                    import_id=iid, attempt=batch['attempt'], stage=batch['status'])
                if batch['status'] == 'queued':
                    for doc in batch['documents']:
                        document_id, chunk_id = doc['document_id'], None
                        document_started = time.monotonic()
                        pending_classification = {}
                        classifier = self.classifier
                        semantic_unavailable = False
                        try:
                            stage = 'parsing'
                            await self._stage(iid, 'parsing')
                            if not doc.get('parsed'):
                                doc['parsed'] = await self._cancellable(iid, self.parser(self.root / 'uploads' / iid / doc['document_id'], doc['extension'], self.config))
                                doc['normalized_text_hash'] = digest(' '.join(' '.join(b['content'] for b in doc['parsed']['blocks']).split()))
                                doc['content_matches'] = await self.repo.text_matches(doc['normalized_text_hash'],doc['document_id'])
                                if doc['parsed'].get('discarded'):
                                    log_event(logger, logging.INFO, 'knowledge_import_content_filtered',
                                        import_id=iid, document_id=document_id, count=len(doc['parsed']['discarded']))
                                await self._save_document(iid, doc)
                            stage = 'chunking'
                            await self._stage(iid, 'chunking')
                            if not doc.get('chunks'):
                                doc['chunks'] = await asyncio.to_thread(prepare_chunks, doc['parsed'], doc['document_id'], self.config)
                                await self._save_document(iid, doc)
                            stage = 'classifying'
                            await self._stage(iid, 'classifying')
                            if (self.classifier is classify_chunk
                                    and self.config.get('classification_semantic', {}).get('enabled')
                                    and doc['configuration']['classification_mode'] == 'auto'
                                    and any(not c['reviewed'] and not c.get('classified') for c in doc['chunks'])):
                                try:
                                    embedding = self.embedding_provider()
                                    cache = ImportEmbeddingCache(self.root / 'uploads' / iid / 'embedding_cache',
                                        self.config['index_model_settings'], embedding,
                                        timeout=self.config['classification_semantic']['timeout'])
                                    prototypes = ImportEmbeddingCache(self.root / 'classification_prototypes',
                                        self.config['index_model_settings'], embedding,
                                        timeout=self.config['classification_semantic']['timeout'])
                                    classifier = HybridKnowledgeClassifier(self.config, cache, prototypes)
                                    async with self.lock:
                                        latest = await self.repo.get(iid)
                                        latest['classification_embedding_settings'] = dict(self.config['index_model_settings'])
                                        await self.repo.save(latest, latest['version'])
                                    await self._cancellable(iid, classifier.prepare(doc['chunks']))
                                    semantic_unavailable = classifier.degraded
                                except Exception:
                                    classifier = self.classifier
                                    semantic_unavailable = True
                                if semantic_unavailable:
                                    log_event(logger, logging.WARNING, 'knowledge_import_classification_degraded',
                                        import_id=iid, document_id=document_id, stage=stage,
                                        error_code='CLASSIFICATION_EMBEDDING_UNAVAILABLE')
                            index = 0
                            while index < len(doc['chunks']):
                                chunk = doc['chunks'][index]
                                index += 1
                                if chunk['reviewed'] or chunk.get('classified'):
                                    continue
                                chunk_id = chunk['chunk_id']
                                cfg = doc['configuration']
                                if cfg['classification_mode'] == 'manual':
                                    chunk.update(category=cfg['category'], side=cfg['side'], reviewed=True, reason='应用指定分类')
                                else:
                                    # Only a bounded look-ahead runs concurrently;
                                    # results and split decisions commit in source order.
                                    for candidate in doc['chunks'][index - 1:]:
                                        if len(pending_classification) >= self.config['classification_concurrency']:
                                            break
                                        cid = candidate['chunk_id']
                                        if cid not in pending_classification and not candidate['reviewed'] and not candidate.get('classified'):
                                            pending_classification[cid] = asyncio.create_task(self._cancellable(iid,
                                                classifier({**candidate,'source_description':batch.get('description','')},self.config)))
                                    result = await pending_classification.pop(chunk['chunk_id'])
                                    if semantic_unavailable and not result.get('classification_evidence'):
                                        result['classification_evidence'] = {'mode': 'rules_fallback'}
                                        result['reason'] += '；向量服务不可用，降级规则分类'
                                    offsets = result.get('split_offsets', [])
                                    invalid_split = bool(offsets) and not valid_split_offsets(chunk['content'], offsets)
                                    if offsets and not invalid_split and chunk.get('split_depth', 0) < 2 and not chunk['location'].get('repeated_header'):
                                        bounds = [0] + offsets + [len(chunk['content'])]
                                        children = []
                                        for part, (start, end) in enumerate(zip(bounds, bounds[1:])):
                                            body = chunk['content'][start:end]
                                            if not body.strip():
                                                continue
                                            children.append({**chunk, 'chunk_id': chunk['chunk_id'] + f'-s{part}', 'content': body,
                                                'content_hash': digest(body), 'parent_chunk_id': chunk['chunk_id'],
                                                'split_depth': chunk.get('split_depth', 0) + 1,
                                                'location': slice_location(chunk['location'], start, end)})
                                        if len(children) > 1:
                                            doc.setdefault('split_parents', []).append(chunk)
                                            doc['chunks'][index - 1:index] = children
                                            if len(doc['chunks']) > self.config['max_chunks']:
                                                raise ImportFailure('DOCUMENT_LIMIT_EXCEEDED', '细分后块数超限')
                                            index -= 1
                                            await self._save_document(iid, doc)
                                            continue
                                    # Hybrid results already apply independent thresholds. Legacy
                                    # injected/old classifiers retain their shared confidence contract.
                                    low_confidence = (not result.get('classification_evidence')
                                        and result['confidence'] < self.config['classification_threshold'])
                                    defaults = []
                                    category, side = result['category'], result['side']
                                    if category is None or low_confidence:
                                        category = cfg['category']
                                        defaults.append('category')
                                    if side == 'unknown' or low_confidence:
                                        side = cfg['side']
                                        defaults.append('side')
                                    reason = result['reason']
                                    if defaults:
                                        reason += '；使用文件缺省值：' + '，'.join(f'{field}={cfg[field]}' for field in defaults)
                                    chunk.update(category=category, side=side, reason=reason, defaulted_fields=defaults,
                                        reviewed=not bool(offsets))
                                    for key in ('category_score', 'side_score', 'classification_evidence'):
                                        if key in result:
                                            chunk[key] = result[key]
                                    if invalid_split:
                                        # Suggestions are advisory. Never guess a boundary,
                                        # discard text, or auto-approve a potentially mixed chunk.
                                        chunk.update(category=cfg['category'], side=cfg['side'], reviewed=False,
                                            defaulted_fields=['category', 'side'],
                                            reason='分类细分位置无效，已保留完整原文；请人工确认类别、阵营或排除此块')
                                        log_event(logger, logging.WARNING, 'knowledge_import_split_rejected',
                                            import_id=iid, document_id=document_id, chunk_id=chunk_id,
                                            attempt=batch['attempt'], stage=stage, error_code='CLASSIFICATION_SPLIT_INVALID',
                                            chunk_characters=len(chunk['content']),
                                            split_offsets=[n for n in offsets[:8] if type(n) is int] if isinstance(offsets, list) else [],
                                            duration_ms=round((time.monotonic() - document_started) * 1000))
                                    elif result.get('split_offsets'):
                                        chunk['reason'] = '多主题需要人工复核：' + result['reason']
                                chunk['classified'] = True
                                async with self.lock:
                                    await self.repo.save_chunk(iid, chunk)
                            packing = (batch.get('processing_config') or {}).get('chunk_packing')
                            if (packing and packing.get('enabled')
                                    and (batch.get('processing_config') or {}).get('chunker_version') != 'final-structure-v3'
                                    and doc['extension'] in ('.md', '.markdown')
                                    and not doc.get('chunk_packing', {}).get('completed')
                                    and not batch.get('revision') and not batch.get('frozen_chunks_hash')):
                                packing_started = time.monotonic()
                                doc['chunks'], doc['chunk_packing'] = await asyncio.to_thread(
                                    pack_classified_chunks, doc['chunks'], packing)
                                doc['chunk_packing']['duration_ms'] = round((time.monotonic() - packing_started) * 1000)
                            doc['status'], doc['error'] = 'prepared', None
                        except ImportFailure as exc:
                            if exc.code == 'IMPORT_CANCELLED':
                                raise
                            log_event(logger, logging.ERROR, 'knowledge_import_document_failed', exc_info=True,
                                import_id=iid, document_id=document_id, chunk_id=chunk_id,
                                attempt=batch['attempt'], stage=stage, error_code=exc.code,
                                duration_ms=round((time.monotonic() - document_started) * 1000))
                            doc['status'], doc['error'] = 'failed', dict(code=exc.code, message=exc.message)
                        finally:
                            for task in pending_classification.values():
                                task.cancel()
                            if pending_classification:
                                await asyncio.gather(*pending_classification.values(),return_exceptions=True)
                        await self._save_document(iid, doc)
                        if doc.get('chunk_packing'):
                            log_event(logger, logging.INFO, 'knowledge_import_chunk_packing',
                                import_id=iid, document_id=doc['document_id'], **doc['chunk_packing'])
                    batch = await self.repo.get(iid)
                    document_id = chunk_id = None
                    if any(d.get('error') for d in batch['documents']):
                        raise ImportFailure('DOCUMENT_PROCESSING_FAILED', '部分文件处理失败，已保存其他文件进度，可重试', 503)
                    if sum(d['parsed']['characters'] for d in batch['documents']) > self.config['max_batch_characters'] or sum(len(d['parsed']['pages']) for d in batch['documents']) > self.config['max_batch_pages'] or sum(len(d['chunks']) for d in batch['documents']) > self.config['max_batch_chunks']:
                        raise ImportFailure('DOCUMENT_LIMIT_EXCEEDED', '批次提取量或块数超限')
                    if batch['preview_before_build'] or any(not c['reviewed'] for d in batch['documents'] for c in d['chunks']) or any(i.get('requires_acceptance') for d in batch['documents'] for i in d['parsed']['issues']):
                        await self._stage(iid, 'needs_review')
                        log_event(logger, logging.INFO, 'knowledge_import_needs_review',
                            import_id=iid, attempt=batch['attempt'],
                            unresolved_chunks=sum(not c['reviewed'] for d in batch['documents'] for c in d['chunks']),
                            duration_ms=round((time.monotonic() - started) * 1000))
                        return
                document_id = chunk_id = None
                stage = 'building'
                batch = await self._stage(iid, 'building')
                frozen_hash = digest([{k:d.get(k) for k in ('document_id','configuration','chunks','excluded')} for d in batch['documents']])
                if batch.get('frozen_chunks_hash') and batch['frozen_chunks_hash'] != frozen_hash:
                    raise ImportFailure('CHUNK_SET_MISMATCH', '持久化冻结块集已变化，禁止重新切分恢复', 409)
                batch['frozen_chunks_hash'] = frozen_hash
                if not batch.get('revision'):
                    batch['revision'] = 'rev_' + uuid.uuid4().hex
                await self.repo.save(batch, batch['version'])
                try:
                    await self.store.build(batch, lambda stage: self._stage(iid, stage))
                finally:
                    if batch.get('build_metrics'):
                        async with self.lock:
                            latest = await self.repo.get(iid)
                            latest['build_metrics'] = batch['build_metrics']
                            await self.repo.save(latest, latest['version'])
                await self._stage(iid, 'succeeded')
                log_event(logger, logging.INFO, 'knowledge_import_completed',
                    import_id=iid, attempt=batch['attempt'], revision=batch['revision'],
                    duration_ms=round((time.monotonic() - started) * 1000))
            except (Exception, asyncio.CancelledError) as exc:
                async with self.lock:
                    batch = await self.repo.get(iid)
                    failed_stage = batch['status']
                    pointer = self.store.current()
                    if pointer and pointer['import_id'] == iid:
                        batch['status'], batch['error'] = 'succeeded', None
                    else:
                        batch['status'] = 'cancelled' if batch['cancel_requested'] else 'failed'
                        batch['error'] = dict(code=getattr(exc, 'code', 'IMPORT_INTERRUPTED'), message=getattr(exc, 'message', '执行中断，检查点已保留'))
                        if isinstance(exc, OSError):
                            batch['error'] = dict(code='INSUFFICIENT_DISK_SPACE' if exc.errno == 28 or getattr(exc, 'winerror', None) == 112 else 'STORAGE_WRITE_FAILED', message='工作副本写入失败，请检查磁盘空间和存储权限')
                    cancelled = batch['status'] == 'cancelled'
                    reconciled = batch['status'] == 'succeeded'
                    if cancelled:
                        level, event = logging.INFO, 'knowledge_import_cancelled'
                    elif reconciled:
                        level, event = logging.WARNING, 'knowledge_import_publication_reconciled'
                    else:
                        level, event = logging.ERROR, 'knowledge_import_failed'
                    log_event(logger, level, event,
                        exc_info=not cancelled, import_id=iid, document_id=document_id, chunk_id=chunk_id,
                        attempt=batch['attempt'], stage=failed_stage,
                        error_code=(batch['error'] or {}).get('code'),
                        duration_ms=round((time.monotonic() - started) * 1000))
                    await self.repo.save(batch, batch['version'])
                if isinstance(exc, asyncio.CancelledError):
                    raise

    async def _cancellable(self, iid, operation):
        task = asyncio.create_task(operation)
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=0.25)
                if not done and (await self.repo.get(iid))['cancel_requested']:
                    raise ImportFailure('IMPORT_CANCELLED', '导入已取消，检查点已保留')
            return await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


def file_digest(path):
    hasher = hashlib.sha256()
    with path.open('rb') as stream:
        while data := stream.read(1024 * 1024):
            hasher.update(data)
    return hasher.hexdigest()
