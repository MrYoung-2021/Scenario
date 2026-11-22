"""从统一模型配置构建 LightRAG 原生回调，缓存仍由 LightRAG 管理。"""
import numpy as np

from lightrag.utils import EmbeddingFunc
from lightrag.llm.openai import openai_complete_if_cache

from models.settings import effective_base_url, get_api_key, get_model_config


def index_embedding():
    """只初始化向量模型，供分类及统一导入共用。"""
    from models.factory import get_embeddings

    embedding_config = get_model_config("embedding_model")
    embedding = get_embeddings()

    async def embed(texts: list[str], **kwargs) -> np.ndarray:
        if not texts:
            return np.empty((0, embedding_config.dimensions))
        vectors = np.asarray(await embedding.aembed_documents(texts))
        if vectors.shape != (len(texts), embedding_config.dimensions):
            raise ValueError("向量模型返回维度与 models.yml 不一致")
        return vectors

    return EmbeddingFunc(embedding_dim=embedding_config.dimensions,
                         max_token_size=embedding_config.max_token_size, func=embed)


def index_models(chat_model_name: str | None = None):
    chat = get_model_config("chat_model")
    if chat_model_name:
        chat = chat.model_copy(update={"model_name": chat_model_name})
    key = get_api_key("chat_model", chat)

    async def llm(prompt: str, system_prompt=None, history_messages=None, **kwargs):
        return await openai_complete_if_cache(chat.model_name, prompt,
            system_prompt=system_prompt, history_messages=history_messages,
            api_key=key, base_url=effective_base_url(chat), **kwargs)

    return llm, index_embedding()
