import os
import unittest
from unittest.mock import patch

import src.core.config as config_module
from src.core.config import _deep_merge_dict, _read_config_string


class ConfigHelperTests(unittest.TestCase):
    def test_read_config_string_prefers_explicit_env_var(self) -> None:
        with patch.dict(os.environ, {"MODEL_KEY": "from-env"}, clear=False):
            self.assertEqual(_read_config_string("from-yaml", env_var="MODEL_KEY"), "from-env")

    def test_read_config_string_supports_env_reference_fallback(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(_read_config_string("${MISSING_VALUE:-fallback}"), "fallback")

    def test_deep_merge_keeps_nested_defaults(self) -> None:
        merged = _deep_merge_dict(
            {"model": {"name": "a", "timeout": 30}, "scope": {"allow_public_targets": False}},
            {"model": {"timeout": 60}},
        )
        self.assertEqual(merged["model"], {"name": "a", "timeout": 60})
        self.assertEqual(merged["scope"], {"allow_public_targets": False})

    def test_settings_loads_deepseek_model_pool_entry(self) -> None:
        yaml_config = {
            "model_pool": [
                {
                    "id": "deepseek",
                    "base_url_env": "DEEPSEEK_BASE_URL",
                    "base_url": "${DEEPSEEK_BASE_URL:-https://api.deepseek.com/v1}",
                    "api_key_env": "DEEPSEEK_API_KEY",
                    "api_key": "",
                    "model_env": "DEEPSEEK_MODEL",
                    "model": "${DEEPSEEK_MODEL:-deepseek-chat}",
                    "priority": 3,
                    "max_concurrent": 20,
                }
            ],
            "model_assignment": {
                "worker": "deepseek",
                "default": "deepseek",
            },
        }
        with (
            patch.object(config_module, "_load_yaml_config", return_value=yaml_config),
            patch.dict(
                os.environ,
                {
                    "DEEPSEEK_BASE_URL": "https://api.deepseek.com/v1",
                    "DEEPSEEK_API_KEY": "sk-test",
                    "DEEPSEEK_MODEL": "deepseek-chat",
                },
                clear=False,
            ),
        ):
            settings = config_module.Settings()

        entry = settings.get_model_entry_by_id("deepseek")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.base_url, "https://api.deepseek.com/v1")
        self.assertEqual(entry.api_key, "sk-test")
        self.assertEqual(entry.model, "deepseek-chat")
        self.assertEqual(settings.get_model_for_role("worker"), entry)


if __name__ == "__main__":
    unittest.main()
