"""应用日志配置契约。"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


LogLevelName = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LogFormatName = Literal["text", "jsonl"]


class LoggingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    directory: str = "logs"
    filename: str = "scenario_agent.log"
    level: LogLevelName = "INFO"
    console: bool = Field(default=True, strict=True)
    format: LogFormatName = "text"
    max_bytes: int = Field(default=10 * 1024 * 1024, gt=0, strict=True)
    backup_count: int = Field(default=5, gt=0, strict=True)
    module_levels: dict[str, LogLevelName] = Field(default_factory=dict)

    @field_validator("directory")
    @classmethod
    def validate_directory(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("日志 directory 不能为空")
        return text

    @field_validator("filename")
    @classmethod
    def validate_filename(cls, value: str) -> str:
        if not value or Path(value).name != value:
            raise ValueError("日志 filename 必须是文件名，目录通过 directory 指定")
        return value

    @field_validator("level", mode="before")
    @classmethod
    def normalize_level(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("format", mode="before")
    @classmethod
    def normalize_format(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("module_levels", mode="before")
    @classmethod
    def normalize_module_levels(cls, value: object) -> object:
        if value is None:
            return {}
        if isinstance(value, dict):
            return {
                str(key).strip(): str(item).strip().upper() if isinstance(item, str) else item
                for key, item in value.items()
            }
        return value
