"""``.env.production.example`` must be complete.

The API refuses to start in production while any required value is missing, so an example
that leaves one out sends the operator through trial and error. With every placeholder
replaced by a real-looking value, production validation must pass.
"""

from __future__ import annotations

import base64
import os
import re
import secrets
from pathlib import Path

import pytest

from app.compliance_v2.settings import reset_compliance_v2_settings
from app.core import config as config_module
from app.core import config_validation, dependency_health
from app.core.config import Settings

@pytest.fixture(autouse=True)
def _fresh_compliance_settings():
    reset_compliance_v2_settings()
    yield
    reset_compliance_v2_settings()


EXAMPLE = Path(__file__).resolve().parents[1] / ".env.production.example"
TOKEN = re.compile(r"REPLACE_WITH_[A-Z0-9_]+")


def _parse() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in EXAMPLE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


def _generate(token: str) -> str:
    fixed = {
        "REPLACE_WITH_PUBLIC_API_HOST": "api.voxdesk-prod.example.net",
        "REPLACE_WITH_DASHBOARD_HOST": "app.voxdesk-prod.example.net",
        "REPLACE_WITH_DB_USER": "voxdesk",
        "REPLACE_WITH_DB_HOST": "db.internal.example.net",
        "REPLACE_WITH_REDIS_HOST": "redis.internal.example.net",
        "REPLACE_WITH_E164_NUMBER": "+15555550100",
        "REPLACE_WITH_SENDER_ADDRESS": "no-reply@voxdesk-prod.example.net",
        "REPLACE_WITH_SMTP_HOST": "smtp.voxdesk-prod.example.net",
        "REPLACE_WITH_SMTP_USERNAME": "mailer",
        "REPLACE_WITH_KMS_KEY_ID": "arn:aws:kms:us-east-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab",
        "REPLACE_WITH_KMS_REGION": "us-east-1",
    }
    if token in fixed:
        return fixed[token]
    if token == "REPLACE_WITH_KEYRING":
        return "k1:" + base64.urlsafe_b64encode(os.urandom(32)).decode()
    if token == "REPLACE_WITH_TWILIO_ACCOUNT_SID":
        return "AC" + secrets.token_hex(16)
    return secrets.token_hex(32)


def _filled() -> dict[str, str]:
    return {key: TOKEN.sub(lambda m: _generate(m.group(0)), value) for key, value in _parse().items()}


def _settings(monkeypatch: pytest.MonkeyPatch, values: dict[str, str]) -> Settings:
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    prod = Settings(_env_file=None)
    # Several modules read the module-level object, some at import and some at call time.
    monkeypatch.setattr(config_module, "settings", prod)
    monkeypatch.setattr(config_validation, "settings", prod)
    monkeypatch.setattr(dependency_health, "settings", prod)
    return prod


def test_the_example_names_every_variable_the_production_check_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    prod = _settings(monkeypatch, _filled())
    assert prod.validate_security() == []
    assert config_validation.validate_runtime_config(strict=True) == []


def test_the_unfilled_example_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _settings(monkeypatch, _parse())
    assert config_validation.validate_runtime_config(strict=True), "placeholders must not pass production validation"


def test_the_development_kms_is_refused_at_startup_not_on_every_request(monkeypatch: pytest.MonkeyPatch) -> None:
    # The residency middleware reads these settings lazily; a bad value used to answer every
    # request (even /health) with a 500 while startup validation passed.
    values = _filled()
    values["KMS_PROVIDER"] = "local_dev"
    _settings(monkeypatch, values)
    issues = config_validation.validate_runtime_config(strict=True)
    assert [i.code for i in issues] == ["compliance_configuration_invalid"]
    assert "local_dev" in issues[0].message
