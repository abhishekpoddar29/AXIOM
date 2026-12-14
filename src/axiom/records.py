"""Application identities and exact sources; SDK continuation stays in its checkpointer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def readable_text(content: str | list) -> str:
    if isinstance(content, str):
        return content
    return "".join(
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") in {"text", "output_text"}
        and isinstance(block.get("text"), str)
    )


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    root: str | None
    source_revision: int
    created_at: str


@dataclass(frozen=True)
class Chat:
    id: str
    project_id: str | None
    title: str
    thread_id: str
    created_at: str


@dataclass(frozen=True)
class ChatDeletion:
    chat_id: str
    thread_id: str
    completed_at: str | None


@dataclass(frozen=True)
class ProjectDeletion:
    project_id: str
    chats: tuple[ChatDeletion, ...]
    completed_at: str | None


@dataclass(frozen=True)
class Run:
    id: str
    submission_id: str
    chat_id: str
    project_id: str | None
    thread_id: str
    selection: dict[str, Any]
    status: str
    user_source_id: str
    created_at: str
    outcome: dict[str, Any] = field(default_factory=dict)
    order: int = 0


@dataclass(frozen=True)
class Source:
    id: str
    run_id: str
    chat_id: str
    project_id: str | None
    ordinal: int
    role: str
    content: str | list
    metadata: dict[str, Any]
    digest: str
    revision: int = 1
    state: str = "active"


@dataclass(frozen=True)
class HistoryScope:
    chat_id: str
    project_id: str | None
    epoch: int
    run_id: str | None = None


@dataclass(frozen=True)
class WorkspaceBinding:
    project_id: str
    revision: int
    payload: dict[str, Any]


@dataclass(frozen=True)
class WorkspaceOperation:
    id: str
    run_id: str
    chat_id: str
    project_id: str
    tool_call_id: str
    kind: str
    payload: dict[str, Any]
    status: str
    receipt: dict[str, Any]


@dataclass(frozen=True)
class ReferenceBinding:
    project_id: str
    revision: int
    operation_id: str
    path: str
    digest: str
    identity: Any
    source_id: str
    workspace_revision: int


@dataclass(frozen=True)
class KnowledgeRecord:
    id: str
    project_id: str
    batch_id: str
    kind: str
    content: str
    status: str
    source_ids: tuple[str, ...]
    source_revisions: dict[str, int]
    publication_seq: int
    created_at: str
    supersedes_id: str | None = None


@dataclass(frozen=True)
class MemoryState:
    project_id: str
    cursor_seq: int
    publication_seq: int
    last_extracted_epoch: int
    last_status: str
    last_error: str | None
    updated_at: str


@dataclass(frozen=True)
class MemoryBatch:
    id: str
    project_id: str
    from_seq: int
    to_seq: int
    history_epoch: int
    baseline_pub_seq: int
    schema_version: str
    model_selection: dict[str, Any]
    candidates: tuple[dict[str, Any], ...]
    status: str
    publication_seq: int | None
    error: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class CandidateWorkspace:
    id: str
    project_id: str
    chat_id: str
    thread_id: str
    workspace_revision: int
    root_identity: Any
    base_manifest: dict[str, Any]
    candidate_digest: str
    container_id: str | None
    status: str
    apply_progress: dict[str, Any]
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class CandidateCheck:
    id: str
    candidate_id: str
    run_id: str
    candidate_digest: str
    settled_digest: str
    layer: str
    command: str
    network_mode: str
    image: str
    exit_code: int | None
    passed: bool
    output_excerpt: str
    mutated_files: dict[str, list[str]]
    keyframes: tuple[dict[str, Any], ...]
    duration_ms: int
    created_at: str
