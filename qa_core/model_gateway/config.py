"""Gateway configuration: providers, role routing, workspace/env overrides, privacy mode."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field

from qa_core.paths import DATA

from .base import Role

DEFAULT_CONFIG = DATA / "config" / "models.yaml"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}


class ProviderConfig(BaseModel):
    type: str  # ollama | openai_compat
    base_url: str
    api_key_env: str | None = None
    concurrency: int = 1
    structured_output: bool = True
    context_length: int | None = None
    local: bool | None = None  # explicit override; otherwise derived from base_url host

    def is_local(self) -> bool:
        if self.local is not None:
            return self.local
        host = urlparse(self.base_url).hostname or ""
        return host in LOCAL_HOSTS or host.startswith(("10.", "192.168."))


class RouteConfig(BaseModel):
    provider: str
    model: str
    num_ctx: int | None = None
    think: bool | None = None
    temperature: float = 0.1


class GatewayConfig(BaseModel):
    default_provider: str
    providers: dict[str, ProviderConfig]
    roles: dict[Role, RouteConfig]
    workspace_overrides: dict[str, dict[Role, RouteConfig]] = Field(default_factory=dict)
    local_only: bool = False
    cache: bool = True

    def route(self, role: Role, workspace: str | None = None) -> RouteConfig:
        env = os.environ.get(f"QA_MODEL_{role.value.upper()}")
        if env and "/" in env:
            provider, model = env.split("/", 1)
            # an override moves the role to another provider or model; the role's settings (context, thinking) stay
            base = self.roles.get(role)
            return base.model_copy(update={"provider": provider, "model": model}) if base else RouteConfig(provider=provider, model=model)
        if workspace and workspace in self.workspace_overrides and role in self.workspace_overrides[workspace]:
            return self.workspace_overrides[workspace][role]
        if role not in self.roles:
            raise KeyError(f"no route for role {role}")
        return self.roles[role]


def load_config(path: Path | None = None) -> GatewayConfig:
    p = path or DEFAULT_CONFIG
    raw = yaml.safe_load(p.read_text())
    cfg = GatewayConfig.model_validate(raw)
    # deploy-time endpoint per provider: QA_<PROVIDER>_BASE_URL (e.g. QA_SHARED_BASE_URL, QA_LOCAL_OLLAMA_BASE_URL)
    for name, prov in cfg.providers.items():
        url = os.environ.get(f"QA_{name.upper().replace('-', '_')}_BASE_URL")
        if url:
            prov.base_url = url
    if os.environ.get("QA_LOCAL_ONLY") in {"1", "true", "yes"}:
        cfg.local_only = True
    return cfg
