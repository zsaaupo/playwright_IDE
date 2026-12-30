from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .credentials import Credential
    from .protocol import WorkspaceProtocol


class ProviderProblem(Exception):
    pass


@dataclass(frozen=True)
class Provider:
    stream: Callable[[str, str, str, Credential], AsyncIterator[tuple[str, str | dict]]]
    key_label: str
    setup_hint: str
    key_url: str
    credential_prefixes: tuple[str, ...]
    validate_token: Callable[[str], str | None] | None = None
    check_timeout: int = 60
    generation_timeout: int = 300
    qa_protocol: type[WorkspaceProtocol] | None = None
    workspace_protocol: type[WorkspaceProtocol] | None = None
