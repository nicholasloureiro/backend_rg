"""
Test-only Django settings. Overrides DATABASES to use in-memory SQLite
so the test suite doesn't need a running PostgreSQL.

Referenced from pytest.ini via DJANGO_SETTINGS_MODULE.
"""
import logging
import os

# settings.py recusa subir sem SECRET_KEY quando DEBUG está desligado; a suíte
# usa uma chave própria, que só existe aqui e nunca assina token de produção.
os.environ.setdefault("SECRET_KEY", "test-only-secret-key-for-the-pytest-suite-0123456789")

from roupadegala.settings import *  # noqa: E402, F401, F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

# Skip migrations entirely — create schema from models directly.
# Our data-loading migrations use Postgres-specific SQL (public.city) that
# SQLite can't handle. Tests seed data via fixtures instead.
class DisableMigrations:
    def __contains__(self, item):
        return True

    def __getitem__(self, item):
        return None


MIGRATION_MODULES = DisableMigrations()

# Speed up tests
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

# Silence logging during tests
logging.disable(logging.CRITICAL)
