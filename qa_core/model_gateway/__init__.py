from .base import ChatMessage, CompletionResponse, GatewayError, ModelCapabilities, PrivacyViolation, Role
from .config import GatewayConfig, load_config
from .gateway import ModelGateway, wrap_untrusted


def gateway_if_reachable(use_llm: bool = True) -> ModelGateway | None:
    """The configured gateway when at least one model provider answers; None means deterministic tiers only."""
    if not use_llm:
        return None
    gw = ModelGateway(load_config())
    return gw if any(gw.health().values()) else None


__all__ = [
           "ChatMessage",
           "CompletionResponse",
           "GatewayConfig",
           "GatewayError",
           "ModelCapabilities",
           "ModelGateway",
           "PrivacyViolation",
           "Role",
           "gateway_if_reachable",
           "load_config",
           "wrap_untrusted",
]
