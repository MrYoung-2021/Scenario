"""模型角色配置；密钥仅保存环境变量名称。"""

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, TypeAdapter, field_validator


class ChatModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    model_name: str = Field(min_length=1)
    base_url: str | None = None
    api_key_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")

    @field_validator("base_url", mode="before")
    @classmethod
    def normalize_base_url(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str | None) -> str | None:
        if value is not None:
            parsed = TypeAdapter(AnyHttpUrl).validate_python(value)
            if parsed.username or parsed.password:
                raise ValueError("base_url 不允许包含认证凭据")
        return value


class EmbeddingModelConfig(ChatModelConfig):
    dimensions: int = Field(default=1024, gt=0, strict=True)
    max_token_size: int = Field(default=2048, gt=0, strict=True)


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chat_model: ChatModelConfig
    mini_model: ChatModelConfig
    embedding_model: EmbeddingModelConfig
