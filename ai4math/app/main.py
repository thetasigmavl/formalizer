"""FastAPI application factory for the AI4Math backend."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.access_control import AccessControlMiddleware
from app.api.formalize import router as formalize_router
from app.api.request_context import RequestContextMiddleware
from app.api.review import router as review_router
from app.core.config import AppSettings, load_settings
from app.core.formalize_queue import FormalizeQueueConfig, FormalizeQueueService
from app.core.observability import ObservabilityConfig, configure_observability
from app.core.pipeline import FormalizationPipeline, create_default_pipeline


LOCAL_DEV_CORS_ORIGINS = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:4173",
    "http://localhost:4173",
)


def create_app(
    pipeline: FormalizationPipeline | None = None,
    settings: AppSettings | None = None,
) -> FastAPI:
    resolved_settings = settings or load_settings()
    configure_observability(
        ObservabilityConfig(
            log_level=resolved_settings.log_level,
            structured_logs=resolved_settings.structured_logs,
            include_input_preview=resolved_settings.log_include_input_preview,
        )
    )
    pipeline_instance = pipeline or create_default_pipeline(resolved_settings)
    formalize_queue = (
        FormalizeQueueService(
            pipeline_instance,
            config=FormalizeQueueConfig(
                max_concurrent=resolved_settings.formalize_max_concurrent,
                queue_max_size=resolved_settings.formalize_queue_max_size,
                lease_seconds=resolved_settings.formalize_queue_lease_seconds,
                lease_heartbeat_seconds=(
                    resolved_settings.formalize_queue_lease_heartbeat_seconds
                ),
                poll_seconds=resolved_settings.formalize_queue_poll_seconds,
            ),
        )
        if resolved_settings.async_formalize_enabled
        else None
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            queue = app.state.formalize_queue
            if queue is not None:
                await queue.start()
            yield
        finally:
            queue = app.state.formalize_queue
            if queue is not None:
                await queue.shutdown()
            app.state.pipeline.close()

    app = FastAPI(title="AI4Math API", version="0.1.0", lifespan=lifespan)
    app.state.settings = resolved_settings
    app.state.pipeline = pipeline_instance
    app.state.formalize_queue = formalize_queue
    app.add_middleware(AccessControlMiddleware, settings=resolved_settings)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(LOCAL_DEV_CORS_ORIGINS),
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-AI4Math-API-Key", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
        allow_credentials=False,
    )
    app.add_middleware(RequestContextMiddleware)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(formalize_router)
    app.include_router(review_router)
    return app


app = create_app()
