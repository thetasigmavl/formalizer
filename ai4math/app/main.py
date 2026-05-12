"""FastAPI application factory for the AI4Math backend."""

from __future__ import annotations

from fastapi import FastAPI

from app.api.access_control import AccessControlMiddleware
from app.api.formalize import router as formalize_router
from app.api.review import router as review_router
from app.core.config import AppSettings, load_settings
from app.core.pipeline import FormalizationPipeline, create_default_pipeline


def create_app(
    pipeline: FormalizationPipeline | None = None,
    settings: AppSettings | None = None,
) -> FastAPI:
    resolved_settings = settings or load_settings()
    app = FastAPI(title="AI4Math API", version="0.1.0")
    app.state.settings = resolved_settings
    app.state.pipeline = pipeline or create_default_pipeline(resolved_settings)
    app.add_middleware(AccessControlMiddleware, settings=resolved_settings)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(formalize_router)
    app.include_router(review_router)
    return app


app = create_app()
