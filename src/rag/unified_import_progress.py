"""Durable chunk checkpoints around the pinned native extraction pipeline."""
import asyncio
import copy
import json
import logging
import os
from pathlib import Path

from lightrag.operate import _rebuild_from_extraction_result, extract_entities
from lightrag.utils import (compute_args_hash, generate_cache_key,
    serialize_llm_cache_identity, _serialize_cache_variant, TokenLimitTruncationTally)
from utils.logger import get_logger, log_event
from rag.unified_import_logging import DocumentExtractionProgress, native_chunk_log_scope

logger = get_logger(__name__)


# This exact predecessor uses the same frozen chunks and native extraction
# contract. Only its recovery scheduling changed; historical snapshots stay put.
LEGACY_NATIVE_ADAPTER_HASH = 'adb835f87f863cc346201f815a062406034224162b18caa3d627303a0bf4ebb8'
# Exact chunk-checkpoint implementation before the presentation-only fix.
LEGACY_CHUNK_ADAPTER_HASH = '5896299fafe5f324edd75c670bdcafcfeb1eef2c74f32b7e0bab1de4a3cdc17e'
LEGACY_MODEL_CONFIG_ADAPTER_HASH = 'd33ccefded8c505228eacb5de9bed90a559acd23aba7bc9194e88a13147fbe33'
# Removing the application-only 1000-token admission cap does not change
# extraction or existing frozen chunks; retain their exact checkpoint identity.
LEGACY_TOKEN_CAP_ADAPTER_HASH = '45bce6c0aebf5095fca733b9aaff7a564598b43ec1d01b5f60de0731267bca22'
COMPATIBLE_NATIVE_ADAPTER_HASHES = {LEGACY_NATIVE_ADAPTER_HASH, LEGACY_CHUNK_ADAPTER_HASH,
    LEGACY_MODEL_CONFIG_ADAPTER_HASH, LEGACY_TOKEN_CAP_ADAPTER_HASH}
CHUNK_FIELDS = ('content', 'tokens', 'full_doc_id', 'chunk_order_index',
    'file_path', 'category', 'side', 'location')


class CacheOnlyMiss(Exception):
    pass


class CacheReader:
    """Track exact native cache keys while replaying without a model provider."""
    def __init__(self, storage, aliases=None):
        self.storage, self.keys = storage, []
        self.aliases = aliases or {}

    def __getattr__(self, name):
        return getattr(self.storage, name)

    async def get_by_id(self, key):
        row = await self.storage.get_by_id(key)
        if not row and key in self.aliases:
            key = self.aliases[key]
            row = await self.storage.get_by_id(key)
        if row and row.get('cache_type') == 'extract' and key not in self.keys:
            self.keys.append(key)
        return row


class NativeChunkProgress:
    def __init__(self, owner):
        self.owner = owner
        self.directory = owner.directory / 'scenario_chunk_progress'
        self.protected_text = set()
        self.protected_vectors = set()
        self.legacy_checked = set()
        self.prior_chunks = set()
        self.cache_records = None

    def fingerprint(self, chunk: dict) -> str:
        from rag.unified_lightrag_adapter import digest
        return digest({key: chunk.get(key) for key in CHUNK_FIELDS})

    def path(self, chunk_id: str) -> Path:
        from rag.unified_lightrag_adapter import digest
        # Keep filenames short enough for Windows workspace paths. The full
        # identity and fingerprint inside each row also guard hash collisions.
        return self.directory / (digest(chunk_id)[:32] + '.json')

    def read(self, chunk_id: str, chunk: dict):
        from rag.unified_lightrag_adapter import ImportFailure, digest
        path = self.path(chunk_id)
        if not path.exists():
            return None
        try:
            row = json.loads(path.read_text(encoding='utf-8'))
            if (row['version'] != 1 or row['chunk_id'] != chunk_id
                    or row['fingerprint'] != self.fingerprint(chunk)
                    or row['result_hash'] != digest(row['result'])):
                raise ValueError('checkpoint identity')
            nodes, edges = row['result']
            return nodes, {tuple(key): values for key, values in edges}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ImportFailure('CHUNK_SET_MISMATCH', '原生块抽取检查点损坏，已保留工作副本', 409) from exc

    def write(self, chunk_id: str, chunk: dict, result, *, recovered: bool = False) -> None:
        from rag.unified_lightrag_adapter import digest
        nodes, edges = result
        payload = [nodes, [[list(key), values] for key, values in edges.items()]]
        row = dict(version=1, chunk_id=chunk_id, fingerprint=self.fingerprint(chunk),
            result=payload, result_hash=digest(payload),
            model=None if recovered else self.owner.rag.llm_model_name,
            source='native_cache' if recovered else 'native_extraction')
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.path(chunk_id)
        # One writer owns the workspace and each chunk has one extraction task.
        temporary = path.with_suffix('.tmp')
        try:
            with temporary.open('w', encoding='utf-8') as stream:
                json.dump(row, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    async def legacy_result(self, chunk_id: str, chunk: dict):
        """Recover only linked, completed native extractions, never bare caches.

        Native extract_entities links llm_cache_list only after initial/gleaning
        and parsing finish. A naked initial response may belong to a failed
        gleaning call and is deliberately not treated as a completed chunk.
        """
        if chunk_id in self.legacy_checked:
            return None
        self.legacy_checked.add(chunk_id)
        rag = self.owner.rag
        row = await rag.text_chunks.get_by_id(chunk_id)
        if not row or self.fingerprint(row) != self.fingerprint(chunk):
            return await self.cache_only_result(chunk_id, chunk)
        keys = row.get('llm_cache_list', [])
        expected = 1 + int(rag.entity_extract_max_gleaning > 0)
        if len(keys) < expected:
            return await self.cache_only_result(chunk_id, chunk)
        records = await rag.llm_response_cache.get_by_ids(keys)
        if any(not item or item.get('cache_type') != 'extract'
                or not isinstance(item.get('return'), str) for item in records):
            return None
        nodes, edges = {}, {}
        # References are in native initial/gleaning order, not timestamp order.
        for item in records:
            result = await _rebuild_from_extraction_result(rag.text_chunks,
                item['return'], chunk_id, item.get('create_time', 0), chunk_data=row)
            for target, incoming in zip((nodes, edges), result):
                for key, values in incoming.items():
                    if values and (key not in target or not target[key]
                            or len(values[0].get('description', '') or '')
                            > len(target[key][0].get('description', '') or '')):
                        target[key] = values
        result = nodes, edges
        self.write(chunk_id, chunk, result, recovered=True)
        self.owner.metrics['legacy_extraction_reused'] += 1
        return result

    async def cache_only_result(self, chunk_id: str, chunk: dict):
        """Recover caches whose links were deleted by the former retry purge.

        Native extraction builds and validates its own prompt/history cache
        keys. Both initial and any required gleaning must match exact native
        prompts/history; a miss never calls the real provider or marks completion.
        """
        if chunk_id not in self.prior_chunks:
            return None
        rag = self.owner.rag
        async def cache_miss(*args, **kwargs):
            raise CacheOnlyMiss('incomplete native extraction cache')
        for model in [*self.owner.checkpoint_model_names, None]:
            config = rag._build_global_config()
            config['role_llm_funcs'] = {**config['role_llm_funcs'], 'extract': cache_miss}
            config['llm_cache_identities'] = copy.deepcopy(config['llm_cache_identities'])
            if model is not None:
                config['llm_cache_identities']['extract']['model'] = model
            aliases = self.cache_aliases(chunk_id, config) if model is None else None
            reader = CacheReader(rag.llm_response_cache, aliases)
            try:
                with native_chunk_log_scope():
                    result = (await extract_entities({chunk_id: chunk}, config,
                        llm_response_cache=reader, text_chunks_storage=None))[0]
            except CacheOnlyMiss:
                continue
            # Restore exact references for native provenance rebuild/deletion.
            row = {key: chunk.get(key) for key in CHUNK_FIELDS}
            row['llm_cache_list'] = reader.keys
            await rag.text_chunks.upsert({chunk_id: row})
            self.protected_text.add(chunk_id)
            self.write(chunk_id, chunk, result, recovered=True)
            self.owner.metrics['legacy_extraction_reused'] += 1
            return result
        return None

    def cache_aliases(self, chunk_id: str, config: dict) -> dict:
        """A read-only view of prior responses, restricted to this occurrence.

        Old attempts did not record all intervening model names. For these
        orphans only, exact native prompt+history lookups can read their original
        cache rows irrespective of the old model name. No raw cache key/model
        identity is changed and no response is written under a new identity.
        """
        if self.cache_records is None:
            path = self.owner.directory / 'kv_store_llm_response_cache.json'
            self.cache_records = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        response_format = {'type': 'json_object'} if config.get('entity_extraction_use_json') else None
        identity = serialize_llm_cache_identity(config['llm_cache_identities']['extract'])
        aliases = {}
        for key, row in self.cache_records.items():
            if (row.get('chunk_id') != chunk_id or row.get('cache_type') != 'extract'
                    or not isinstance(row.get('original_prompt'), str)
                    or not isinstance(row.get('return'), str)):
                continue
            hashed = compute_args_hash(row['original_prompt'], '\n<response_format>\n',
                _serialize_cache_variant(response_format), '\n<llm_identity>\n', identity)
            aliases[generate_cache_key('default', 'extract', hashed)] = key
        return aliases

    async def prepare_resume(self, doc_id: str, status_doc) -> None:
        """Verify immutable rows before native stale-KG purge can remove them."""
        from rag.unified_lightrag_adapter import ImportFailure
        rag = self.owner.rag
        doc = self.owner.manifest['documents'][doc_id]
        expected = {c['chunk_id']: {**c, 'full_doc_id': doc_id, 'file_path': doc_id,
            'tokens': len(rag.tokenizer.encode(c['content'])), 'chunk_order_index': index}
            for index, c in enumerate(doc['chunks'])}
        if not set(status_doc.chunks_list or []).issubset(expected):
            raise ImportFailure('CHUNK_SET_MISMATCH', '原生块映射与冻结清单不一致', 409)
        self.prior_chunks.update(status_doc.chunks_list or [])
        text_rows = await rag.text_chunks.get_by_ids(list(expected))
        vector_rows = await rag.chunks_vdb.get_by_ids(list(expected))
        for (cid, chunk), text, vector in zip(expected.items(), text_rows, vector_rows):
            if text:
                if self.fingerprint(text) != self.fingerprint(chunk):
                    raise ImportFailure('CHUNK_SET_MISMATCH', '原生文本块与冻结清单不一致', 409)
                self.protected_text.add(cid)
            if self.read(cid, chunk) is None:
                await self.legacy_result(cid, chunk)
            if vector and all(vector.get(k) == chunk.get(k) for k in rag.chunks_vdb.meta_fields):
                self.protected_vectors.add(cid)

    def install_storage_guards(self) -> None:
        """Keep native storage APIs; submit only absent frozen rows."""
        rag = self.owner.rag
        vector_upsert = rag.chunks_vdb.upsert
        text_upsert = rag.text_chunks.upsert
        vector_delete = rag.chunks_vdb.delete
        text_delete = rag.text_chunks.delete

        async def delete_vectors(ids):
            pending = [cid for cid in ids if not self.owner.context.get() or cid not in self.protected_vectors]
            if pending:
                await vector_delete(pending)

        async def delete_texts(ids):
            pending = [cid for cid in ids if not self.owner.context.get() or cid not in self.protected_text]
            if pending:
                await text_delete(pending)

        async def vectors(data):
            rows = await rag.chunks_vdb.get_by_ids(list(data))
            by_id = {row.get('id', row.get('__id__')): row for row in rows if row}
            pending = {}
            for cid, chunk in data.items():
                existing = by_id.get(cid)
                if existing and all(existing.get(k) == chunk.get(k) for k in rag.chunks_vdb.meta_fields):
                    self.owner.metrics['chunk_vectors_reused'] += 1
                else:
                    pending[cid] = chunk
            if pending:
                self.owner.metrics['chunk_vectors_submitted'] += len(pending)
                await vector_upsert(pending)

        async def texts(data):
            rows = await rag.text_chunks.get_by_ids(list(data))
            pending = {}
            for (cid, chunk), existing in zip(data.items(), rows):
                if existing and self.fingerprint(existing) == self.fingerprint(chunk):
                    # Extraction's cache-list update is a real metadata write.
                    # Initial ingress must not reset these recovery references.
                    if 'llm_cache_list' in chunk and chunk['llm_cache_list'] != existing.get('llm_cache_list'):
                        pending[cid] = {**existing, **chunk}
                    else:
                        self.owner.metrics['text_chunks_reused'] += 1
                else:
                    pending[cid] = chunk
            if pending:
                await text_upsert(pending)

        rag.chunks_vdb.upsert = vectors
        rag.text_chunks.upsert = texts
        # Native graph purge and its durable journal still run. Its final
        # chunk deletion excludes only rows verified unchanged in this attempt.
        rag.chunks_vdb.delete = delete_vectors
        rag.text_chunks.delete = delete_texts

    async def extract(self, chunks: dict, native_extract, pipeline_status=None,
            pipeline_status_lock=None, truncation_tally=None) -> list:
        resumed = {}
        pending = {}
        for cid, chunk in chunks.items():
            result = self.read(cid, chunk)
            if result is None:
                result = await self.legacy_result(cid, chunk)
            if result is not None:
                resumed[cid] = result
                self.owner.metrics['chunk_extractions_reused'] += 1
            else:
                pending[cid] = chunk
        log_event(logger, logging.INFO, 'knowledge_import_chunk_resume',
            revision=self.owner.directory.name, document_id=self.owner.context.get(),
            total_chunks=len(chunks), completed_chunks=len(resumed), pending_chunks=len(pending))
        progress = DocumentExtractionProgress(len(chunks), len(resumed),
            self.owner.context.get(), pipeline_status)
        semaphore = asyncio.Semaphore(self.owner.rag.llm_model_max_async)

        async def process(cid, chunk):
            async with semaphore:
                chunk_tally = TokenLimitTruncationTally()
                with native_chunk_log_scope(pipeline_status) as native_status:
                    results = await native_extract({cid: chunk}, native_status,
                        pipeline_status_lock, truncation_tally=chunk_tally)
                if truncation_tally is not None:
                    truncation_tally.absorb(chunk_tally)
                # Snapshot before merge: native merge may mutate its arguments.
                result = copy.deepcopy(results[0])
                # Atomic save is short and must finish before cancellation can
                # report this chunk incomplete or let a new attempt start.
                # Native permits truncated output with a warning, but such an
                # incomplete response must not become a durable skip marker.
                if not chunk_tally:
                    self.write(cid, chunk, result)
                    self.owner.metrics['chunk_extractions_completed'] += 1
                    progress.extracted(cid, result)
                return cid, result

        tasks = [asyncio.create_task(process(cid, chunk)) for cid, chunk in pending.items()]
        try:
            if tasks:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
                for task in done:
                    if task.cancelled():
                        raise asyncio.CancelledError()
                    if task.exception() is not None:
                        raise task.exception()
                resumed.update(task.result() for task in tasks)
            return [resumed[cid] for cid in chunks]
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
