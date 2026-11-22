"""Single-value classification and versioned import commands."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt

Category = Literal['environment', 'formation', 'weapon', 'task']
Side = Literal['red', 'blue', 'shared', 'unknown']


class Command(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(ge=1)


class ReanalyzeCommand(Command):
    request_id: str = Field(min_length=1, max_length=160)


class DocumentConfiguration(BaseModel):
    model_config = ConfigDict(extra='forbid')
    document_id: str
    classification_mode: Literal['auto', 'manual']
    # auto: per-field fallback; manual: applies to every chunk in the document.
    category: Category
    side: Side


class StartCommand(Command):
    documents: list[DocumentConfiguration] = Field(min_length=1, max_length=20)
    preview_before_build: bool = False


class ChunkEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    chunk_id: str
    category: Category | None = None
    side: Side | None = None
    excluded: bool = False


class EditCommand(Command):
    edits: list[ChunkEdit] = Field(min_length=1, max_length=200)


class ContinueCommand(Command):
    accept_partial_documents: list[str] = Field(default_factory=list, max_length=20)
    excluded_documents: list[str] = Field(default_factory=list, max_length=20)


class ProbeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    query: str = Field(min_length=1, max_length=2000)
    revision: str | None = Field(default=None, pattern=r'^rev_[a-f0-9]{32}$')
    category: Category | None = None
    side: Literal['red', 'blue', 'shared', 'unknown', 'all'] = 'all'
    include_shared: bool = True
    top_k: int = Field(default=5, ge=1, le=50)


class Classification(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)
    category: Category | None
    side: Side
    confidence: float = Field(ge=0, le=1)
    category_score: float | None = Field(default=None, ge=0, le=1)
    side_score: float | None = Field(default=None, ge=0, le=1)
    classification_evidence: dict | None = None
    reason: str = Field(max_length=1000)
    split_offsets: list[StrictInt] = Field(default_factory=list, max_length=8)
