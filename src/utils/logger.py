"""应用日志：并发安全初始化、有界轮转、脱敏、上下文绑定和结构化事件。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
from threading import RLock

from schemas.logging_config import LoggingConfig
from utils.config_handler import ConfigHandler, models_conf


_REDACTED = "[REDACTED]"
_ROOT_LOGGER_NAME = "ScenarioAgent"
_CREDENTIAL_NAME = r"(?:[\w.-]+[_-])?(?:api[_-]?key|authorization|(?:access|refresh)[_-]?token|bearer|token|password|secret)"
_SENSITIVE_KEY_NAMES = re.compile(
    rf'''(?ix)
    (?P<prefix>["']?\b{_CREDENTIAL_NAME}\b["']?\s*[=:]\s*)
    (?P<value>
        "(?:\\.|[^"\\])*" | '(?:\\.|[^'\\])*' |
        (?:Bearer|Basic)\s+(?:\[REDACTED\]|[^\s,;\}}\]&"'<>]+) |
        \[REDACTED\] | [^\s,;\}}\]&"'<>]+
    )
    '''
)
_AUTH_PATTERN = re.compile(r"(?i)\b(Bearer|Basic)\s+(?:\[REDACTED\]|[A-Za-z0-9._~+/-]+=*)")
_TOKEN_PATTERN = re.compile(r"(?i)\b(?:sk|key|token)-[A-Za-z0-9._-]{6,}\b")
_QUERY_KEY_PATTERN = re.compile(r"(?i)([?&]key=)([^&\s\"'<>]+)")
_SENSITIVE_FIELD_KEY = re.compile(rf"(?i)^{_CREDENTIAL_NAME}$")
_SAFE_FIELD = re.compile(r"^[\w./:-]+$")
_SECRET_ENV_NAMES = ("DASHSCOPE_API_KEY", "OPENAI_API_KEY", "LOCATION_API_KEY", "DEEPSEEK_API_KEY")
_MIN_ENV_SECRET_LENGTH = 6
_EXTERNAL_LOGGERS = {"httpx", "httpcore", "uvicorn", "uvicorn.error", "uvicorn.access", "lightrag", "fastapi"}
_LEVEL_VALUES = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}
_INITIALIZATION_LOCK = RLock()
_LOG_CONTEXT: ContextVar[dict[str, object] | None] = ContextVar("scenario_log_context", default=None)
_TEXT_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(module)s:%(lineno)d - %(message)s"


def get_log_context() -> dict[str, object]:
    """返回当前协程/线程绑定的日志上下文副本。"""
    current = _LOG_CONTEXT.get()
    return dict(current) if current else {}


@contextmanager
def bind_log_context(**fields: object) -> Iterator[None]:
    """在作用域内绑定或覆盖结构化日志上下文字段。"""
    current = _LOG_CONTEXT.get() or {}
    merged = dict(current)
    for key, value in fields.items():
        if value is not None:
            merged[key] = value
    token = _LOG_CONTEXT.set(merged)
    try:
        yield
    finally:
        _LOG_CONTEXT.reset(token)


def redact_sensitive_text(text: str) -> str:
    """覆盖参数、URL query key、JSON、认证头以及已知环境变量密钥的明文值。"""
    model_key_names = {config["api_key_env"] for config in models_conf.values() if isinstance(config, dict) and config.get("api_key_env")}
    for name in (*_SECRET_ENV_NAMES, *model_key_names):
        value = os.environ.get(name)
        if value and len(value) >= _MIN_ENV_SECRET_LENGTH:
            text = text.replace(value, _REDACTED)
    text = _QUERY_KEY_PATTERN.sub(rf"\g<1>{_REDACTED}", text)
    text = _AUTH_PATTERN.sub(lambda match: f"{match.group(1)} {_REDACTED}", text)

    def replace(match: re.Match[str]) -> str:
        value = match.group("value")
        quote = value[0] if value[0] in "\"'" else ""
        return f"{match.group('prefix')}{quote}{_REDACTED}{quote}"

    text = _SENSITIVE_KEY_NAMES.sub(replace, text)
    return _TOKEN_PATTERN.sub(_REDACTED, text)


def _redact_field_value(value: object, *, key: str | None = None) -> object:
    if isinstance(value, dict):
        return {k: _redact_field_value(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_field_value(item) for item in value]
    if isinstance(value, tuple):
        return [_redact_field_value(item) for item in value]
    if key is not None and _SENSITIVE_FIELD_KEY.fullmatch(key):
        if value is not None and str(value):
            return _REDACTED
        return value
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value


class SensitiveDataFilter(logging.Filter):
    """在消息和异常被任意已挂载 handler 格式化前完成脱敏，并避免多 handler 重复扫描。"""

    def filter(self, record: logging.LogRecord) -> bool:
        cached = getattr(record, "_scenario_redacted_state", None)
        if (
            not record.args
            and (not record.exc_info or record.exc_text)
            and cached == (record.msg, record.exc_text, record.stack_info)
        ):
            return True

        record.msg = redact_sensitive_text(record.getMessage())
        record.args = ()
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact_sensitive_text(record.exc_text)
        if record.stack_info:
            record.stack_info = redact_sensitive_text(record.stack_info)

        fields = getattr(record, "scenario_fields", None)
        if isinstance(fields, dict):
            record.scenario_fields = _redact_field_value(fields)

        record._scenario_redacted_state = (record.msg, record.exc_text, record.stack_info)
        return True


class JsonFormatter(logging.Formatter):
    """输出单行 JSONL 日志记录。"""

    def format(self, record: logging.LogRecord) -> str:
        created = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        payload: dict[str, object] = {
            "timestamp": created,
            "level": record.levelname,
            "logger": record.name,
            "module": record.module,
            "lineno": record.lineno,
            "message": record.getMessage(),
        }
        event = getattr(record, "scenario_event", None)
        if event is not None:
            payload["event"] = event
        fields = getattr(record, "scenario_fields", None)
        if isinstance(fields, dict) and fields:
            payload["fields"] = fields
        if record.exc_info and not record.exc_text:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            payload["exception"] = record.exc_text
        if record.stack_info:
            payload["stack"] = record.stack_info
        return json.dumps(payload, ensure_ascii=False, default=str)


def _event_value(value: object) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    text = str(value)
    return text if _SAFE_FIELD.fullmatch(text) else json.dumps(text, ensure_ascii=False)


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    *,
    exc_info: bool = False,
    stacklevel: int = 2,
    **fields: object,
) -> None:
    """自动合入 ContextVar 上下文；简单字段保留 key=value，复杂字段转义。"""
    if not logger.isEnabledFor(level):
        return
    merged: dict[str, object] = get_log_context()
    for key, value in fields.items():
        if value is not None:
            merged[key] = value
    values = " ".join(
        f"{key}={_event_value(value)}"
        for key, value in sorted(merged.items())
    )
    logger.log(
        level,
        "event=%s%s",
        _event_value(event),
        f" {values}" if values else "",
        exc_info=exc_info or None,
        stacklevel=stacklevel,
        extra={"scenario_event": event, "scenario_fields": merged},
    )


def _logging_settings(log_dir: str | os.PathLike[str] | None) -> dict:
    raw = dict(ConfigHandler.load_logging_config() or {})
    if log_dir is not None:
        raw["directory"] = os.fspath(log_dir)
    elif env_dir := os.getenv("SCENARIO_LOG_DIR"):
        raw["directory"] = env_dir
    if env_level := os.getenv("SCENARIO_LOG_LEVEL"):
        raw["level"] = env_level
    if env_format := os.getenv("SCENARIO_LOG_FORMAT"):
        raw["format"] = env_format

    validated = LoggingConfig.model_validate(raw)
    directory = Path(validated.directory)
    if not directory.is_absolute():
        directory = Path(__file__).resolve().parents[2] / directory
    return {
        "directory": directory.resolve(),
        "filename": validated.filename,
        "level": _LEVEL_VALUES[validated.level],
        "console": validated.console,
        "format": validated.format,
        "max_bytes": validated.max_bytes,
        "backup_count": validated.backup_count,
        "module_levels": {key: _LEVEL_VALUES[val] for key, val in validated.module_levels.items()},
    }


def _resolve_target_logger_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or cleaned == _ROOT_LOGGER_NAME:
        return _ROOT_LOGGER_NAME
    if cleaned.startswith(f"{_ROOT_LOGGER_NAME}."):
        return cleaned
    if cleaned in _EXTERNAL_LOGGERS or any(cleaned.startswith(f"{ext}.") for ext in _EXTERNAL_LOGGERS):
        return cleaned
    if cleaned.startswith("src."):
        cleaned = cleaned[4:]
    return f"{_ROOT_LOGGER_NAME}.{cleaned}"


def _remove_managed_handlers(root_logger: logging.Logger) -> None:
    for handler in root_logger.handlers[:]:
        if getattr(handler, "_scenario_handler", None) is not None:
            root_logger.removeHandler(handler)
            handler.close()


class Logger:
    """配置 ScenarioAgent；重复创建复用本模块已安装的 handler。"""

    def __init__(self, log_dir: str | os.PathLike[str] | None = None, *, force: bool = False) -> None:
        with _INITIALIZATION_LOCK:
            self.logger = logging.getLogger(_ROOT_LOGGER_NAME)
            if force:
                _remove_managed_handlers(self.logger)
            else:
                for handler in self.logger.handlers:
                    if getattr(handler, "_scenario_handler", None) == "file":
                        self.log_file = handler.baseFilename
                        self.log_dir = str(Path(self.log_file).parent)
                        return

            settings = _logging_settings(log_dir)
            directory = settings["directory"]
            directory.mkdir(parents=True, exist_ok=True)
            self.log_dir = str(directory)
            self.log_file = str(directory / settings["filename"])
            formatter: logging.Formatter = (
                JsonFormatter()
                if settings["format"] == "jsonl"
                else logging.Formatter(_TEXT_FORMAT)
            )
            file_handler = RotatingFileHandler(
                self.log_file,
                maxBytes=settings["max_bytes"],
                backupCount=settings["backup_count"],
                encoding="utf-8",
                delay=True,
            )
            file_handler._scenario_handler = "file"
            handlers: list[logging.Handler] = [file_handler]
            if settings["console"]:
                console_handler = logging.StreamHandler()
                console_handler._scenario_handler = "console"
                handlers.append(console_handler)
            for handler in handlers:
                handler.setLevel(logging.NOTSET)
                handler.setFormatter(formatter)
                handler.addFilter(SensitiveDataFilter())
                self.logger.addHandler(handler)
            self.logger.setLevel(settings["level"])
            self.logger.propagate = False
            for module_name, module_level in settings["module_levels"].items():
                logging.getLogger(_resolve_target_logger_name(module_name)).setLevel(module_level)

    def get_logger(self) -> logging.Logger:
        return self.logger

    def get_log_file(self) -> str:
        return self.log_file


logger_instance: Logger | None = None


def _get_instance() -> Logger:
    global logger_instance
    with _INITIALIZATION_LOCK:
        if logger_instance is None:
            logger_instance = Logger()
        return logger_instance


def configure_logging(
    log_dir: str | os.PathLike[str] | None = None,
    *,
    force: bool = False,
) -> logging.Logger:
    """显式初始化应用日志系统；可重复调用，支持强制重载。"""
    global logger_instance
    with _INITIALIZATION_LOCK:
        if force or logger_instance is None or log_dir is not None:
            logger_instance = Logger(log_dir, force=force)
        return logger_instance.get_logger()


def flush_logging() -> None:
    """刷新已挂载的日志处理器缓冲。"""
    root_logger = logging.getLogger(_ROOT_LOGGER_NAME)
    for handler in root_logger.handlers:
        handler.flush()


def shutdown_logging() -> None:
    """刷新并关闭本模块安装的日志处理器。"""
    global logger_instance
    with _INITIALIZATION_LOCK:
        root_logger = logging.getLogger(_ROOT_LOGGER_NAME)
        for handler in root_logger.handlers:
            handler.flush()
        _remove_managed_handlers(root_logger)
        logger_instance = None


def get_logger(name: str | None = None) -> logging.Logger:
    """带模块名时仅返回层次化子 logger（无配置/目录副作用）；无参时保持兼容初始化。"""
    if name is not None:
        return logging.getLogger(_resolve_target_logger_name(name))
    return _get_instance().get_logger()


def get_log_file() -> str:
    return _get_instance().get_log_file()
