"""Import ledger: atomic configuration/review changes with optimistic versions."""
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import aiosqlite
from repositories.migrations import migrate_knowledge_imports
from rag.unified_lightrag_adapter import ImportFailure


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class KnowledgeImportRepository:
    def __init__(self, path: Path):
        self.path, self.lock = path, asyncio.Lock()
        self.conn = None

    async def open(self):
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        try:
            await migrate_knowledge_imports(self.conn)
        except BaseException:
            await self.close()
            raise

    async def close(self):
        if self.conn is not None:
            try:
                await self.conn.close()
            finally:
                self.conn = None

    async def get(self, import_id: str) -> dict:
        cursor = await self.conn.execute('SELECT payload FROM knowledge_imports WHERE id=?', (import_id,))
        row = await cursor.fetchone()
        if not row:
            raise ImportFailure('IMPORT_NOT_FOUND', '导入记录不存在', 404)
        batch = json.loads(row['payload'])
        cursor = await self.conn.execute('SELECT id,payload FROM import_documents WHERE import_id=?', (import_id,))
        documents = {r['id']: json.loads(r['payload']) for r in await cursor.fetchall()}
        cursor = await self.conn.execute('SELECT c.id,c.payload FROM import_chunks c JOIN import_documents d ON c.document_id=d.id WHERE d.import_id=?', (import_id,))
        chunks = {r['id']: json.loads(r['payload']) for r in await cursor.fetchall()}
        for index, stub in enumerate(batch['documents']):
            doc = documents.get(stub['document_id'], stub)
            if 'chunk_ids' in doc:
                try:
                    doc['chunks'] = [chunks[cid] for cid in doc.pop('chunk_ids')]
                except KeyError as exc:
                    raise ImportFailure('RESUME_UNAVAILABLE', '块检查点缺失；需要重新上传分析', 409) from exc
            batch['documents'][index] = doc
        return batch

    async def history(self, limit=50, cursor='', status=None):
        rows = await self.conn.execute('SELECT payload FROM knowledge_imports WHERE id>? AND (? IS NULL OR status=?) ORDER BY id LIMIT ?', (cursor, status, status, limit))
        return [json.loads(row['payload']) for row in await rows.fetchall()]

    async def by_key(self, key):
        cursor = await self.conn.execute('SELECT payload FROM knowledge_imports WHERE idempotency_key=?', (key,))
        row = await cursor.fetchone()
        return await self.get(json.loads(row['payload'])['import_id']) if row else None

    async def matches(self, file_hash):
        cursor = await self.conn.execute("SELECT d.id, d.import_id FROM import_documents d JOIN knowledge_imports b ON b.id=d.import_id WHERE file_hash=? AND COALESCE(json_extract(b.payload,'$.checkpoints_removed'),0)=0 AND COALESCE(json_extract(b.payload,'$.cleanup_pending'),0)=0 LIMIT 20", (file_hash,))
        return [dict(r) for r in await cursor.fetchall()]

    async def text_matches(self, text_hash, document_id):
        cursor = await self.conn.execute("SELECT d.id,d.import_id,json_extract(d.payload,'$.name') AS name FROM import_documents d JOIN knowledge_imports b ON b.id=d.import_id WHERE d.id<>? AND json_extract(d.payload,'$.normalized_text_hash')=? AND COALESCE(json_extract(b.payload,'$.checkpoints_removed'),0)=0 AND COALESCE(json_extract(b.payload,'$.cleanup_pending'),0)=0 LIMIT 20",(document_id,text_hash))
        return [dict(r) for r in await cursor.fetchall()]

    async def save(self, batch: dict, expected: int | None = None):
        async with self.lock:
            await self.conn.execute('BEGIN IMMEDIATE')
            try:
                cursor = await self.conn.execute('SELECT version FROM knowledge_imports WHERE id=?', (batch['import_id'],))
                row = await cursor.fetchone()
                if row and row['version'] != expected:
                    raise ImportFailure('VERSION_CONFLICT', '导入记录已变化，请刷新', 409)
                batch['version'] = (expected + 1) if row else 1
                batch['updated_at'] = now()
                # Large parsed bodies/chunks live once in their own records.
                # State transitions and per-chunk classification checkpoints do
                # not rewrite the entire book into the batch row.
                stored = {**batch, 'documents': [{k:v for k,v in d.items() if k not in ('parsed','chunks','split_parents')} | {'chunk_count':len(d.get('chunks', []))} for d in batch['documents']]}
                payload = json.dumps(stored, ensure_ascii=False)
                await self.conn.execute('INSERT INTO knowledge_imports VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,version=excluded.version,updated_at=excluded.updated_at,payload=excluded.payload',
                    (batch['import_id'], batch['idempotency_key'], batch['request_hash'], batch['status'], batch['version'], batch['created_at'], batch['updated_at'], payload))
                for doc in batch['documents']:
                    document_payload = {k: v for k, v in doc.items() if k != 'chunks'}
                    old = await self.conn.execute('SELECT payload FROM import_documents WHERE id=?', (doc['document_id'],))
                    previous = await old.fetchone()
                    if 'chunks' in doc:
                        document_payload['chunk_ids'] = [c['chunk_id'] for c in doc['chunks']]
                        # The supplied set is authoritative. Remove superseded
                        # occurrences in the same transaction as its new IDs and
                        # packing marker; an interrupted save restores all three.
                        old_ids = set(json.loads(previous['payload']).get('chunk_ids', [])) if previous else set()
                        removed = old_ids - set(document_payload['chunk_ids'])
                        await self.conn.executemany('DELETE FROM import_chunks WHERE document_id=? AND id=?',
                            [(doc['document_id'], cid) for cid in removed])
                    else:
                        if previous:
                            document_payload = json.loads(previous['payload']) | document_payload
                    await self.conn.execute('INSERT INTO import_documents VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload', (doc['document_id'], batch['import_id'], doc['file_hash'], json.dumps(document_payload, ensure_ascii=False)))
                    for chunk in doc.get('chunks', []):
                        await self.conn.execute('INSERT INTO import_chunks VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET category=excluded.category,side=excluded.side,payload=excluded.payload', (chunk['chunk_id'], doc['document_id'], chunk['category'], chunk['side'], json.dumps(chunk, ensure_ascii=False)))
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return batch

    async def save_chunk(self, import_id: str, chunk: dict):
        async with self.lock:
            await self.conn.execute('BEGIN IMMEDIATE')
            try:
                row = await (await self.conn.execute('SELECT payload FROM knowledge_imports WHERE id=?',(import_id,))).fetchone()
                batch = json.loads(row['payload'])
                batch['version'] += 1
                batch['updated_at'] = now()
                await self.conn.execute('UPDATE import_chunks SET category=?,side=?,payload=? WHERE id=?',
                    (chunk['category'],chunk['side'],json.dumps(chunk,ensure_ascii=False),chunk['chunk_id']))
                await self.conn.execute('UPDATE knowledge_imports SET version=?,updated_at=?,payload=? WHERE id=?',
                    (batch['version'],batch['updated_at'],json.dumps(batch,ensure_ascii=False),import_id))
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise

    async def clear_checkpoints(self, import_id: str):
        async with self.lock:
            await self.conn.execute('BEGIN IMMEDIATE')
            try:
                rows = await (await self.conn.execute('SELECT id,payload FROM import_documents WHERE import_id=?',(import_id,))).fetchall()
                for row in rows:
                    doc = json.loads(row['payload'])
                    for key in ('parsed','chunk_ids','split_parents','content_matches','normalized_text_hash','chunk_packing'):
                        doc.pop(key,None)
                    await self.conn.execute('UPDATE import_documents SET payload=? WHERE id=?',(json.dumps(doc,ensure_ascii=False),row['id']))
                    await self.conn.execute('DELETE FROM import_chunks WHERE document_id=?',(row['id'],))
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
