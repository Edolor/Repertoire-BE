"""
Provider-agnostic LLM contract.

Every consumer codes against `LLMClient` and the dataclasses here. No
file outside `assistant/llm/` may import a vendor SDK. Consumers ask for
LOGICAL model names ("default-chat", "fast-classifier", "default-embed");
the concrete vendor id is an implementation detail of the client.

Sync on purpose: we stream via a sync generator under gunicorn (gthread
workers) + Django StreamingHttpResponse. An async variant can be added
later behind this same interface without touching callers.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Iterator, Optional


@dataclass
class Message:
    role: str  # "user" | "model"
    content: str


@dataclass
class CompletionRequest:
    messages: list[Message]
    model: str = "default-chat"
    system_prompt: Optional[str] = None
    temperature: float = 0.4
    max_tokens: int = 1024
    # Observability only; never sent to the provider.
    request_id: Optional[str] = None
    consumer: Optional[str] = None


@dataclass
class CompletionChunk:
    text: str = ""
    finish_reason: Optional[str] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None


@dataclass
class EmbedResult:
    vector: list[float] = field(default_factory=list)


class LLMClient(ABC):
    @abstractmethod
    def stream(self, req: CompletionRequest) -> Iterator[CompletionChunk]:
        """Yield partial chunks. The last chunk carries token counts."""

    def complete(self, req: CompletionRequest) -> str:
        """Non-streaming convenience: drains stream() and concatenates."""
        return "".join(c.text for c in self.stream(req))

    @abstractmethod
    def embed(
        self,
        text: str,
        model: str = "default-embed",
        task_type: Optional[str] = None,
        title: Optional[str] = None,
    ) -> EmbedResult:
        """task_type is RETRIEVAL_DOCUMENT for indexed text (with its
        title) or RETRIEVAL_QUERY for a question. None leaves it unset."""

    @abstractmethod
    def list_models(self) -> list[str]:
        """Concrete model ids the provider exposes (for verification)."""
