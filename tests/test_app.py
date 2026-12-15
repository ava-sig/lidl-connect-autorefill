import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import (
    Config,
    ConfigError,
    KNOWN_REFILL_ERROR_TEXT,
    RefillDaemon,
    _is_known_refill_response,
    load_config,
)


class FakeClient:
    def __init__(self, buckets, refill_status=500):
        self.buckets = iter(buckets)
        self.refill_status = refill_status
        self.refills = 0

    def refillable_bucket(self):
        return next(self.buckets)

    def request_refill(self):
        self.refills += 1
        return self.refill_status, {
            "errors": [{"extensions": {"magma_code": 1012, "process": "bookTariffoptionsDirect"}}]
        }


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def config(**changes):
    values = dict(
        username="49123",
        password="secret",
        verification_delay_seconds=0,
        verification_attempts=1,
    )
    values.update(changes)
    return Config(**values)


class DaemonTests(unittest.TestCase):
    def test_does_not_refill_above_threshold(self):
        client = FakeClient([{"left": 0.5, "max": 1}])
        daemon = RefillDaemon(config(), client, sleep=lambda _: None)
        self.assertEqual(daemon.cycle(), 60)
        self.assertEqual(client.refills, 0)

    def test_uses_fast_poll_near_empty(self):
        client = FakeClient([{"left": 0.075, "max": 1}])
        daemon = RefillDaemon(config(), client, sleep=lambda _: None)
        self.assertEqual(daemon.cycle(), 30)

    def test_observed_usage_starts_and_expires_activity_pulse(self):
        clock = FakeClock()
        client = FakeClient([
            {"left": 0.80, "max": 1},
            {"left": 0.75, "max": 1},
            {"left": 0.75, "max": 1},
            {"left": 0.75, "max": 1},
        ])
        daemon = RefillDaemon(
            config(),
            client,
            sleep=lambda _: None,
            clock=clock,
        )

        self.assertEqual(daemon.cycle(), 60)
        clock.now = 60
        self.assertEqual(daemon.cycle(), 10)
        clock.now = 179
        self.assertEqual(daemon.cycle(), 10)
        clock.now = 180
        self.assertEqual(daemon.cycle(), 60)

    def test_usage_rate_enables_fast_poll_before_fixed_threshold(self):
        clock = FakeClock()
        client = FakeClient([
            {"left": 0.30, "max": 1},
            {"left": 0.13, "max": 1},
        ])
        daemon = RefillDaemon(
            config(),
            client,
            sleep=lambda _: None,
            clock=clock,
        )
        self.assertEqual(daemon.cycle(), 60)
        clock.now = 60
        with self.assertLogs("lidl-autorefill", level="INFO") as logs:
            self.assertEqual(daemon.cycle(), 10)
        output = "\n".join(logs.output)
        self.assertIn("Usage rate:", output)
        self.assertIn("Fast polling active", output)

    def test_verifies_success_despite_http_500(self):
        client = FakeClient([
            {"left": 0, "max": 1},
            {"left": 1, "max": 1},
        ])
        daemon = RefillDaemon(config(), client, sleep=lambda _: None)
        self.assertEqual(daemon.cycle(), 60)
        self.assertEqual(client.refills, 1)
        self.assertEqual(daemon.failures, 0)

    def test_waits_for_delayed_provisioning(self):
        client = FakeClient([
            {"left": 0.01, "max": 1},
            {"left": 0.01, "max": 1},
            {"left": 0.99, "max": 1},
        ])
        daemon = RefillDaemon(
            config(verification_attempts=2),
            client,
            sleep=lambda _: None,
        )
        self.assertEqual(daemon.cycle(), 60)
        self.assertEqual(client.refills, 1)
        self.assertEqual(daemon.failures, 0)

    def test_unverified_refill_enters_backoff(self):
        client = FakeClient([
            {"left": 0, "max": 1},
            {"left": 0, "max": 1},
        ])
        daemon = RefillDaemon(config(), client, sleep=lambda _: None)
        self.assertEqual(daemon.cycle(), 60)
        self.assertEqual(daemon.failures, 1)

    def test_dry_run_never_mutates(self):
        client = FakeClient([{"left": 0, "max": 1}])
        daemon = RefillDaemon(config(), client, dry_run=True, sleep=lambda _: None)
        daemon.cycle()
        self.assertEqual(client.refills, 0)


class ConfigTests(unittest.TestCase):
    def test_environment_overrides_rate_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = Path(directory) / "config.yaml"
            cfg.write_text(
                "username: 015551234567\npassword: secret\n"
                "fast_poll_safety_seconds: 60\n",
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "LIDL_FAST_POLL_SAFETY_SECONDS": "180",
                    "LIDL_USAGE_RATE_SMOOTHING": "0.25",
                },
                clear=True,
            ):
                loaded = load_config(str(cfg))
            self.assertEqual(loaded.fast_poll_safety_seconds, 180)
            self.assertEqual(loaded.usage_rate_smoothing, 0.25)

    def test_uses_environment_only_when_config_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = str(Path(directory) / "missing.yaml")
            with patch.dict(
                os.environ,
                {
                    "LIDL_USERNAME": "015551234567",
                    "LIDL_PASSWORD": "very-secret",
                },
                clear=True,
            ):
                loaded = load_config(missing)
            self.assertEqual(loaded.username, "015551234567")
            self.assertEqual(loaded.password, "very-secret")
            self.assertEqual(loaded.refill_threshold_gb, 0.05)

    def test_missing_config_without_environment_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = str(Path(directory) / "missing.yaml")
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ConfigError):
                    load_config(missing)

    def test_loads_credentials_from_environment_and_file(self):
        with tempfile.TemporaryDirectory() as directory:
            password = Path(directory) / "password"
            password.write_text("very-secret\n", encoding="utf-8")
            cfg = Path(directory) / "config.yaml"
            cfg.write_text(
                f"username_env: TEST_LIDL_USER\npassword_file: {password}\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"TEST_LIDL_USER": "49123"}):
                loaded = load_config(str(cfg))
            self.assertEqual(loaded.username, "49123")
            self.assertEqual(loaded.password, "very-secret")

    def test_rejects_ambiguous_secret_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = Path(directory) / "config.yaml"
            cfg.write_text(
                "username: one\nusername_env: TWO\npassword: secret\n",
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(str(cfg))


class ResponseClassificationTests(unittest.TestCase):
    def test_recognizes_known_generic_refill_500(self):
        body = {"errors": [{"message": KNOWN_REFILL_ERROR_TEXT + " (weitere Hinweise)"}]}
        self.assertTrue(_is_known_refill_response(500, body))

    def test_does_not_hide_other_server_errors(self):
        body = {"errors": [{"message": "A different backend error"}]}
        self.assertFalse(_is_known_refill_response(500, body))
        self.assertFalse(_is_known_refill_response(400, {
            "errors": [{"message": KNOWN_REFILL_ERROR_TEXT}]
        }))


if __name__ == "__main__":
    unittest.main()
