import json
import os
import tempfile
import yaml
from utils.path_tools import get_abs_path
from schemas.model_config import ModelsConfig


class ConfigHandler(object):
    @staticmethod
    def _load_yaml(config_path: str, encoding: str = "utf-8") -> dict:
        with open(config_path, "r", encoding=encoding) as stream:
            return yaml.safe_load(stream)

    @staticmethod
    def load_knowledge_import_config() -> dict:
        return ConfigHandler._load_yaml(get_abs_path("config/knowledge_import.yml"))

    @staticmethod
    def load_models_config(
        config_path: str = get_abs_path("config/models.yml"),
        encoding: str = "utf-8",
    ) -> dict:
        return ModelsConfig.model_validate(
            ConfigHandler._load_yaml(config_path, encoding)
        ).model_dump()

    @staticmethod
    def load_logging_config():
        path = os.environ.get("SCENARIO_LOG_CONFIG") or get_abs_path("config/logging.yml")
        return ConfigHandler._load_yaml(path)

    @staticmethod
    def load_knowledge_graph_config():
        path = os.environ.get("SCENARIO_KNOWLEDGE_GRAPH_CONFIG") or get_abs_path(
            "config/knowledge_graph.yml"
        )
        return ConfigHandler._load_yaml(path)

    @staticmethod
    def load_rag_config(
        config_path: str = get_abs_path("config/rag.yml"), encoding: str = "utf-8"
    ):
        return ConfigHandler._load_yaml(config_path, encoding)

    @staticmethod
    def load_db_config(
        config_path: str = get_abs_path("config/db.yml"), encoding: str = "utf-8"
    ):
        return ConfigHandler._load_yaml(config_path, encoding)

    @staticmethod
    def load_prompts_config(
        config_path: str = get_abs_path("config/prompts.yml"), encoding: str = "utf-8"
    ):
        return ConfigHandler._load_yaml(config_path, encoding)

    @staticmethod
    def load_location_config(
        config_path: str = get_abs_path("config/location.yml"), encoding: str = "utf-8"
    ):
        return ConfigHandler._load_yaml(config_path, encoding)

    @staticmethod
    def load_mission_brief_config(
        config_path: str = get_abs_path("config/mission_brief.yml"),
        encoding: str = "utf-8",
    ):
        return ConfigHandler._load_yaml(config_path, encoding)

    @staticmethod
    def load_elements_json(
        config_path: str = get_abs_path("config/elements.json"), encoding: str = "utf-8"
    ):
        with open(config_path, "r", encoding=encoding) as f:
            return json.load(f)

    @staticmethod
    def _read_elements_list(file_path: str) -> list | None:
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return None
        if not isinstance(data, list):
            raise ValueError("JSON 文件顶层结构应为列表")
        return data

    @staticmethod
    def _write_elements_json(data: list, file_path: str) -> None:
        directory = os.path.dirname(os.path.abspath(file_path))
        fd, temp_path = tempfile.mkstemp(prefix="elements-", suffix=".json", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(temp_path, file_path)
        except Exception:
            try:
                os.unlink(temp_path)
            except FileNotFoundError:
                pass
            raise

    @staticmethod
    def update_elements_json(
        new_entry, file_path=get_abs_path("config/elements.json")
    ) -> bool:
        loaded = ConfigHandler._read_elements_list(file_path)
        data = [] if loaded is None else loaded

        name = str(new_entry.get("name", "")).strip()
        new_element = str(new_entry.get("element", "")).strip()
        if not name or len(name) > 50:
            raise ValueError("装备分类名称必须为 1 到 50 个字符")
        if not new_element or len(new_element) > 100:
            raise ValueError("装备名称必须为 1 到 100 个字符")

        updated = False
        for item in data:
            if str(item.get("name", "")).casefold() == name.casefold():
                existing_elements = item.setdefault("elements", [])
                if not any(
                    str(value).casefold() == new_element.casefold()
                    for value in existing_elements
                ):
                    existing_elements.append(new_element)
                else:
                    return False
                updated = True
                break

        if not updated:
            data.append({"name": name, "elements": [new_element]})

        ConfigHandler._write_elements_json(data, file_path)
        return True

    @staticmethod
    def delete_category(name, file_path=get_abs_path("config/elements.json")):
        data = ConfigHandler._read_elements_list(file_path)
        if data is None:
            return False

        original_len = len(data)
        data = [item for item in data if item.get("name") != name]
        if len(data) == original_len:
            return False

        ConfigHandler._write_elements_json(data, file_path)
        return True

    @staticmethod
    def delete_element(name, element, file_path=get_abs_path("config/elements.json")):
        data = ConfigHandler._read_elements_list(file_path)
        if data is None:
            return False

        for item in data:
            if item.get("name") == name:
                elements = item.get("elements", [])
                if element in elements:
                    elements.remove(element)
                    ConfigHandler._write_elements_json(data, file_path)
                    return True
                return False

        return False


rag_conf = ConfigHandler.load_rag_config()
models_conf = ConfigHandler.load_models_config()
knowledge_import_conf = ConfigHandler.load_knowledge_import_config()
db_conf = ConfigHandler.load_db_config()
prompts_conf = ConfigHandler.load_prompts_config()
location_conf = ConfigHandler.load_location_config()
mission_brief_conf = ConfigHandler.load_mission_brief_config()
