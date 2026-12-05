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
