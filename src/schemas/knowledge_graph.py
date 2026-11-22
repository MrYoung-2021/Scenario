"""只读图谱配置与查询契约。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCOPES = ('environment', 'red_formation', 'blue_formation', 'red_weapon', 'blue_weapon', 'red_task', 'blue_task')


class Limits(BaseModel):
    model_config = ConfigDict(extra='forbid')
    default_nodes: int = Field(200, ge=1, le=500)
    max_nodes: int = Field(500, ge=1, le=500)
    default_edges: int = Field(400, ge=1, le=1000)
    max_edges: int = Field(1000, ge=1, le=1000)
    max_depth: int = Field(2, ge=1, le=2)
    search_page_size: int = Field(20, ge=1, le=100)
    search_max_page_size: int = Field(100, ge=1, le=100)
    cache_ttl_seconds: float = Field(30, gt=0, le=3600)
    max_cached_sources: int = Field(2, ge=1, le=2)
    read_timeout_seconds: float = Field(60, gt=0, le=60)
    max_parallel_reads: int = Field(2, ge=1, le=2)
    max_file_bytes: int = Field(1073741824, ge=1, le=1073741824)


class Source(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,64}$')
    label: str = Field(min_length=1, max_length=100)
    provider: str = 'file'
    working_dir: str | None = None
    scope: Literal['environment', 'red_formation', 'blue_formation', 'red_weapon', 'blue_weapon', 'red_task', 'blue_task'] | None = None
    metadata_version: int = 1


class GraphConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool = True
    mode: Literal['legacy', 'unified'] = 'unified'
    default_source_id: str = 'unified'
    limits: Limits = Field(default_factory=Limits)
    legacy_sources: list[Source] = Field(default_factory=list, max_length=7)
    unified_source: Source = Field(default_factory=lambda: Source(source_id='unified', label='统一知识库'))

    @model_validator(mode='after')
    def validate_sources(self):
        ids = [s.source_id for s in self.legacy_sources]
        if len(ids) != len(set(ids)):
            raise ValueError('数据源 ID 重复')
        for default, maximum in ((self.limits.default_nodes, self.limits.max_nodes), (self.limits.default_edges, self.limits.max_edges), (self.limits.search_page_size, self.limits.search_max_page_size)):
            if default > maximum:
                raise ValueError('默认限量不得超过上限')
        return self


class NodeSummary(BaseModel):
    id: str
    label: str
    entity_type: str


class EdgeSummary(BaseModel):
    id: str
    source: str
    target: str
    label: str
    directed: bool


class GraphResponse(BaseModel):
    source_id: str
    source_revision: str
    nodes: list[NodeSummary]
    edges: list[EdgeSummary]
    displayed_nodes: int
    displayed_edges: int
    truncated: bool
    truncation_reasons: list[Literal['node_limit', 'edge_limit']]
    selection: dict
    observed_at: str
    stale: bool
    warnings: list[str] = Field(default_factory=list)


class SearchResponse(BaseModel):
    items: list[NodeSummary]
    next_cursor: str | None
    source_revision: str
