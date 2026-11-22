"""Pinned LightRAG C ingress; frozen chunks are the sole indexing input.

Native ingress deduplicates equal bodies across documents even with explicit IDs.
The small status/full_docs ingress below preserves occurrences, then delegates
all extraction, merging and recovery to the native pipeline.
"""
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import json
import os
import uuid
from pathlib import Path

from lightrag import LightRAG
from lightrag.base import DocStatus
from lightrag.parser.routing import resolve_chunk_options
from lightrag.utils import TiktokenTokenizer
from rag.unified_import_progress import NativeChunkProgress
from rag.knowledge_graph_language import language_options


CONTRACT = "scenario-frozen-C-1.5.7-v1"


class ImportFailure(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def digest(value) -> str:
    payload = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class FrozenLightRAG(LightRAG):
    async def _purge_stale_extraction_if_resuming(self, *, doc_id, status_doc, **kwargs):
        if self.frozen_owner.manifest.get('localization') and status_doc.chunks_list:
            raise ImportFailure('LOCALIZED_REPLAY_UNSUPPORTED',
                '中文化基线不能重放原始抽取缓存；请在最新基线创建独立新批次', 409)
        await self.frozen_owner.progress.prepare_resume(doc_id, status_doc)
        return await super()._purge_stale_extraction_if_resuming(
            doc_id=doc_id, status_doc=status_doc, **kwargs)

    async def _process_extract_entities(self, chunks, pipeline_status=None,
            pipeline_status_lock=None, truncation_tally=None):
        return await self.frozen_owner.progress.extract(chunks,
            super()._process_extract_entities, pipeline_status,
            pipeline_status_lock, truncation_tally)

    async def process_single_document(self, *, doc_id, **kwargs):
        self.frozen_owner.check_contract()
        protected = self.frozen_owner.manifest.get('localization', {}).get('protected_documents', [])
        if doc_id in protected:
            raise ImportFailure('LOCALIZED_REPLAY_UNSUPPORTED',
                '已中文化文档禁止重新抽取或合并原始英文检查点', 409)
        token = self.frozen_owner.context.set(doc_id)
        try:
            return await super().process_single_document(doc_id=doc_id, **kwargs)
        finally:
            self.frozen_owner.context.reset(token)


class UnifiedLightRAGAdapter:
    def __init__(self, directory: Path, manifest: dict, *, llm, embedding,
            extraction_config: dict | None = None, checkpoint_model_names: list[str] | None = None):
        if version("lightrag-hku") != "1.5.7":
            raise ImportFailure("CHUNKING_CONFIGURATION_MISMATCH", "需要已验证的 LightRAG 1.5.7", 503)
        self.directory, self.manifest = Path(directory), manifest
        self.context = ContextVar("frozen_document", default=None)
        self.metrics = dict(frozen_callback_calls=0, llm_callback_calls=0, native_failed_retry=False,
            chunk_vectors_reused=0, chunk_vectors_submitted=0, text_chunks_reused=0,
            chunk_extractions_reused=0, chunk_extractions_completed=0, legacy_extraction_reused=0)
        settings = extraction_config or {}
        # LightRAG serializes dataclass config with deepcopy; a closure keeps
        # runtime ContextVar out of that configuration copy.
        def callback(*args):
            return self.consume_frozen(*args)
        self.callback = callback
        async def native_llm(prompt, **kwargs):
            self.metrics['llm_callback_calls'] += 1
            return await llm(prompt, **kwargs)
        model_options = {}
        if settings.get('chat_model_name'):
            model_options['llm_model_name'] = settings['chat_model_name']
        self.rag = FrozenLightRAG(
            working_dir=str(Path(directory).parent), workspace=Path(directory).name,
            llm_model_func=native_llm, embedding_func=embedding,
            chunking_func=self.callback, tokenizer=TiktokenTokenizer(),
            addon_params=settings.get('extraction_language_options') or language_options(
                settings.get('extraction_language', 'Chinese')),
            **model_options,
        )
        self.rag.frozen_owner = self
        self.checkpoint_model_names = list(dict.fromkeys([
            self.rag.llm_model_name, *(checkpoint_model_names or [])]))
        self.rag.chunks_vdb.meta_fields.update({"category", "side"})
        self.progress = NativeChunkProgress(self)
        self.progress.install_storage_guards()

    def check_contract(self) -> None:
        if self.manifest.get("contract") != CONTRACT or self.rag.chunking_func is not self.callback:
            raise ImportFailure("CHUNKING_CONFIGURATION_MISMATCH", "冻结块消费回调缺失或版本不匹配", 409)
        if digest(self.manifest["documents"]) != self.manifest.get("fingerprint"):
            raise ImportFailure("CHUNK_SET_MISMATCH", "冻结清单校验失败", 409)

    def consume_frozen(self, tokenizer, content, split, only, overlap, size):
        self.check_contract()
        self.metrics['frozen_callback_calls'] += 1
        doc = self.manifest["documents"].get(self.context.get())
        if not doc or content != doc["content"]:
            raise ImportFailure("CHUNK_SET_MISMATCH", "原生文档与冻结快照不匹配")
        rows = []
        for index, chunk in enumerate(doc["chunks"]):
            if digest(chunk["content"]) != chunk["content_hash"]:
                raise ImportFailure("CHUNK_SET_MISMATCH", "块正文哈希不匹配")
            tokens = len(tokenizer.encode(chunk["content"]))
            if self.rag.embedding_token_limit is not None and tokens > self.rag.embedding_token_limit:
                raise ImportFailure("CHUNK_SET_MISMATCH", "冻结块超过模型 token 上限")
            rows.append(dict(content=chunk["content"], tokens=tokens,
                             chunk_id=chunk["chunk_id"], chunk_order_index=index,
                             category=chunk["category"], side=chunk["side"],
                             location=chunk["location"]))
        return rows

    async def build(self) -> None:
        self.check_contract()
        localization = self.manifest.get('localization')
        if localization:
            statuses = json.loads((self.directory / 'kv_store_doc_status.json').read_text(encoding='utf-8'))
            if (any(statuses.get(did, {}).get('status') != 'processed'
                    for did in localization['protected_documents'])
                    or any(row.get('status') == 'failed' for row in statuses.values())):
                raise ImportFailure('LOCALIZED_REPLAY_UNSUPPORTED',
                    '中文化基线禁止原生失败清理及缓存重建；请在最新基线创建独立新批次', 409)
        await self.rag.initialize_storages()
        try:
            failed = False
            for doc_id, doc in self.manifest["documents"].items():
                existing = await self.rag.doc_status.get_by_id(doc_id)
                if existing:
                    failed = failed or existing['status'] == DocStatus.FAILED
                    stored = await self.rag.full_docs.get_by_id(doc_id)
                    if not stored or stored.get("process_options") != "C" or stored.get("content") != doc["content"]:
                        raise ImportFailure("CHUNKING_CONFIGURATION_MISMATCH", "恢复文档策略或正文发生变化", 409)
                    continue
                now = datetime.now(timezone.utc).isoformat()
                # Application lock owns this workspace. Flush content before making
                # a native PENDING row visible; a crash can safely replay this ingress.
                await self.rag.full_docs.upsert({doc_id: dict(
                    content=doc["content"], file_path=doc_id, parse_format="raw",
                    process_options="C", chunk_options=resolve_chunk_options(self.rag.addon_params))})
                await self.rag.full_docs.index_done_callback()
                await self.rag.doc_status.upsert({doc_id: dict(
                    status=DocStatus.PENDING, content_summary=doc["content"][:100],
                    content_length=len(doc["content"]), created_at=now, updated_at=now,
                    file_path=doc_id, track_id=doc["track_id"],
                    metadata={"process_options": "C", "kg_write_state": "pre_graph"})})
            self.check_contract()
            if failed:
                self.metrics['native_failed_retry'] = True
                from lightrag.kg.shared_storage import get_pipeline_ingress
                from lightrag.kg.pipeline_ingress import PipelineIngressMessage, ManualRetryPublishResult
                request_id = 'scenario-retry-' + uuid.uuid4().hex
                ingress = await get_pipeline_ingress(self.rag.workspace)
                result = ingress.request_manual_retry(request_id, PipelineIngressMessage(
                    kind='rescan', retry_failed=True, request_id=request_id))
                if result is not ManualRetryPublishResult.ACCEPTED:
                    raise ImportFailure('RESUME_UNAVAILABLE', '原生失败重试请求未被接受', 409)
                self.metrics['native_retry_request_id'] = request_id
            await self.rag.apipeline_process_enqueue_documents()
            for doc_id in self.manifest["documents"]:
                status = await self.rag.doc_status.get_by_id(doc_id)
                if not status or status["status"] != DocStatus.PROCESSED:
                    raise ImportFailure("BUILD_FAILED", "LightRAG 原生任务未完成；保留工作副本供恢复", 503)
        finally:
            await self.rag.finalize_storages()
            metrics_path = self.directory / 'scenario_attempt_metrics.json'
            history = json.loads(metrics_path.read_text(encoding='utf-8')) if metrics_path.exists() else []
            history.append(dict(at=datetime.now(timezone.utc).isoformat(), **self.metrics))
            temporary = metrics_path.with_suffix('.tmp')
            temporary.write_text(json.dumps(history), encoding='utf-8')
            os.replace(temporary, metrics_path)

    @staticmethod
    def validate(directory: Path, manifest: dict) -> dict:
        """Read files without initializing LightRAG or mutating a publication."""
        import networkx as nx
        directory = Path(directory)
        def read(name):
            return json.loads((directory / name).read_text(encoding="utf-8"))
        try:
            kv = read("kv_store_text_chunks.json")
            vectors = {kind: read(f"vdb_{kind}.json")["data"] for kind in ("chunks", "entities", "relationships")}
            chunks = {c["__id__"]: c for c in vectors["chunks"]}
            expected = {c["chunk_id"]: (did, i, c) for did, d in manifest["documents"].items() for i, c in enumerate(d["chunks"])}
            if set(chunks) != set(expected) or set(kv) != set(expected):
                raise ValueError("chunk identity")
            if len(chunks) != len(vectors['chunks']):
                raise ValueError('duplicate vector identity')
            statuses = read('kv_store_doc_status.json')
            for did, doc in manifest['documents'].items():
                status = statuses[did]
                if status['status'] != 'processed' or status['chunks_list'] != [c['chunk_id'] for c in doc['chunks']]:
                    raise ValueError('native task mapping')
            for cid, (did, order, c) in expected.items():
                row = kv[cid]
                if row["full_doc_id"] != did or row["chunk_order_index"] != order or row["location"] != c["location"]:
                    raise ValueError("occurrence")
                for actual in (row, chunks[cid]):
                    if digest(actual["content"]) != c["content_hash"] or any(actual[k] != c[k] for k in ("category", "side")):
                        raise ValueError("content/classification")
                    if any(k in actual for k in ("scopes", "classifications", "metadata_version")):
                        raise ValueError("redundant classification")
            graph = nx.read_graphml(directory / "graph_chunk_entity_relation.graphml")
            entity_tracking = read('kv_store_entity_chunks.json')
            relation_tracking = read('kv_store_relation_chunks.json')
            refs = list(graph.nodes(data=True)) + [(f"{a}:{b}", v) for a, b, v in graph.edges(data=True)]
            for _, row in refs:
                if not row.get("source_id") or not set(row["source_id"].split("<SEP>")).issubset(expected):
                    raise ValueError("graph source")
                if any(k in row for k in ("category", "side", "scopes", "classifications")):
                    raise ValueError("graph classification")
            for name, row in graph.nodes(data=True):
                tracked = entity_tracking[name]['chunk_ids']
                if not tracked or not set(tracked).issubset(expected) or not set(row['source_id'].split('<SEP>')).issubset(tracked):
                    raise ValueError('entity source tracking')
                # With fewer than the native cap, graph references must be
                # complete. Larger sets remain available in native tracking.
                if len(tracked) <= 200 and set(row['source_id'].split('<SEP>')) != set(tracked):
                    raise ValueError('incomplete entity sources')
            for a, b, row in graph.edges(data=True):
                key = '<SEP>'.join(sorted((a,b)))
                tracked = relation_tracking[key]['chunk_ids']
                if not tracked or not set(tracked).issubset(expected) or (len(tracked) <= 200 and set(row['source_id'].split('<SEP>')) != set(tracked)):
                    raise ValueError('incomplete relationship sources')
            for kind in ("entities", "relationships"):
                for row in vectors[kind]:
                    if any(k in row for k in ("category", "side", "scopes", "classifications")):
                        raise ValueError("vector classification")
                    if not row.get("source_id") or not set(row["source_id"].split("<SEP>")).issubset(expected):
                        raise ValueError("vector source")
            return dict(vectors={k: len(v) for k, v in vectors.items()}, nodes=len(graph), edges=graph.number_of_edges())
        except (ValueError, KeyError, OSError, TypeError) as exc:
            raise ImportFailure("CHUNK_SET_MISMATCH", "持久化块、分类或图谱来源与冻结清单不一致") from exc
