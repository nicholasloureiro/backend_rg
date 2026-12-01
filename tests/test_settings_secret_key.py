"""
BDD — the JWT signing key never comes from the repository.

Revisão: "JWT signing key is the hard-coded SECRET_KEY in the repo: anyone with
the source can forge an ADMINISTRADOR token".

Given production (DEBUG off) without SECRET_KEY in the environment
When the settings load
Then the server refuses to start (ImproperlyConfigured), never using a committed key

Given SECRET_KEY in the environment
When the settings load
Then SECRET_KEY and SIMPLE_JWT SIGNING_KEY are that value

Settings are module-level code, so each case loads them in a fresh interpreter
with a controlled environment.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

PROBE = (
    "import json, django\n"
    "from django.conf import settings\n"
    "try:\n"
    "    settings.SECRET_KEY\n"
    "except Exception as exc:\n"
    "    print(json.dumps({'error': type(exc).__name__, 'message': str(exc)}))\n"
    "else:\n"
    "    print(json.dumps({'secret': settings.SECRET_KEY,"
    " 'signing': settings.SIMPLE_JWT['SIGNING_KEY'],"
    " 'hosts': settings.ALLOWED_HOSTS}))\n"
)


def _load_settings(**env):
    clean = {
        k: v for k, v in os.environ.items() if not k.startswith(("SECRET_KEY", "DEBUG", "ALLOWED_HOSTS", "RAILWAY_"))
    }
    clean["DJANGO_SETTINGS_MODULE"] = "roupadegala.settings"
    clean.update(env)
    result = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=ROOT, env=clean, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_production_without_secret_key_refuses_to_start():
    out = _load_settings(DEBUG="false")
    assert out.get("error") == "ImproperlyConfigured", out
    assert "SECRET_KEY" in out["message"]


@pytest.mark.parametrize("key", ["django-insecure-a)7qk&0y*2625", "change-me-to-a-random-secret", "   "])
def test_production_rejects_known_insecure_keys(key):
    out = _load_settings(DEBUG="false", SECRET_KEY=key)
    assert out.get("error") == "ImproperlyConfigured", out


def test_secret_key_and_jwt_signing_key_come_from_the_environment():
    key = "k" * 64
    out = _load_settings(DEBUG="false", SECRET_KEY=key)
    assert out == {**out, "secret": key, "signing": key}


def test_committed_key_is_never_used_even_in_debug():
    out = _load_settings(DEBUG="true")
    assert "error" not in out, out
    assert not out["secret"].startswith("django-insecure-a)7qk")
    assert out["signing"] == out["secret"]


def test_debug_fallback_is_refused_on_railway():
    # DEBUG=True copied into Railway must not turn the dev key into the production key.
    out = _load_settings(DEBUG="true", RAILWAY_ENVIRONMENT_NAME="production")
    assert out.get("error") == "ImproperlyConfigured", out


def test_allowed_hosts_default_keeps_the_railway_backend_domain():
    out = _load_settings(DEBUG="false", SECRET_KEY="k" * 64)
    assert "backendrg-production.up.railway.app" in out["hosts"]
    assert "*" not in out["hosts"]


def test_allowed_hosts_from_the_environment():
    out = _load_settings(DEBUG="false", SECRET_KEY="k" * 64, ALLOWED_HOSTS="a.example.com, b.example.com")
    assert out["hosts"] == ["a.example.com", "b.example.com"]
