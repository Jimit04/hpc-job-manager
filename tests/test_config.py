"""Tests for initial YAML configuration handling."""

import tempfile
import unittest
from pathlib import Path

from hpcjm.core.config import (
    ConfigError,
    DEFAULT_CONFIG,
    load_config,
    validate_config,
    write_default_config,
)


class ConfigTests(unittest.TestCase):
    def test_default_config_is_written_without_connection_credentials(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "config.yaml"
            write_default_config(config_path)
            loaded = load_yaml_without_validation(config_path)

            self.assertEqual(loaded["connection"]["host"], "")
            self.assertEqual(loaded["connection"]["username"], "")
            self.assertNotIn("password", loaded["connection"])

    def test_validation_reports_missing_connection_and_unknown_placeholder(self):
        config = copy_default_config()
        config["solvers"]["command"]["command_template"] = (
            "{executable} {input_file} {not_a_supported_value}"
        )

        issues = validate_config(config)

        self.assertIn("connection.host is required.", issues)
        self.assertIn("connection.username is required.", issues)
        self.assertTrue(any("unknown placeholder" in issue for issue in issues))

    def test_notifications_setting_must_be_boolean(self):
        config = copy_default_config()
        config["defaults"]["notifications"] = "yes"

        issues = validate_config(config)

        self.assertIn("defaults.notifications must be true or false.", issues)

    def test_retrieval_patterns_allow_input_stem_placeholder(self):
        config = copy_default_config()
        config["solvers"]["command"]["retrieve"]["include"] = [
            "{input_stem}*"
        ]

        issues = validate_config(config)

        self.assertFalse(any("retrieve.include" in issue for issue in issues))

    def test_retrieval_patterns_reject_unsupported_placeholders(self):
        config = copy_default_config()
        config["solvers"]["command"]["retrieve"]["include"] = [
            "{job_name}*"
        ]

        issues = validate_config(config)

        self.assertTrue(any(
            "retrieve.include[0]" in issue and "unknown placeholder" in issue
            for issue in issues
        ))

    def test_load_config_raises_with_all_validation_issues(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "config.yaml"
            write_default_config(config_path)

            with self.assertRaises(ConfigError) as context:
                load_config(config_path)

            self.assertGreaterEqual(len(context.exception.issues), 2)

    def test_yaml_parse_error_does_not_echo_config_contents(self):
        secret = "private-value"
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "config.yaml"
            config_path.write_text(
                "password: {0}: invalid\n".format(secret),
                encoding="utf-8",
            )

            with self.assertRaises(ConfigError) as context:
                load_config(config_path)

            self.assertNotIn(secret, str(context.exception))


def copy_default_config():
    """Return a nested copy suitable for mutating in a test."""
    import copy

    return copy.deepcopy(DEFAULT_CONFIG)


def load_yaml_without_validation(config_path):
    import yaml

    with config_path.open("r", encoding="utf-8") as config_file:
        return yaml.safe_load(config_file)


if __name__ == "__main__":
    unittest.main()
