import io
import json
import logging
from pathlib import Path
import sys

import pytest
from pydantic import ValidationError

from schemas.logging_config import LoggingConfig
from utils import logger as logger_module
from utils.logger import (
    SensitiveDataFilter,
    bind_log_context,
    configure_logging,
    get_log_context,
    get_logger,
    log_event,
    redact_sensitive_text,
)


def test_redaction_covers_configured_model_key_environment(monkeypatch):
    monkeypatch.setitem(logger_module.models_conf, "mini_model", {"api_key_env": "CUSTOM_CREDENTIAL"})
    monkeypatch.setenv("CUSTOM_CREDENTIAL", "synthetic-custom-credential")
    assert redact_sensitive_text("provider rejected synthetic-custom-credential") == "provider rejected [REDACTED]"


def test_redaction_covers_query_key_and_skips_short_env_values(monkeypatch):
    monkeypatch.setitem(logger_module.models_conf, "mini_model", {"api_key_env": "SHORT_KEY"})
    monkeypatch.setenv("SHORT_KEY", "ok")
    text = "GET https://restapi.amap.com/v3/assistant/inputtips?keywords=x&key=amap-secret-value&output=json ok"
    redacted = redact_sensitive_text(text)
    assert "amap-secret-value" not in redacted
    assert "&key=[REDACTED]&" in redacted
    assert redacted.endswith(" ok")


def test_exception_chain_cached_exception_and_stack_are_redacted():
    try:
        try:
            raise ValueError("password=inner-credential")
        except ValueError as cause:
            raise RuntimeError('{"api_key": "outer-credential"}') from cause
    except RuntimeError:
        record = logging.LogRecord("error-test", logging.ERROR, __file__, 1, "failed", (), sys.exc_info())
    record.stack_info = "stack Authorization: Bearer stack-credential"
    # 模拟另一个 formatter 已经生成过未脱敏异常文本。
    logging.Formatter().format(record)
    SensitiveDataFilter().filter(record)
    first = logging.Formatter().format(record)
    SensitiveDataFilter().filter(record)
    second = logging.Formatter().format(record)
    assert first == second
    assert "inner-credential" not in first
    assert "outer-credential" not in first
    assert "stack-credential" not in first
    assert "ValueError" in first and "RuntimeError" in first and "Traceback" in first


@pytest.fixture
def isolated_application_logger(tmp_path, monkeypatch):
    logger = logging.getLogger("ScenarioAgent")
    handlers, filters = logger.handlers[:], logger.filters[:]
    level, propagate = logger.level, logger.propagate
    logger.handlers.clear()
    logger.filters.clear()
    monkeypatch.setattr(logger_module, "logger_instance", None)
    monkeypatch.setenv("SCENARIO_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("SCENARIO_LOG_LEVEL", raising=False)
    monkeypatch.delenv("SCENARIO_LOG_FORMAT", raising=False)
    monkeypatch.delenv("SCENARIO_LOG_CONFIG", raising=False)
    try:
        yield logger
    finally:
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()
        logger.handlers[:] = handlers
        logger.filters[:] = filters
        logger.setLevel(level)
        logger.propagate = propagate


def test_application_logs_once_and_redacts_file_console_and_child_logger(
    isolated_application_logger, monkeypatch
):
    stream, root_stream = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    root_handler = logging.StreamHandler(root_stream)
    logging.getLogger().addHandler(root_handler)
    try:
        logger = logger_module.get_logger()
        try:
            raise RuntimeError("Authorization: Bearer example-credential")
        except RuntimeError:
            logger.exception("operation_failed")
        logging.getLogger("ScenarioAgent.child").error("password=child-credential")
        for handler in logger.handlers:
            handler.flush()
        file_text = Path(logger_module.get_log_file()).read_text(encoding="utf-8")
    finally:
        logging.getLogger().removeHandler(root_handler)
        root_handler.close()
    assert root_stream.getvalue() == ""
    for output in (stream.getvalue(), file_text):
        assert output.count("operation_failed") == 1
        assert "example-credential" not in output
        assert "child-credential" not in output
        assert "RuntimeError" in output


def test_logging_config_defaults_and_validation():
    cfg = LoggingConfig.model_validate({"level": "debug", "format": "JSONL", "module_levels": {"rag.rag": "warning"}})
    assert cfg.directory == "logs"
    assert cfg.level == "DEBUG"
    assert cfg.format == "jsonl"
    assert cfg.module_levels == {"rag.rag": "WARNING"}
    with pytest.raises(ValidationError):
        LoggingConfig.model_validate({"format": "xml"})
    with pytest.raises(ValidationError):
        LoggingConfig.model_validate({"max_bytes": 0})
    with pytest.raises(ValidationError):
        LoggingConfig.model_validate({"filename": "nested/app.log"})


def test_named_logger_has_no_import_side_effects_and_supports_jsonl_and_module_levels(
    isolated_application_logger, tmp_path, monkeypatch
):
    log_dir = tmp_path / "custom-logs"
    monkeypatch.setenv("SCENARIO_LOG_DIR", str(log_dir))
    child = get_logger("src.services.sample_service")
    assert child.name == "ScenarioAgent.services.sample_service"
    assert not log_dir.exists()
    assert logger_module.logger_instance is None

    config_file = tmp_path / "logging.yml"
    config_file.write_text(
        "directory: logs\n"
        "filename: app.jsonl\n"
        "level: INFO\n"
        "console: false\n"
        "format: jsonl\n"
        "module_levels:\n"
        "  services.sample_service: DEBUG\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SCENARIO_LOG_CONFIG", str(config_file))
    configure_logging(force=True)
    try:
        assert child.getEffectiveLevel() == logging.DEBUG
        with bind_log_context(request_id="req-123", scenario_id="scen-9"):
            log_event(
                child,
                logging.DEBUG,
                "sample_event",
                scenario_id="scen-override",
                meta={"token": "secret-xyz", "count": 2},
            )
        logger_module.flush_logging()
        line = Path(logger_module.get_log_file()).read_text(encoding="utf-8").strip().splitlines()[-1]
        payload = json.loads(line)
        assert payload["event"] == "sample_event"
        assert payload["fields"]["request_id"] == "req-123"
        assert payload["fields"]["scenario_id"] == "scen-override"
        assert "secret-xyz" not in line
    finally:
        logging.getLogger("ScenarioAgent.services.sample_service").setLevel(logging.NOTSET)


def test_bind_log_context_nested_restore_and_explicit_override():
    assert get_log_context() == {}
    with bind_log_context(request_id="req-1", scenario_id="scen-1"):
        assert get_log_context() == {"request_id": "req-1", "scenario_id": "scen-1"}
        with bind_log_context(scenario_id="scen-2", step="task"):
            assert get_log_context() == {"request_id": "req-1", "scenario_id": "scen-2", "step": "task"}
        assert get_log_context() == {"request_id": "req-1", "scenario_id": "scen-1"}
    assert get_log_context() == {}

