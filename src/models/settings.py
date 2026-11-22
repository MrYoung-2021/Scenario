"""模型配置、环境地址与不含凭据的知识库模型身份。"""
import os
from typing import Literal

from schemas.model_config import ChatModelConfig, EmbeddingModelConfig
from utils.config_handler import models_conf

ModelRole = Literal["chat_model", "mini_model", "embedding_model"]


def get_model_config(role: ModelRole) -> ChatModelConfig | EmbeddingModelConfig:
    if role not in ("chat_model", "mini_model", "embedding_model"):
        raise ValueError(f"未知模型角色：{role}")
    schema = EmbeddingModelConfig if role == "embedding_model" else ChatModelConfig
    return schema.model_validate(models_conf[role])


def get_api_key(role: ModelRole, config: ChatModelConfig) -> str:
    key = os.environ.get(config.api_key_env)
    if not key or not key.strip():
        raise ValueError(f"{role} 未配置服务端环境变量 {config.api_key_env}")
    return key


def effective_base_url(config: ChatModelConfig) -> str:
    if config.base_url:
        return config.base_url
    return os.getenv("OPENAI_API_BASE") or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1"


def index_model_settings() -> dict:
    config = get_model_config("embedding_model")
    return dict(embedding_model_name=config.model_name, base_url=effective_base_url(config),
                backend="openai", dimensions=config.dimensions, max_token_size=config.max_token_size)


def normalize_index_settings(settings: dict) -> dict:
    """历史统一库固定使用 OpenAI 兼容协议、1024 维和 2048 token。"""
    return {"backend": "openai", "dimensions": 1024, "max_token_size": 2048, **settings}


def same_embedding_space(recorded: dict | None, current: dict | None) -> bool:
    """同名同版本模型迁移地址或调整输入上限时，向量空间不变。"""
    if not recorded or not current:
        return False
    runtime_fields = {"base_url", "max_token_size"}
    return ({k: v for k, v in normalize_index_settings(recorded).items() if k not in runtime_fields}
        == {k: v for k, v in normalize_index_settings(current).items() if k not in runtime_fields})
