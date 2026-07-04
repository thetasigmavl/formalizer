from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app.api.request_context import REQUEST_ID_HEADER
from app.core.config import AppSettings, ConfigurationError, load_settings
from app.core.formalize_queue import FormalizeQueueConfig, FormalizeQueueService
from app.core.observability import (
    LOGGER_NAME,
    JsonLogFormatter,
    ObservabilityConfig,
    configure_observability,
    input_preview,
    log_event,
    redact,
)
from app.core.pipeline import FormalizationInput, FormalizationPipeline
from app.db.repositories import SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory, init_db
from app.llm.client import LLMClient
from app.llm.mock_provider import MockLLMProvider
from tests.test_api_access_control import FakeRedis, redis_limiter_factory
from tests.test_formalize_api import build_test_client, passing_lean_checker
from tests.test_formalize_queue import passing_lean_checker as queue_passing_lean_checker


SECRET_PRODUCT_KEY = "product-secret-for-logs"
SECRET_OPENAI_KEY = "sk-fakeproviderkey1234567890"
REDIS_SECRET_URL = "redis://default:redis-password@redis.example:6379/0"
FULL_PROBLEM = "The full private problem text should not appear in logs by default."


class ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[str] = []
        self.setFormatter(JsonLogFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(self.format(record))


class CapturedLogs:
    def __init__(self, *, include_input_preview: bool = False) -> None:
        self.handler = ListLogHandler()
        self.logger = logging.getLogger(LOGGER_NAME)
        self.previous_handlers = list(self.logger.handlers)
        self.previous_level = self.logger.level
        self.previous_propagate = self.logger.propagate
        self.include_input_preview = include_input_preview

    def __enter__(self) -> "CapturedLogs":
        self.logger.handlers = [self.handler]
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False
        configure_observability(
            ObservabilityConfig(
                log_level="DEBUG",
                structured_logs=True,
                include_input_preview=self.include_input_preview,
            )
        )
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[no-untyped-def]
        self.logger.handlers = self.previous_handlers
        self.logger.setLevel(self.previous_level)
        self.logger.propagate = self.previous_propagate
        configure_observability(ObservabilityConfig())

    @property
    def text(self) -> str:
        return "\n".join(self.handler.records)

    @property
    def events(self) -> list[dict]:
        return [json.loads(line) for line in self.handler.records]

    def by_event(self, event: str) -> list[dict]:
        return [payload for payload in self.events if payload.get("event") == event]


class ObservabilityTests(unittest.TestCase):
    def test_request_gets_x_request_id_response_header_and_logs_lifecycle(self) -> None:
        asyncio.run(self._test_request_gets_x_request_id_response_header_and_logs_lifecycle())

    async def _test_request_gets_x_request_id_response_header_and_logs_lifecycle(
        self,
    ) -> None:
        client, _provider = build_test_client()

        with CapturedLogs() as logs:
            async with client:
                response = await client.get("/health")

        request_id = response.headers.get(REQUEST_ID_HEADER)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(request_id)
        self.assertIn("request_started", [event["event"] for event in logs.events])
        completed = logs.by_event("request_completed")[-1]
        self.assertEqual(completed["request_id"], request_id)
        self.assertEqual(completed["details"]["path"], "/health")
        self.assertEqual(completed["details"]["status_code"], 200)
        self.assertNotIn("?", logs.text)

    def test_supplied_valid_request_id_is_preserved(self) -> None:
        asyncio.run(self._test_supplied_valid_request_id_is_preserved())

    async def _test_supplied_valid_request_id_is_preserved(self) -> None:
        client, _provider = build_test_client()
        supplied = "req-valid-123"

        with CapturedLogs() as logs:
            async with client:
                response = await client.get(
                    "/health",
                    headers={REQUEST_ID_HEADER: supplied},
                )

        self.assertEqual(response.headers.get(REQUEST_ID_HEADER), supplied)
        self.assertTrue(
            all(
                event.get("request_id") == supplied
                for event in logs.events
                if event["event"].startswith("request_")
            )
        )

    def test_invalid_or_too_long_request_id_is_replaced(self) -> None:
        asyncio.run(self._test_invalid_or_too_long_request_id_is_replaced())

    async def _test_invalid_or_too_long_request_id_is_replaced(self) -> None:
        client, _provider = build_test_client()
        supplied = "bad request id " + ("x" * 90)

        with CapturedLogs():
            async with client:
                response = await client.get(
                    "/health",
                    headers={REQUEST_ID_HEADER: supplied},
                )

        returned = response.headers.get(REQUEST_ID_HEADER)
        self.assertTrue(returned)
        self.assertNotEqual(returned, supplied)
        self.assertLessEqual(len(returned or ""), 64)

    def test_post_formalize_logs_enqueue_without_full_problem_by_default(self) -> None:
        asyncio.run(self._test_post_formalize_logs_enqueue_without_full_problem_by_default())

    async def _test_post_formalize_logs_enqueue_without_full_problem_by_default(
        self,
    ) -> None:
        client, _provider = build_test_client()

        with CapturedLogs() as logs:
            async with client:
                response = await client.post(
                    "/formalize",
                    json={"problem": FULL_PROBLEM},
                )
                task_id = response.json()["task_id"]
                queue = getattr(client._transport.app.state, "formalize_queue", None)
                if queue is not None:
                    await queue.wait_until_idle()

        self.assertEqual(response.status_code, 200)
        enqueue_events = logs.by_event("formalize_enqueued")
        self.assertTrue(enqueue_events)
        self.assertEqual(enqueue_events[-1]["task_id"], task_id)
        self.assertNotIn(FULL_PROBLEM, logs.text)
        self.assertNotIn("problem_preview", logs.text)

    def test_post_formalize_preview_flag_logs_short_redacted_preview(self) -> None:
        asyncio.run(
            self._test_post_formalize_preview_flag_logs_short_redacted_preview()
        )

    async def _test_post_formalize_preview_flag_logs_short_redacted_preview(
        self,
    ) -> None:
        secret_problem = (
            "A" * 80
            + f" api_key={SECRET_OPENAI_KEY} "
            + "B" * 120
        )
        client, _provider = build_test_client(
            settings=AppSettings(log_include_input_preview=True)
        )

        with CapturedLogs(include_input_preview=True) as logs:
            async with client:
                response = await client.post(
                    "/formalize",
                    json={"problem": secret_problem},
                )
                queue = getattr(client._transport.app.state, "formalize_queue", None)
                if queue is not None:
                    await queue.wait_until_idle()

        self.assertEqual(response.status_code, 200)
        enqueue = logs.by_event("formalize_enqueued")[-1]
        preview = enqueue["details"].get("problem_preview")
        self.assertIsInstance(preview, str)
        self.assertLessEqual(len(preview), 120)
        self.assertIn("[REDACTED]", preview)
        self.assertNotIn(SECRET_OPENAI_KEY, logs.text)
        self.assertNotIn(secret_problem, logs.text)

    def test_queue_worker_logs_claim_complete_and_fail(self) -> None:
        asyncio.run(self._test_queue_worker_logs_claim_complete_and_fail())

    async def _test_queue_worker_logs_claim_complete_and_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = make_repository(tmp_dir)
            pipeline = FormalizationPipeline(
                repository=repository,
                llm_client=LLMClient(MockLLMProvider()),
                lean_checker=queue_passing_lean_checker,
            )
            queue = make_queue(pipeline)

            with CapturedLogs() as logs:
                await queue.submit(
                    FormalizationInput(
                        problem="The sum of the first n odd numbers is n squared."
                    )
                )
                await queue.wait_until_idle()
                await queue.shutdown()

            self.assertTrue(logs.by_event("formalize_queue_claimed"))
            self.assertTrue(logs.by_event("formalize_queue_completed"))
            completed_stages = {
                event.get("stage")
                for event in logs.by_event("pipeline_stage_completed")
            }
            self.assertEqual(
                completed_stages,
                {
                    "canonicalize",
                    "normalize",
                    "retrieval",
                    "formalize",
                    "lean_check",
                    "validation",
                    "persistence",
                },
            )

        class CrashingPipeline(FormalizationPipeline):
            def run_existing_task(self, task):  # type: ignore[no-untyped-def]
                raise RuntimeError("worker boom")

        with tempfile.TemporaryDirectory() as tmp_dir:
            repository, _session_factory = make_repository(tmp_dir)
            crashing_pipeline = CrashingPipeline(
                repository=repository,
                llm_client=LLMClient(MockLLMProvider()),
                lean_checker=queue_passing_lean_checker,
            )
            queue = make_queue(crashing_pipeline)

            with CapturedLogs() as logs:
                await queue.submit(FormalizationInput(problem="safe test problem"))
                await queue.wait_until_idle()
                await queue.shutdown()

            failed = logs.by_event("formalize_queue_failed")
            self.assertTrue(failed)
            self.assertEqual(failed[-1]["stage"], "worker")
            self.assertEqual(failed[-1]["error_type"], "worker_error")

    def test_queue_full_logs_event_and_preserves_503_schema(self) -> None:
        asyncio.run(self._test_queue_full_logs_event_and_preserves_503_schema())

    async def _test_queue_full_logs_event_and_preserves_503_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            database_url = f"sqlite:///{Path(tmp_dir) / 'queue.sqlite3'}"
            engine = create_database_engine(database_url)
            init_db(engine)
            session_factory = create_session_factory(engine)
            repository = SqlAlchemyFormalizationRepository(session_factory)
            pipeline = FormalizationPipeline(
                repository=repository,
                llm_client=LLMClient(MockLLMProvider()),
                lean_checker=passing_lean_checker,
            )
            for _index in range(2):
                task = pipeline.create_task(
                    FormalizationInput(problem="queued job"),
                )
                repository.enqueue_formalize_task(task.task_id)

            queue = FormalizeQueueService(
                pipeline,
                config=FormalizeQueueConfig(
                    max_concurrent=1,
                    queue_max_size=1,
                    lease_seconds=30,
                    poll_seconds=0.01,
                ),
            )
            from app.main import create_app

            app = create_app(
                pipeline=pipeline,
                settings=AppSettings(
                    async_formalize_enabled=True,
                    formalize_max_concurrent=1,
                    formalize_queue_max_size=1,
                    formalize_queue_poll_seconds=0.01,
                ),
            )
            app.state.formalize_queue = queue
            transport = httpx.ASGITransport(app=app)

            with CapturedLogs() as logs:
                async with httpx.AsyncClient(
                    transport=transport,
                    base_url="http://testserver",
                ) as client:
                    response = await client.post(
                        "/formalize",
                        json={"problem": "new queued job"},
                    )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {"detail": "The formalization queue is full. Please try again later."},
        )
        self.assertTrue(logs.by_event("formalize_queue_full"))

    def test_rate_limit_blocked_logs_backend_and_digest_only(self) -> None:
        asyncio.run(self._test_rate_limit_blocked_logs_backend_and_digest_only())

    async def _test_rate_limit_blocked_logs_backend_and_digest_only(self) -> None:
        client, _provider = build_test_client(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(SECRET_PRODUCT_KEY,),
                rate_limit_enabled=True,
                rate_limit_requests_per_minute=1,
                rate_limit_burst=1,
            )
        )
        headers = {"X-AI4Math-API-Key": SECRET_PRODUCT_KEY}

        with CapturedLogs() as logs:
            async with client:
                first = await client.post(
                    "/formalize",
                    headers=headers,
                    json={"problem": "The sum of the first n odd numbers is n squared."},
                )
                limited = await client.get(
                    f"/formalize/{first.json()['task_id']}",
                    headers=headers,
                )
                queue = getattr(client._transport.app.state, "formalize_queue", None)
                if queue is not None:
                    await queue.wait_until_idle()

        self.assertEqual(limited.status_code, 429)
        blocked = logs.by_event("rate_limit_blocked")
        self.assertTrue(blocked)
        self.assertEqual(blocked[-1]["details"]["backend"], "memory")
        self.assertIn("identity_digest", blocked[-1]["details"])
        self.assertNotIn(SECRET_PRODUCT_KEY, logs.text)

    def test_redis_backend_unavailable_logs_503_without_redis_url_password(self) -> None:
        asyncio.run(
            self._test_redis_backend_unavailable_logs_503_without_redis_url_password()
        )

    async def _test_redis_backend_unavailable_logs_503_without_redis_url_password(
        self,
    ) -> None:
        fake_redis = FakeRedis(fail=True)
        client, _provider = build_test_client(
            settings=AppSettings(
                require_api_key=True,
                product_api_keys=(SECRET_PRODUCT_KEY,),
                rate_limit_enabled=True,
                rate_limit_backend="redis",
                redis_url=REDIS_SECRET_URL,
            )
        )

        with patch(
            "app.api.rate_limit.RedisRateLimiter.from_url",
            side_effect=redis_limiter_factory(fake_redis),
        ):
            with CapturedLogs() as logs:
                async with client:
                    response = await client.post(
                        "/formalize",
                        headers={"X-AI4Math-API-Key": SECRET_PRODUCT_KEY},
                        json={"problem": "safe problem"},
                    )

        self.assertEqual(response.status_code, 503)
        unavailable = logs.by_event("rate_limit_backend_unavailable")
        self.assertTrue(unavailable)
        self.assertNotIn("redis-password", logs.text)
        self.assertNotIn(REDIS_SECRET_URL, logs.text)
        self.assertNotIn(SECRET_PRODUCT_KEY, logs.text)

    def test_redaction_removes_secret_values(self) -> None:
        payload = {
            "OPENAI_API_KEY": SECRET_OPENAI_KEY,
            "X-AI4Math-API-Key": SECRET_PRODUCT_KEY,
            "Authorization": "Bearer raw-authorization-token",
            "Cookie": "session=secret-cookie",
            "redis_url": REDIS_SECRET_URL,
            "request_max_tokens": 2048,
            "max_tokens": 2048,
            "auth_token": "secret-auth-token",
            "nested": {"password": "db-password"},
        }

        redacted = redact(payload)
        rendered = json.dumps(redacted, sort_keys=True)

        self.assertNotIn(SECRET_OPENAI_KEY, rendered)
        self.assertNotIn(SECRET_PRODUCT_KEY, rendered)
        self.assertNotIn("raw-authorization-token", rendered)
        self.assertNotIn("secret-cookie", rendered)
        self.assertNotIn("redis-password", rendered)
        self.assertNotIn("db-password", rendered)
        self.assertNotIn("secret-auth-token", rendered)
        self.assertEqual(redacted["request_max_tokens"], 2048)
        self.assertEqual(redacted["max_tokens"], 2048)
        self.assertIn("[REDACTED]", rendered)

    def test_input_preview_flag_includes_only_short_redacted_preview(self) -> None:
        configure_observability(
            ObservabilityConfig(
                log_level="INFO",
                structured_logs=True,
                include_input_preview=True,
            )
        )
        try:
            preview = input_preview(
                "A" * 200 + f" {SECRET_OPENAI_KEY} " + "B" * 200
            )
        finally:
            configure_observability(ObservabilityConfig())

        self.assertIsNotNone(preview)
        assert preview is not None
        self.assertLessEqual(len(preview), 120)
        self.assertNotIn(SECRET_OPENAI_KEY, preview)

    def test_logging_config_parses_new_environment(self) -> None:
        settings = load_settings(
            {
                "AI4MATH_LOG_LEVEL": "debug",
                "AI4MATH_STRUCTURED_LOGS": "false",
                "AI4MATH_LOG_INCLUDE_INPUT_PREVIEW": "true",
            }
        )
        self.assertEqual(settings.log_level, "DEBUG")
        self.assertFalse(settings.structured_logs)
        self.assertTrue(settings.log_include_input_preview)

        with self.assertRaisesRegex(ConfigurationError, "AI4MATH_LOG_LEVEL"):
            load_settings({"AI4MATH_LOG_LEVEL": "trace"})

    def test_log_event_redacts_details(self) -> None:
        with CapturedLogs() as logs:
            log_event(
                "redaction_probe",
                component="test",
                details={
                    "provider_key": SECRET_OPENAI_KEY,
                    "authorization": "Bearer hidden-token-value",
                },
            )

        self.assertNotIn(SECRET_OPENAI_KEY, logs.text)
        self.assertNotIn("hidden-token-value", logs.text)
        self.assertTrue(logs.by_event("redaction_probe"))


def make_repository(tmp_dir: str):
    database_url = f"sqlite:///{Path(tmp_dir) / 'queue.sqlite3'}"
    engine = create_database_engine(database_url)
    init_db(engine)
    session_factory = create_session_factory(engine)
    return SqlAlchemyFormalizationRepository(session_factory), session_factory


def make_queue(pipeline: FormalizationPipeline) -> FormalizeQueueService:
    return FormalizeQueueService(
        pipeline,
        config=FormalizeQueueConfig(
            max_concurrent=1,
            queue_max_size=2,
            lease_seconds=30,
            poll_seconds=0.01,
        ),
    )


if __name__ == "__main__":
    unittest.main()
