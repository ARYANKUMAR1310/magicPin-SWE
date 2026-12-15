"""Root entrypoint exposing both `bot.app` (FastAPI) and `bot.compose(...)`."""

from app.engine.composer import compose
from app.main import app

__all__ = ["app", "compose"]
