"""Shared LightRAG language guidance and read-only entity type labels."""
from utils.config_handler import knowledge_import_conf
from utils.prompt_loader import load_prompt


def is_chinese(language: str) -> bool:
    return language.strip().casefold() in ('chinese', 'zh', 'zh-cn', 'zh-hans', '中文', '简体中文')


def language_options(language: str, config: dict | None = None) -> dict[str, str]:
    options = {'language': language}
    if is_chinese(language):
        labels = (knowledge_import_conf if config is None else config)['lightrag_entity_types_zh']
        types = '\n'.join(f'- {label}（{key}）' for key, label in labels.items())
        options['entity_types_guidance'] = load_prompt('knowledge_graph_language').format(entity_types=types)
    return options


def entity_type_label(value: str) -> str:
    if is_chinese(knowledge_import_conf.get('lightrag_language', 'Chinese')):
        return knowledge_import_conf['lightrag_entity_types_zh'].get(value.strip().casefold(), value)
    return value
