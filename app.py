#!/usr/bin/env python3
"""Automatic Lidl Connect 1 GB refill daemon."""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import signal
import ssl
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

API_BASE = "https://api.lidl-connect.de/api"
REFILL_OPTION_ID = "CCS_92061"
KNOWN_REFILL_ERROR_TEXT = (
    "Ein Fehler ist aufgetreten. Bitte wende dich unter Angabe des Fehlers "
    "an die LIDL Connect Kundenbetreuung unter der Rufnummer 0172 222 20 22"
)
LOG = logging.getLogger("lidl-autorefill")
ENV_CONFIG_OVERRIDES = {
    "LIDL_FAST_POLL_SAFETY_SECONDS": "fast_poll_safety_seconds",
    "LIDL_USAGE_RATE_SMOOTHING": "usage_rate_smoothing",
}

CONSUMPTIONS_QUERY = """query consumptions {
  consumptions {
    consumptionsForUnit {
      consumed unit formattedUnit type description expirationDate left max
    }
  }
}"""

REFILL_MUTATION = """mutation bookTariffOptionsDirect(
  $bookTariffoptionsDirectInput: BookTariffoptionsDirectInput!
) {
  bookTariffoptionsDirect(
    bookTariffoptionsDirectInput: $bookTariffoptionsDirectInput
  ) {
    success
  }
}"""


class ConfigError(ValueError):
    pass


class ApiError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"API returned HTTP {status}")
        self.status = status
        self.body = body


@dataclass(frozen=True)
class Config:
    username: str
    password: str
    poll_interval_seconds: int = 300
    near_empty_poll_interval_seconds: int = 30
    near_empty_threshold_gb: float = 0.10
    refill_threshold_gb: float = 0.05
    fast_poll_safety_seconds: int = 60
    usage_rate_smoothing: float = 0.5
    verification_delay_seconds: int = 10
    verification_attempts: int = 30
    refill_cooldown_seconds: int = 300
    max_backoff_seconds: int = 1800
    token_refresh_margin_seconds: int = 120
    request_timeout_seconds: int = 30


def _secret(raw: dict[str, Any], name: str) -> str:
    direct = raw.get(name)
    env_name = raw.get(f"{name}_env")
    file_name = raw.get(f"{name}_file")
    choices = [direct is not None, env_name is not None, file_name is not None]
    if sum(choices) != 1:
        raise ConfigError(
            f"Set exactly one of {name}, {name}_env, or {name}_file"
        )
    if direct is not None:
        value = str(direct)
    elif env_name is not None:
        value = os.environ.get(str(env_name), "")
    else:
        try:
            value = Path(str(file_name)).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ConfigError(f"Could not read {name}_file") from exc
    if not value:
        raise ConfigError(f"{name} is empty")
    return value


def load_config(path: str) -> Config:
    try:
        raw = _parse_flat_yaml(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if os.environ.get("LIDL_USERNAME") and os.environ.get("LIDL_PASSWORD"):
            LOG.info(
                "No configuration file found; using LIDL_USERNAME and "
                "LIDL_PASSWORD with default settings"
            )
            raw = {
                "username_env": "LIDL_USERNAME",
                "password_env": "LIDL_PASSWORD",
            }
        else:
            raise ConfigError(
                "Configuration file is missing; either mount config.yaml or "
                "set both LIDL_USERNAME and LIDL_PASSWORD"
            ) from exc
    except OSError as exc:
        raise ConfigError(f"Could not load configuration: {exc}") from exc

    for env_name, config_name in ENV_CONFIG_OVERRIDES.items():
        if env_name in os.environ:
            raw[config_name] = _parse_scalar(os.environ[env_name])

    fields = {
        key: raw[key]
        for key in Config.__dataclass_fields__
        if key not in {"username", "password"} and key in raw
    }
    try:
        config = Config(
            username=_secret(raw, "username"),
            password=_secret(raw, "password"),
            **fields,
        )
    except TypeError as exc:
        raise ConfigError(f"Invalid configuration value: {exc}") from exc

    if config.poll_interval_seconds < 1:
        raise ConfigError("poll_interval_seconds must be positive")
    if config.refill_threshold_gb < 0:
        raise ConfigError("refill_threshold_gb cannot be negative")
    if config.near_empty_threshold_gb < config.refill_threshold_gb:
        raise ConfigError(
            "near_empty_threshold_gb must be >= refill_threshold_gb"
        )
    if config.verification_attempts < 1:
        raise ConfigError("verification_attempts must be positive")
    if config.fast_poll_safety_seconds < 0:
        raise ConfigError("fast_poll_safety_seconds cannot be negative")
    if not 0 < config.usage_rate_smoothing <= 1:
        raise ConfigError("usage_rate_smoothing must be greater than 0 and at most 1")
    return config


def _parse_flat_yaml(text: str) -> dict[str, Any]:
    """Parse the intentionally flat, scalar-only configuration format."""
    result: dict[str, Any] = {}
    for line_number, original in enumerate(text.splitlines(), 1):
        line = original.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            raise ConfigError(f"Invalid configuration at line {line_number}")
        key, value = line.split(":", 1)
        key, value = key.strip(), value.strip()
        if not key or not value:
            raise ConfigError(f"Invalid configuration at line {line_number}")
        if value[:1] in {"'", '"'}:
            if len(value) < 2 or value[-1] != value[0]:
                raise ConfigError(f"Unclosed quote at line {line_number}")
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        parsed = _parse_scalar(value)
        if key in result:
            raise ConfigError(f"Duplicate key {key!r} at line {line_number}")
        result[key] = parsed
    return result


def _parse_scalar(value: str) -> Any:
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if len(value) > 1 and value.startswith("0") and value.isdigit():
        # Preserve national phone numbers such as 015551234567.
        return value
    try:
        return float(value) if any(c in value for c in ".eE") else int(value)
    except ValueError:
        return value


class LidlClient:
    def __init__(self, config: Config):
        self.config = config
        self.token: str | None = None
        self.token_valid_until = 0.0
        self.ssl_context = ssl.create_default_context()

    def _post(
        self, path: str, payload: dict[str, Any], authenticated: bool = True
    ) -> tuple[int, dict[str, Any]]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "lidl-connect-autorefill/1.0",
        }
        if authenticated:
            self.ensure_token()
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(
            f"{API_BASE}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=self.config.request_timeout_seconds,
                context=self.ssl_context,
            ) as response:
                body = response.read().decode("utf-8")
                return response.status, json.loads(body)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                parsed = {"raw_error": body[:500]}
            return exc.code, parsed
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ApiError(0, str(exc)) from exc

    def login(self) -> None:
        status, body = self._post(
            "/token",
            {
                "grant_type": "password",
                "client_id": "lidl",
                "client_secret": "lidl",
                "username": self.config.username,
                "password": self.config.password,
                "captcha_code": "",
                "captcha_token": None,
            },
            authenticated=False,
        )
        token = body.get("access_token")
        if status != 200 or not isinstance(token, str):
            raise ApiError(status, _safe_error(body))
        expires_in = int(body.get("expires_in", 3600))
        self.token = token
        self.token_valid_until = time.monotonic() + expires_in
        LOG.info("Authenticated; token valid for approximately %d minutes", expires_in // 60)

    def ensure_token(self) -> None:
        margin = self.config.token_refresh_margin_seconds
        if not self.token or time.monotonic() >= self.token_valid_until - margin:
            self.login()

    def graphql(
        self, operation_name: str, query: str, variables: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        status, body = self._post(
            "/graphql",
            {
                "operationName": operation_name,
                "variables": variables,
                "query": query,
            },
        )
        if status in {401, 403}:
            self.token = None
            self.ensure_token()
            status, body = self._post(
                "/graphql",
                {
                    "operationName": operation_name,
                    "variables": variables,
                    "query": query,
                },
            )
        return status, body

    def refillable_bucket(self) -> dict[str, Any]:
        status, body = self.graphql("consumptions", CONSUMPTIONS_QUERY, {})
        if status != 200 or body.get("errors"):
            raise ApiError(status, _safe_error(body))
        try:
            buckets = body["data"]["consumptions"]["consumptionsForUnit"]
            return next(bucket for bucket in buckets if bucket["type"] == "REFILLABLE_DATA")
        except (KeyError, TypeError, StopIteration) as exc:
            raise ApiError(status, "REFILLABLE_DATA bucket was not present") from exc

    def request_refill(self) -> tuple[int, dict[str, Any]]:
        return self.graphql(
            "bookTariffOptionsDirect",
            REFILL_MUTATION,
            {
                "bookTariffoptionsDirectInput": {
                    "bookTariffoptions": [{"tariffoptionId": REFILL_OPTION_ID}]
                }
            },
        )


def _safe_error(body: Any) -> str:
    """Return useful error metadata without dumping secrets or personal data."""
    if not isinstance(body, dict):
        return "unparseable response"
    errors = body.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0] if isinstance(errors[0], dict) else {}
        extensions = first.get("extensions", {})
        if isinstance(extensions, dict):
            code = extensions.get("magma_code")
            process = extensions.get("process")
            if code is not None or process is not None:
                return f"backend error (code={code}, process={process})"
            return "backend error without metadata"
    return "unexpected API response"


def _is_known_refill_response(status: int, body: Any) -> bool:
    """Recognize Lidl's repeatable generic 500 response after refill requests."""
    if status != 500 or not isinstance(body, dict):
        return False
    errors = body.get("errors")
    if not isinstance(errors, list):
        return False
    return any(
        isinstance(error, dict)
        and isinstance(error.get("message"), str)
        and error["message"].startswith(KNOWN_REFILL_ERROR_TEXT)
        for error in errors
    )


class RefillDaemon:
    def __init__(
        self,
        config: Config,
        client: LidlClient,
        *,
        dry_run: bool = False,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.config = config
        self.client = client
        self.dry_run = dry_run
        self.sleep = sleep
        self.clock = clock
        self.stopping = False
        self.next_refill_allowed_at = 0.0
        self.failures = 0
        self.last_usage_observation: tuple[float, float] | None = None
        self.usage_rate_gb_per_second: float | None = None

    def stop(self, *_: Any) -> None:
        self.stopping = True

    def _observe_usage(self, left: float) -> None:
        now = self.clock()
        previous = self.last_usage_observation
        self.last_usage_observation = (now, left)
        if previous is None:
            return
        previous_time, previous_left = previous
        elapsed = now - previous_time
        consumed = previous_left - left
        if elapsed <= 0:
            return
        if consumed < 0:
            # A refill or backend correction started a new bucket.
            self.usage_rate_gb_per_second = None
            LOG.info("Refill bucket increased; usage-rate estimate reset")
            return
        instantaneous = consumed / elapsed
        alpha = self.config.usage_rate_smoothing
        if self.usage_rate_gb_per_second is None:
            self.usage_rate_gb_per_second = instantaneous
        else:
            self.usage_rate_gb_per_second = (
                alpha * instantaneous
                + (1 - alpha) * self.usage_rate_gb_per_second
            )
        rate = self.usage_rate_gb_per_second
        if rate > 0:
            mb_per_minute = rate * 60 * 1000
            minutes_remaining = left / rate / 60
            LOG.info(
                "Usage rate: %.1f MB/min (smoothed); estimated %.1f minutes remaining",
                mb_per_minute,
                minutes_remaining,
            )
        else:
            LOG.info("Usage rate: 0.0 MB/min during the latest observation window")

    def _fast_poll_threshold(self) -> float:
        rate = self.usage_rate_gb_per_second
        if not rate or rate <= 0:
            return self.config.near_empty_threshold_gb
        lookahead = (
            self.config.poll_interval_seconds
            + self.config.fast_poll_safety_seconds
        )
        projected = self.config.refill_threshold_gb + rate * lookahead
        return max(self.config.near_empty_threshold_gb, projected)

    def cycle(self) -> int:
        before = self.client.refillable_bucket()
        left = float(before["left"])
        maximum = float(before["max"])
        LOG.info("Refill bucket: %.3f GB left of %.3f GB", left, maximum)
        self._observe_usage(left)

        if left > self.config.refill_threshold_gb:
            self.failures = 0
            fast_poll_threshold = self._fast_poll_threshold()
            if left <= fast_poll_threshold:
                LOG.info(
                    "Fast polling active: %.3f GB left is within the "
                    "rate-adjusted %.3f GB threshold",
                    left,
                    fast_poll_threshold,
                )
                return self.config.near_empty_poll_interval_seconds
            return (
                self.config.near_empty_poll_interval_seconds
                if left <= self.config.near_empty_threshold_gb
                else self.config.poll_interval_seconds
            )

        now = self.clock()
        if now < self.next_refill_allowed_at:
            LOG.warning("Bucket is below the refill threshold; cooldown is still active")
            return self.config.near_empty_poll_interval_seconds

        if self.dry_run:
            LOG.warning("Dry run: refill would be requested now")
            self.next_refill_allowed_at = now + self.config.refill_cooldown_seconds
            return self.config.near_empty_poll_interval_seconds

        LOG.warning("Bucket is below the refill threshold; requesting a 1 GB refill")
        status, body = self.client.request_refill()
        if _is_known_refill_response(status, body):
            LOG.warning(
                "Lidl returned the known generic HTTP 500 customer-service "
                "response after the refill request; this response does not "
                "establish failure, so quota verification continues"
            )
        elif status != 200 or body.get("errors"):
            LOG.warning(
                "Refill endpoint reported HTTP %d (%s); verifying actual quota",
                status,
                _safe_error(body),
            )
        self.next_refill_allowed_at = now + self.config.refill_cooldown_seconds
        for attempt in range(1, self.config.verification_attempts + 1):
            self.sleep(self.config.verification_delay_seconds)
            try:
                after = self.client.refillable_bucket()
                new_left = float(after["left"])
            except (ApiError, KeyError, TypeError, ValueError) as exc:
                LOG.warning(
                    "Verification check %d/%d failed: %s",
                    attempt,
                    self.config.verification_attempts,
                    exc,
                )
                continue
            if new_left > left:
                LOG.info(
                    "Refill verified after %d check(s): quota increased to %.3f GB",
                    attempt,
                    new_left,
                )
                self.failures = 0
                return self.config.poll_interval_seconds
            if attempt < self.config.verification_attempts:
                LOG.info(
                    "Refill not visible yet; verification check %d/%d",
                    attempt,
                    self.config.verification_attempts,
                )

        self.failures += 1
        backoff = min(
            self.config.max_backoff_seconds,
            self.config.refill_cooldown_seconds * (2 ** (self.failures - 1)),
        )
        self.next_refill_allowed_at = self.clock() + backoff
        LOG.error(
            "Refill was not verified; next attempt allowed in approximately %d seconds",
            backoff,
        )
        return min(backoff, self.config.poll_interval_seconds)

    def run(self, once: bool = False) -> None:
        while not self.stopping:
            try:
                delay = self.cycle()
            except (ApiError, KeyError, TypeError, ValueError) as exc:
                self.failures += 1
                delay = min(
                    self.config.max_backoff_seconds,
                    30 * (2 ** min(self.failures - 1, 6)),
                )
                LOG.error("Check failed: %s; retrying in approximately %d seconds", exc, delay)
            if once:
                return
            jittered = delay * random.uniform(0.9, 1.1)
            end = self.clock() + jittered
            while not self.stopping and self.clock() < end:
                self.sleep(min(1, end - self.clock()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/config/config.yaml")
    parser.add_argument("--once", action="store_true", help="perform one check and exit")
    parser.add_argument("--dry-run", action="store_true", help="never request a refill")
    args = parser.parse_args()
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        LOG.error("%s", exc)
        return 2
    daemon = RefillDaemon(config, LidlClient(config), dry_run=args.dry_run)
    signal.signal(signal.SIGTERM, daemon.stop)
    signal.signal(signal.SIGINT, daemon.stop)
    daemon.run(once=args.once)
    return 0


if __name__ == "__main__":
    sys.exit(main())
