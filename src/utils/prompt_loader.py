"""从提示词配置读取文本，统一路径解析和失败日志。"""

import logging
from pathlib import Path

from utils.config_handler import prompts_conf
from utils.logger import get_logger, log_event
from utils.path_tools import get_abs_path


logger = get_logger(__name__)


def load_prompt(name: str) -> str:
    """按配置中的 <name>_prompt_path 读取提示词，不缓存文件内容。"""
    try:
        return Path(get_abs_path(prompts_conf[f"{name}_prompt_path"])).read_text(encoding="utf-8")
    except (KeyError, OSError):
        log_event(logger, logging.ERROR, "prompt_load_failed", exc_info=True, name=name)
        raise
