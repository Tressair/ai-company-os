from ..config import settings
from .base import ModelAdapter
from .mock import MockAdapter


def get_adapter() -> ModelAdapter:
    if settings.model_mode == "mock":
        return MockAdapter()
    raise NotImplementedError(
        f"MODEL_MODE={settings.model_mode!r} is not available yet. Real model adapters arrive in Phase 2."
    )


__all__ = ["ModelAdapter", "MockAdapter", "get_adapter"]
