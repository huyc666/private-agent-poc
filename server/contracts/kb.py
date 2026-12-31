"""Response contracts for the core knowledge-base administration APIs."""
from typing import Any

from .common import ContractModel


class VisibleLibrary(ContractModel):
    name: str
    doc_count: int
    chunks: int
    has_vec: bool
    indexed: bool
    stale: bool
    packs: list[str]
    description: str


class VisibleKbResponse(ContractModel):
    libraries: list[VisibleLibrary]
    count: int


class KbCreateResponse(ContractModel):
    ok: bool
    name: str
    message: str


class KbDocument(ContractModel):
    name: str
    size: int
    mtime: int
    chunks: int | None = None


class KbIndexState(ContractModel):
    exists: bool
    size: int
    mtime: int
    stale: bool
    stale_docs: list[str]
    meta: dict[str, Any]


class KbScope(ContractModel):
    name: str
    platform: bool
    status: str
    enabled: bool
    allowed_roles: list[str]
    allowed_departments: list[str]
    knowledge_bases: list[str]


class KbLibrary(ContractModel):
    name: str
    docs: list[KbDocument]
    doc_count: int
    index: KbIndexState
    packs: list[dict[str, Any]]
    active_packs: list[str]
    orphan: bool
    status: str
    status_text: str


class KbInventoryResponse(ContractModel):
    kb_home: str
    libraries: list[KbLibrary]
    declared_missing: list[str]
    supported_exts: list[str]
    scope_packs: list[KbScope]


class KbSearchHit(ContractModel):
    rank: int | None = None
    score: float | None = None
    rrf: float | None = None
    rrf_rank: int | None = None
    rerank_score: float | None = None
    rowid: int
    doc: str
    heading: str = ""
    anchor: dict[str, Any]
    snippet: str
    bm25_rank: int | None = None
    bm25_score: float | None = None
    vector_rank: int | None = None
    vector_score: float | None = None


class KbDocAcl(ContractModel):
    enforced: bool
    allowed_docs: list[str]
    denied_docs: list[str]


class KbSearchPreviewResponse(ContractModel):
    kb: str
    query: str
    terms: list[str]
    mode: str
    top_k: int
    fused: list[KbSearchHit]
    bm25: list[KbSearchHit]
    vector: list[KbSearchHit]
    has_vec: bool
    vector_error: str | None = None
    vec_error: str | None = None
    access: dict[str, Any] | None = None
    doc_acl: KbDocAcl
    reranked: bool
    rerank_error: str | None = None
    elapsed_ms: int
