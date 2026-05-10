from __future__ import annotations

import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from app.core.config import ConfigurationError, load_settings
from app.core.llm_factory import create_llm_provider
from app.core.pipeline import create_default_pipeline
from app.llm.mock_provider import MockLLMProvider


class LLMProviderSelectionTests(unittest.TestCase):
    def test_default_provider_is_mock(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            pipeline = create_default_pipeline()

        self.assertIsInstance(pipeline.llm_client.provider, MockLLMProvider)
        self.assertEqual(pipeline.llm_client.provider.provider_name, "mock")

    def test_default_pipeline_construction_does_not_create_sqlite_file(self) -> None:
        original_cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                with patch.dict("os.environ", {}, clear=True):
                    create_default_pipeline()
                self.assertFalse(Path("ai4math.db").exists())
            finally:
                os.chdir(original_cwd)

    def test_openai_provider_requires_api_key(self) -> None:
        env = {"AI4MATH_LLM_PROVIDER": "openai"}

        with self.assertRaises(ConfigurationError) as context:
            create_llm_provider(load_settings(env))

        message = str(context.exception)
        self.assertIn("AI4MATH_LLM_PROVIDER=openai", message)
        self.assertIn("OPENAI_API_KEY", message)


if __name__ == "__main__":
    unittest.main()
