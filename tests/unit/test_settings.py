import os
import unittest
from unittest.mock import patch

from style_rotation.config.settings import Settings, get_settings


class SettingsTests(unittest.TestCase):
    def tearDown(self) -> None:
        get_settings.cache_clear()

    def test_defaults_target_local_postgres(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            settings = Settings(_env_file=None)  # type: ignore[call-arg]
        self.assertEqual(settings.system_version, "0.26.0")
        self.assertEqual(settings.data_root, "data/v024")
        self.assertEqual(settings.factor_cache_directory, "data/v024/factor-cache")
        self.assertEqual(settings.signal_cache_directory, "data/v024/signal-cache")
        self.assertEqual(settings.experiment_maximum_concurrent_tasks, 1)
        self.assertEqual(settings.experiment_maximum_attempts, 2)
        self.assertEqual(settings.experiment_input_cache_maximum_bundles, 1)
        self.assertFalse(settings.maintenance_read_only)
        self.assertEqual(
            settings.database_url,
            "postgresql+psycopg://style_rotation:style_rotation@localhost:5432/style_rotation_v024",
        )

    def test_operational_environment_overrides_are_validated_but_release_is_frozen(self) -> None:
        with patch.dict(
            os.environ,
            {
                "STYLE_ROTATION_SYSTEM_VERSION": "0.1.1",
                "STYLE_ROTATION_LOG_LEVEL": "DEBUG",
                "STYLE_ROTATION_FACTOR_CACHE_DIRECTORY": "D:/shared/factor-cache",
            },
            clear=True,
        ):
            settings = Settings(_env_file=None)  # type: ignore[call-arg]
        self.assertEqual(settings.system_version, "0.26.0")
        self.assertEqual(settings.log_level, "DEBUG")
        self.assertEqual(settings.factor_cache_directory, "D:/shared/factor-cache")

    def test_current_maintenance_mode_uses_the_version_neutral_environment_key(self) -> None:
        with patch.dict(
            os.environ,
            {"STYLE_ROTATION_MAINTENANCE_READ_ONLY": "true"},
            clear=True,
        ):
            settings = Settings(_env_file=None)  # type: ignore[call-arg]
        self.assertTrue(settings.maintenance_read_only)


if __name__ == "__main__":
    unittest.main()
