"""Exact-input embedding reuse between classification and native LightRAG."""
import asyncio
import json
import os
from pathlib import Path

import numpy as np
from lightrag.utils import EmbeddingFunc, TiktokenTokenizer
from models.settings import normalize_index_settings
from rag.unified_lightrag_adapter import ImportFailure, digest


class ImportEmbeddingCache:
    """Persist vectors outside immutable revisions; never cache credentials or text."""

    def __init__(self, directory: Path, settings: dict, embedding, *, timeout: float = 60):
        self.directory, self.provider = directory, embedding
        identity = {k: v for k, v in normalize_index_settings(settings).items()
            if k not in ('base_url', 'max_token_size')}
        identity['dimensions'] = embedding.embedding_dim
        identity['asymmetric'] = embedding.supports_asymmetric
        self.signature = digest(identity)
        self.dimension = embedding.embedding_dim
        self.timeout = timeout
        self.lock = asyncio.Lock()
        self.hits = self.submitted = 0
        self.tokenizer = TiktokenTokenizer()

        async def cached(texts, **kwargs):
            return await self.embed(texts, **kwargs)

        self.embedding = EmbeddingFunc(embedding_dim=self.dimension,
            max_token_size=embedding.max_token_size, func=cached,
            supports_asymmetric=embedding.supports_asymmetric)

    def path(self, text: str, context: str) -> Path:
        # Keep the atomic temporary filename below Windows path limits too.
        return self.directory / (digest([self.signature, context, text])[:32] + '.json')

    def read(self, text: str, context: str):
        path = self.path(text, context)
        try:
            row = json.loads(path.read_text(encoding='utf-8'))
            vector = np.asarray(row['vector'], dtype=np.float32)
            if (row['signature'] == self.signature and row['input_hash'] == digest(text)
                    and row['context'] == context and vector.shape == (self.dimension,)
                    and row['vector_hash'] == digest(vector.tolist())
                    and np.isfinite(vector).all() and np.isfinite(np.linalg.norm(vector))
                    and np.linalg.norm(vector) > 0):
                return vector
        except (OSError, ValueError, KeyError, TypeError):
            pass  # A missing/corrupt cache is a miss, never a reason to reuse bad vectors.
        return None

    async def embed(self, texts: list[str], **kwargs) -> np.ndarray:
        if not texts:
            return np.empty((0, self.dimension), dtype=np.float32)
        context = kwargs.get('context', 'document') if self.provider.supports_asymmetric else 'document'
        async with self.lock:
            unique = list(dict.fromkeys(texts))
            vectors = {text: self.read(text, context) for text in unique}
            self.hits += sum(vector is not None for vector in vectors.values())
            missing = [text for text, vector in vectors.items() if vector is None]
            for start in range(0, len(missing), 10):
                batch = missing[start:start + 10]
                if any(len(self.tokenizer.encode(text)) > self.provider.max_token_size for text in batch):
                    raise ImportFailure('EMBEDDING_INPUT_TOO_LONG', '正文超过向量模型 token 上限，未截断原文', 409)
                self.submitted += len(batch)
                values = np.asarray(await asyncio.wait_for(self.provider(batch, **kwargs), self.timeout), dtype=np.float32)
                if (values.shape != (len(batch), self.dimension) or not np.isfinite(values).all()
                        or not np.isfinite(np.linalg.norm(values, axis=1)).all()
                        or (np.linalg.norm(values, axis=1) == 0).any()):
                    raise ImportFailure('EMBEDDING_OUTPUT_INVALID', '向量数量、维度或数值无效', 503)
                for text, vector in zip(batch, values):
                    path = self.path(text, context)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    temporary = path.with_suffix('.tmp')
                    try:
                        with temporary.open('w', encoding='utf-8') as stream:
                            json.dump(dict(signature=self.signature, input_hash=digest(text),
                                context=context, vector=vector.tolist(), vector_hash=digest(vector.tolist())), stream)
                            stream.flush()
                            os.fsync(stream.fileno())
                        os.replace(temporary, path)
                    finally:
                        temporary.unlink(missing_ok=True)
                    vectors[text] = vector
            return np.asarray([vectors[text] for text in texts], dtype=np.float32)
