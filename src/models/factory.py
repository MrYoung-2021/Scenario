"""按角色创建并缓存模型，导入模块不会初始化模型或读取密钥。"""

from functools import lru_cache

from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI, OpenAIEmbeddings

from models.settings import ModelRole, get_model_config, get_api_key


@lru_cache(maxsize=2)
def get_model(role: ModelRole) -> BaseChatModel:
    if role == "embedding_model":
        raise ValueError("向量模型请使用 get_embeddings()")
    config = get_model_config(role)
    key = get_api_key(role, config)
    options = {"base_url": config.base_url} if config.base_url else {}
    return ChatOpenAI(model=config.model_name, api_key=key, **options)


@lru_cache(maxsize=1)
def get_embeddings() -> Embeddings:
    config = get_model_config("embedding_model")
    key = get_api_key("embedding_model", config)
    options = {"base_url": config.base_url} if config.base_url else {}
    return OpenAIEmbeddings(model=config.model_name, api_key=key,
        dimensions=config.dimensions, check_embedding_ctx_length=False, chunk_size=10, **options)
