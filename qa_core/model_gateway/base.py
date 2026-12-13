"""Provider-agnostic model contracts. Agents import only ModelGateway, never a provider."""
from __future__ import annotations

from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, Field


class Role(StrEnum):
    REASONING = "reasoning"
    CODE = "code"
    CLASSIFIER = "classifier"
    EMBEDDING = "embedding"
    VISION = "vision"
    AUDITOR = "auditor"


class ModelCapabilities(BaseModel):
    provider: str
    model: str
    context_length: int | None = None
    structured_output: bool = False
    tool_calling: bool = False
    vision: bool = False
    embedding: bool = False
    tokens_per_second: float | None = None
    family: str | None = None
    parameter_size: str | None = None
    quantization: str | None = None


class ChatMessage(BaseModel):
    role: str  # system | user | assistant
    content: str
    untrusted: bool = False  # content from repos/PRs/docs/tools; wrapped by the gateway
    images: list[str] = []   # base64 PNG/JPEG for vision roles (verifier v2); providers without vision ignore the request upstream


class CompletionRequest(BaseModel):
    model: str
    messages: list[ChatMessage]
    json_schema: dict[str, Any] | None = None
    temperature: float = 0.1
    max_tokens: int | None = None
    num_ctx: int | None = None
    think: bool | None = None


class CompletionResponse(BaseModel):
    text: str
    model: str
    provider: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int = 0
    cached: bool = False
    raw: dict[str, Any] = Field(default_factory=dict)


class Provider(Protocol):
    name: str
    base_url: str

    def list_models(self) -> list[str]: ...
    def capabilities(self, model: str) -> ModelCapabilities: ...
    def complete(self, req: CompletionRequest) -> CompletionResponse: ...
    def embed(self, model: str, texts: list[str]) -> list[list[float]]: ...
    def healthy(self) -> bool: ...


class GatewayError(RuntimeError):
    pass


class PrivacyViolation(GatewayError):
    """Raised when local-only mode is on and a provider is not local."""
