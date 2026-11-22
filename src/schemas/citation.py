"""生成版本中保存的引用文本快照。"""

from pydantic import Field

from schemas.retrieval import RetrievedItem


class CitationSource(RetrievedItem):
    id: str = Field(pattern=r"^c_[0-9a-f]{64}$")
    citation_number: int | None = Field(default=None, ge=1)
