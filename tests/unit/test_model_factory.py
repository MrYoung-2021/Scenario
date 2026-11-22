from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from models import factory
from models import settings
from schemas.model_config import ChatModelConfig


@pytest.fixture(autouse=True)
def isolated_models(monkeypatch):
    monkeypatch.setattr(settings, "models_conf", deepcopy(settings.models_conf))
    for role in ("chat_model", "mini_model"):
        settings.models_conf[role]["api_key_env"] = f"TEST_{role.upper()}_KEY"
        monkeypatch.delenv(f"TEST_{role.upper()}_KEY", raising=False)
    factory.get_model.cache_clear()
    factory.get_embeddings.cache_clear()
    yield
    factory.get_model.cache_clear()
    factory.get_embeddings.cache_clear()


def test_roles_select_independent_model_url_and_key(monkeypatch):
    constructor = Mock(side_effect=lambda **kwargs: SimpleNamespace(**kwargs))
    monkeypatch.setattr(factory, "ChatOpenAI", constructor)
    for role in ("chat_model", "mini_model"):
        settings.models_conf[role].update(model_name=role,
                                        base_url=f"https://{role.replace('_', '-')}.invalid/v1")
        monkeypatch.setenv(f"TEST_{role.upper()}_KEY", f"synthetic-{role}-credential")
        model = factory.get_model(role)
        assert model.model == role
        assert model.api_key == f"synthetic-{role}-credential"
        assert model.base_url == settings.models_conf[role]["base_url"]
        assert factory.get_model(role) is model
    assert constructor.call_count == 2


@pytest.mark.parametrize('changes', [{"api_key_env": ""}, {"base_url": "https://user:password@example.invalid"},
                                     {"api_key": "forbidden"}, {"backend": "openai"}, {"backend": "dashscope"}])
def test_invalid_model_settings_are_rejected(changes):
    with pytest.raises(ValidationError):
        ChatModelConfig.model_validate({**settings.models_conf["chat_model"], **changes})


def test_missing_key_only_affects_requested_role_and_is_not_cached(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "unrelated-dashscope-credential")
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-openai-credential")
    monkeypatch.setenv("TEST_CHAT_MODEL_KEY", "chat-credential")
    constructor = Mock()
    monkeypatch.setattr(factory, "ChatOpenAI", constructor)
    chat = factory.get_model("chat_model")
    with pytest.raises(ValueError, match="mini_model.*TEST_MINI_MODEL_KEY"):
        factory.get_model("mini_model")
    assert factory.get_model("chat_model") is chat
    monkeypatch.setenv("TEST_MINI_MODEL_KEY", "mini-credential")
    assert factory.get_model("mini_model") is not None


@pytest.mark.asyncio
async def test_chat_adapter_forwards_tools_and_stream_without_network(monkeypatch):
    config = settings.models_conf["chat_model"]
    config.update(model_name="test-model", base_url="https://example.invalid/v1")
    monkeypatch.setenv(config["api_key_env"], "synthetic-credential")
    model = factory.get_model("chat_model")
    calls = []
    class Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def __aiter__(self):
            yield {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "正文"},
                                "finish_reason": "stop"}]}

    async def create(**kwargs):
        calls.append(kwargs)
        if kwargs.get("stream"):
            return Stream()
        return {"choices": [{"message": {"role": "assistant", "content": "正文"},
                              "finish_reason": "stop"}]}

    async def create_raw(**kwargs):
        result = await create(**kwargs)
        return SimpleNamespace(parse=lambda: result, headers={})

    model.async_client = SimpleNamespace(create=create, with_raw_response=SimpleNamespace(create=create_raw))

    tool = {"type": "function", "function": {"name": "lookup", "description": "测试工具",
            "parameters": {"type": "object", "properties": {}}}}
    bound = model.bind_tools([tool])
    assert (await bound.ainvoke("测试")).content == "正文"
    assert "".join([chunk.content async for chunk in bound.astream("测试")]) == "正文"
    assert len(calls) == 2
    for call in calls:
        assert call["model"] == "test-model"
        assert call["tools"][0]["function"]["name"] == "lookup"


@pytest.mark.asyncio
async def test_embedding_adapter_uses_own_key_address_and_dimensions(monkeypatch):
    base_url = "https://embedding.invalid/v1"
    config = settings.models_conf["embedding_model"]
    config.update(model_name="text-embedding-v4", api_key_env="TEST_EMBEDDING_KEY",
                  base_url=base_url, dimensions=3)
    monkeypatch.setenv("TEST_EMBEDDING_KEY", "embedding-only-credential")
    calls = []
    def vectors(**kwargs):
        calls.append(kwargs)
        texts = kwargs["input"]
        if isinstance(texts, str):
            texts = [texts]
        return [{"embedding": [1., 2., 3.]} for _ in texts]
    model = factory.get_embeddings()
    model.client = SimpleNamespace(create=lambda **kwargs: {"data": vectors(**kwargs)})
    async def create(**kwargs):
        return {"data": vectors(**kwargs)}
    model.async_client = SimpleNamespace(create=create)
    assert model.openai_api_key.get_secret_value() == "embedding-only-credential"
    assert model.openai_api_base == base_url
    assert model.embed_query("问题") == [1., 2., 3.]
    assert await model.aembed_documents(["资料甲", "资料乙"]) == [[1., 2., 3.], [1., 2., 3.]]
    for call in calls:
        assert call["model"] == config["model_name"]
        assert call["dimensions"] == 3


@pytest.mark.parametrize("role", ["chat_model", "mini_model", "embedding_model"])
@pytest.mark.parametrize("base_url", [None, "", "  "])
def test_empty_address_uses_sdk_default(monkeypatch, role, base_url):
    settings.models_conf[role]["base_url"] = base_url
    monkeypatch.setenv(settings.models_conf[role]["api_key_env"], "synthetic-credential")
    constructor = Mock()
    monkeypatch.setattr(factory, "ChatOpenAI", constructor)
    monkeypatch.setattr(factory, "OpenAIEmbeddings", constructor)
    factory.get_embeddings() if role == "embedding_model" else factory.get_model(role)
    assert "base_url" not in constructor.call_args.kwargs


@pytest.mark.asyncio
async def test_lightrag_uses_openai_callback_and_preserves_parameters(monkeypatch):
    from models import lightrag as providers
    settings.models_conf["chat_model"].update(model_name="configured-chat", base_url="https://chat.invalid/v1")
    settings.models_conf["embedding_model"].update(dimensions=3, max_token_size=1500)
    monkeypatch.setenv("TEST_CHAT_MODEL_KEY", "chat-credential")
    embedding = SimpleNamespace(aembed_documents=AsyncMock(return_value=[[1., 2., 3.]]))
    completion = AsyncMock(return_value="原生响应")
    monkeypatch.setattr(providers, "openai_complete_if_cache", completion)
    with monkeypatch.context() as local_patch:
        local_patch.setattr(factory, "get_embeddings", lambda: embedding)
        llm, embed = providers.index_models(chat_model_name="translation-override")
    params = dict(system_prompt="系统", history_messages=[{"role": "user", "content": "历史"}],
                  response_format={"type": "json_object"}, extra_body={"enable_thinking": False})
    assert await llm("提示词", **params) == "原生响应"
    completion.assert_awaited_once_with("translation-override", "提示词", api_key="chat-credential",
                                      base_url="https://chat.invalid/v1", **params)
    assert settings.models_conf["chat_model"]["model_name"] == "configured-chat"
    assert embed.embedding_dim == 3 and embed.max_token_size == 1500
    assert (await embed(["资料"])).shape == (1, 3)


@pytest.mark.asyncio
async def test_classification_embedding_does_not_initialize_chat_model(monkeypatch):
    from models import lightrag as providers
    settings.models_conf['embedding_model'].update(dimensions=3, max_token_size=1500)
    client = SimpleNamespace(aembed_documents=AsyncMock(return_value=[[1., 2., 3.]]))
    def forbidden(*args, **kwargs):
        raise AssertionError('embedding-only initialization must not read a chat key')
    with monkeypatch.context() as patch:
        patch.setattr(factory, 'get_embeddings', lambda: client)
        patch.setattr(providers, 'get_api_key', forbidden)
        embedding = providers.index_embedding()
    assert (await embedding(['资料'])).tolist() == [[1., 2., 3.]]
