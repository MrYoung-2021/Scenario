"""稳定来源身份、提示词引用恢复和请求内的流式引用编号。"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from typing import Any

from pydantic import ValidationError

from schemas.citation import CitationSource
from schemas.retrieval import RetrievedItem


UNVERIFIED_CITATION = "〔来源未核验〕"
_MARKER = "[[cite:"
_ANCHOR = re.compile(r"\[\d+\]\(#source-(c_[0-9a-f]{64})\)")


def source_snapshot(item: RetrievedItem) -> dict[str, Any]:
    """相关度和审核状态变化不改变身份；正文或原始出处变化产生新身份。"""
    digest = hashlib.sha256(item.content.encode("utf-8")).hexdigest()
    origin = {key: item.metadata[key] for key in (
        "revision", "chunk_id", "import_id", "name", "location", "side", "id", "k_id",
    ) if key in item.metadata}
    identity = [item.backend, item.category, item.source, item.source_id, digest, origin]
    key = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    snapshot = CitationSource(
        **item.model_dump(), id=f"c_{key}",
    ).model_dump(mode="json")
    snapshot["metadata"].setdefault("content_hash", digest)
    return snapshot


def valid_source(value: dict[str, Any]) -> dict[str, Any] | None:
    """旧标签记录仍可读取，但缺少完整文本时不能作为新引用依据。"""
    try:
        source = CitationSource.model_validate(value)
    except ValidationError:
        return None
    return source.model_dump(mode="json") if source.content.strip() else None


def restore_citation_markers(text: str, sources: list[dict[str, Any]]) -> str:
    """将版本局部编号还原为稳定 ID，不修改持久化的原版本。"""
    available = {source["id"] for value in sources if (source := valid_source(value))}
    return _ANCHOR.sub(
        lambda match: f"[[cite:{match[1]}]]" if match[1] in available else UNVERIFIED_CITATION,
        text,
    )


class CitationStream:
    """每次生成独立收集候选来源，只保存正文实际引用的快照。"""

    def __init__(self) -> None:
        self._available: dict[str, dict[str, Any]] = {}
        self._cited: dict[str, dict[str, Any]] = {}
        self._pending = ""
        self._code_ticks = 0

    def add_source(self, value: dict[str, Any]) -> dict[str, Any] | None:
        source = valid_source(value)
        if source is None or source["id"] in self._available:
            return None
        source["citation_number"] = None
        self._available[source["id"]] = source
        return deepcopy(source)

    @property
    def sources(self) -> list[dict[str, Any]]:
        return deepcopy(list(self._cited.values()))

    def feed(self, delta: str, *, final: bool = False) -> str:
        self._pending += delta
        text = self._pending
        parts: list[str] = []
        index = 0
        while index < len(text):
            char = text[index]
            if char == "`":
                end = index + 1
                while end < len(text) and text[end] == "`":
                    end += 1
                if end == len(text) and not final:
                    break
                ticks = end - index
                if not self._code_ticks:
                    self._code_ticks = ticks
                elif self._code_ticks == ticks:
                    self._code_ticks = 0
                parts.append(text[index:end])
                index = end
                continue
            if not self._code_ticks and char == "[":
                remaining = text[index:]
                if _MARKER.startswith(remaining) and not final:
                    break
                if remaining.startswith(_MARKER):
                    start = index + len(_MARKER)
                    end = start
                    while end < len(text) and (text[end].isascii() and (text[end].isalnum() or text[end] in "_-")):
                        end += 1
                    suffix = text[end:]
                    if (not suffix or suffix == "]") and not final:
                        break
                    closed = suffix.startswith("]]")
                    key = text[start:end]
                    source = self._available.get(key) if closed else None
                    if source is None:
                        parts.append(UNVERIFIED_CITATION)
                    else:
                        if key not in self._cited:
                            self._cited[key] = {**source, "citation_number": len(self._cited) + 1}
                        number = self._cited[key]["citation_number"]
                        parts.append(f"[{number}](#source-{key})")
                    index = end + 2 if closed else end
                    continue
            parts.append(char)
            index += 1
        self._pending = text[index:]
        return "".join(parts)
